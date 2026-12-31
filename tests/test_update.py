import gzip
import hashlib
import json
import os
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bundle_updater
import main


class FakeReleaseResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class SilentUpdateTests(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(main.DownloaderBridgeAPI)
        self.api.latest_update_info = None
        self.api._update_download_active = False
        self.api._update_restart_started = False
        self.api.pending_update_path = None
        self.api.pending_update_kind = None
        self.api.pending_update_sha256 = None
        self.api.pending_update_size = None
        self.api._window = None

    def test_update_check_prefers_portable_asset_and_keeps_installer_fallback(self):
        payload = {
            "tag_name": "v99.0.0",
            "html_url": "https://github.com/example/release",
            "assets": [
                {
                    "name": main.WINDOWS_INSTALLER_ASSET,
                    "browser_download_url": "https://github.com/example/setup.exe",
                    "digest": "sha256:" + ("a" * 64),
                    "size": 200,
                },
                {
                    "name": main.WINDOWS_PORTABLE_ASSET,
                    "browser_download_url": "https://github.com/example/portable.exe",
                    "digest": "sha256:" + ("b" * 64),
                    "size": 100,
                },
            ],
        }
        with mock.patch("urllib.request.urlopen", return_value=FakeReleaseResponse(payload)):
            result = self.api.check_app_update()

        self.assertTrue(result["has_update"])
        self.assertEqual(result["update_kind"], "portable")
        self.assertEqual(result["download_url"], "https://github.com/example/portable.exe")
        self.assertEqual(result["portable_sha256"], "b" * 64)
        self.assertEqual(result["installer_sha256"], "a" * 64)

    def test_package_selection_uses_silent_installer_only_when_direct_replace_is_blocked(self):
        update_info = {
            "portable_url": "https://github.com/example/portable.exe",
            "portable_sha256": "1" * 64,
            "portable_size": 10,
            "installer_url": "https://github.com/example/setup.exe",
            "installer_sha256": "2" * 64,
            "installer_size": 20,
        }
        with mock.patch.object(self.api, "_can_replace_current_executable", return_value=True):
            direct = self.api._select_update_package(update_info)
        with mock.patch.object(self.api, "_can_replace_current_executable", return_value=False):
            fallback = self.api._select_update_package(update_info)

        self.assertEqual(direct["kind"], "portable")
        self.assertEqual(fallback["kind"], "installer")

    def test_portable_updater_is_hidden_and_restarts_same_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / main.WINDOWS_PORTABLE_ASSET
            update = Path(directory) / "SDN_Update_Portable.exe"
            target.write_bytes(b"MZtarget")
            update.write_bytes(b"MZupdate")

            with (
                mock.patch.object(main.sys, "frozen", True, create=True),
                mock.patch.object(main.sys, "executable", str(target)),
                mock.patch.object(self.api, "_can_replace_current_executable", return_value=True),
                mock.patch("main.shutil.which", return_value=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"),
                mock.patch("main.os.path.isfile", return_value=True),
                mock.patch("main.subprocess.Popen") as popen,
            ):
                self.api._launch_portable_updater(update)

            command = popen.call_args.args[0]
            kwargs = popen.call_args.kwargs
            self.assertIn("-WindowStyle", command)
            self.assertIn("Hidden", command)
            self.assertIn("-TargetPath", command)
            self.assertEqual(command[command.index("-TargetPath") + 1], str(target.resolve()))
            self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

            script_path = Path(command[command.index("-File") + 1])
            script_text = script_path.read_text(encoding="utf-8-sig")
            self.assertIn("Wait-Process", script_text)
            self.assertIn("Move-Item -LiteralPath $UpdatePath", script_text)
            self.assertIn("Start-Process -FilePath $TargetPath", script_text)
            script_path.unlink(missing_ok=True)

    def test_installer_fallback_uses_no_visible_wizard_and_same_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / main.WINDOWS_PORTABLE_ASSET
            setup = Path(directory) / main.WINDOWS_INSTALLER_ASSET
            target.write_bytes(b"MZtarget")
            setup.write_bytes(b"MZsetup")

            with (
                mock.patch.object(main.sys, "frozen", True, create=True),
                mock.patch.object(main.sys, "executable", str(target)),
                mock.patch("main.subprocess.Popen") as popen,
            ):
                self.api._launch_silent_installer(setup)

            command = popen.call_args.args[0]
            self.assertIn("/VERYSILENT", command)
            self.assertIn("/SUPPRESSMSGBOXES", command)
            self.assertIn("/LANG=arabic", command)
            self.assertIn(f"/DIR={target.parent.resolve()}", command)
            self.assertEqual(popen.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    def test_installer_fallback_elevates_with_shellexecute_on_winerror_740(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / main.WINDOWS_PORTABLE_ASSET
            setup = Path(directory) / main.WINDOWS_INSTALLER_ASSET
            target.write_bytes(b"MZtarget")
            setup.write_bytes(b"MZsetup")

            err = OSError(13, "The requested operation requires elevation")
            err.winerror = 740
            shell_exec = mock.MagicMock(return_value=42)

            with (
                mock.patch.object(main.sys, "frozen", True, create=True),
                mock.patch.object(main.sys, "platform", "win32"),
                mock.patch.object(main.sys, "executable", str(target)),
                mock.patch("main.subprocess.Popen", side_effect=err),
                mock.patch.object(main.ctypes.windll.shell32, "ShellExecuteW", shell_exec),
            ):
                self.api._launch_silent_installer(setup)

            shell_exec.assert_called_once()
            args = shell_exec.call_args.args
            self.assertEqual(args[0], None)
            self.assertEqual(args[1], "runas")
            self.assertEqual(args[2], str(setup))
            self.assertIn("/VERYSILENT", args[3])
            self.assertIn("/SUPPRESSMSGBOXES", args[3])
            self.assertIn(f"/DIR={target.parent.resolve()}", args[3])
            self.assertEqual(args[4], str(target.parent.resolve()))
            self.assertEqual(args[5], 0)

    def test_installer_fallback_reports_clean_arabic_error_when_uac_cancelled(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / main.WINDOWS_PORTABLE_ASSET
            setup = Path(directory) / main.WINDOWS_INSTALLER_ASSET
            target.write_bytes(b"MZtarget")
            setup.write_bytes(b"MZsetup")

            err = OSError(13, "The requested operation requires elevation")
            err.winerror = 740
            shell_exec = mock.MagicMock(return_value=5)

            with (
                mock.patch.object(main.sys, "frozen", True, create=True),
                mock.patch.object(main.sys, "platform", "win32"),
                mock.patch.object(main.sys, "executable", str(target)),
                mock.patch("main.subprocess.Popen", side_effect=err),
                mock.patch.object(main.ctypes.windll.shell32, "ShellExecuteW", shell_exec),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    self.api._launch_silent_installer(setup)

            self.assertIn("صلاحيات المسؤول", str(ctx.exception))

    def test_restart_dispatches_verified_portable_update_then_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            update = Path(directory) / "SDN_Update_Portable.exe"
            update.write_bytes(b"MZ" + os.urandom(1024 * 1024))
            self.api.pending_update_path = str(update)
            self.api.pending_update_kind = "portable"
            self.api.pending_update_sha256 = main.hashlib.sha256(update.read_bytes()).hexdigest()
            self.api.pending_update_size = update.stat().st_size

            with (
                mock.patch.object(self.api, "_launch_portable_updater") as launcher,
                mock.patch("main.time.sleep"),
                mock.patch("main.os._exit") as exit_process,
            ):
                result = self.api.restart_and_apply_update(str(update))

            self.assertTrue(result["success"])
            launcher.assert_called_once_with(update.resolve())
            exit_process.assert_called_once_with(0)

    def test_restart_rejects_a_download_modified_after_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            update = Path(directory) / "SDN_Update_Portable.exe"
            update.write_bytes(b"MZ" + os.urandom(1024 * 1024))
            self.api.pending_update_path = str(update)
            self.api.pending_update_kind = "portable"
            self.api.pending_update_sha256 = main.hashlib.sha256(update.read_bytes()).hexdigest()
            self.api.pending_update_size = update.stat().st_size
            update.write_bytes(update.read_bytes()[:-1] + b"X")

            with mock.patch.object(self.api, "_launch_portable_updater") as launcher:
                result = self.api.restart_and_apply_update(str(update))

            self.assertFalse(result["success"])
            self.assertIn("بصمة", result["error"])
            launcher.assert_not_called()


class HotpatchBundleTests(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(main.DownloaderBridgeAPI)
        self.api.latest_update_info = None
        self.api._update_download_active = False
        self.api._update_restart_started = False
        self.api.pending_update_path = None
        self.api.pending_update_kind = None
        self.api.pending_update_sha256 = None
        self.api.pending_update_size = None
        self.api._window = None

    def _create_sample_tree(self, root: Path, version: str = "99.1.0") -> Path:
        (root / "ui").mkdir(parents=True, exist_ok=True)
        (root / "extension" / "icons").mkdir(parents=True, exist_ok=True)
        (root / "locales").mkdir(parents=True, exist_ok=True)
        (root / "ui" / "index.html").write_text(f"<html><body>SDN v{version}</body></html>", encoding="utf-8")
        (root / "version.py").write_text(f'APP_VERSION = "{version}"\n', encoding="utf-8")
        (root / "extension" / "manifest.json").write_text('{"manifest_version": 3}', encoding="utf-8")
        (root / "extension" / "icons" / "icon16.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        (root / "locales" / "ar.json").write_text('{"ok": true}', encoding="utf-8")
        return root

    def test_pack_and_verify_spkg_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            src = self._create_sample_tree(tmp / "src", version="99.1.0")
            out_spkg = tmp / "auramedia-update.spkg"

            summary = bundle_updater.pack_directory_to_spkg(
                source_root=src,
                output_path=out_spkg,
                version="99.1.0",
                include_paths=["ui/index.html", "version.py", "extension", "locales"],
                min_core_version="1.0.119",
            )
            self.assertTrue(out_spkg.is_file())
            self.assertEqual(summary["version"], "99.1.0")
            self.assertEqual(summary["file_count"], 5)
            raw_gz = out_spkg.read_bytes()
            self.assertTrue(raw_gz.startswith(b"\x1f\x8b"))
            self.assertLess(summary["compressed_bytes"], 10 * 1024)

            manifest, items = bundle_updater.parse_and_verify_spkg(
                out_spkg, expected_version="99.1.0", bundled_version="1.0.119"
            )
            self.assertEqual(manifest["format"], "SPKG1")
            item_map = dict(items)
            self.assertIn("ui/index.html", item_map)
            self.assertIn(b"SDN v99.1.0", item_map["ui/index.html"])
            self.assertIn("extension/manifest.json", item_map)
            self.assertIn("locales/ar.json", item_map)

    def test_spkg_rejects_path_traversal(self):
        for bad_path in ("../escape.py", "/abs/path.py", r"ui\index.html", "C:evil.py", "ui/../../evil.py"):
            with self.assertRaises(bundle_updater.BundleVerificationError):
                bundle_updater.safe_relative_path(bad_path)

        # Also test a hand-crafted malicious SPKG1 archive with traversal in manifest
        with tempfile.TemporaryDirectory() as directory:
            bad_spkg = Path(directory) / "evil.spkg"
            payload = b"pwn"
            manifest = {
                "format": "SPKG1",
                "version": "99.1.0",
                "min_core_version": "1.0.119",
                "files": [
                    {"path": "../escape.py", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
                ],
            }
            meta_bytes = json.dumps(manifest).encode("utf-8")
            raw = bundle_updater.SPKG_MAGIC + struct.pack(">I", len(meta_bytes)) + meta_bytes + payload
            bad_spkg.write_bytes(gzip.compress(raw))

            with self.assertRaises(bundle_updater.BundleVerificationError):
                bundle_updater.parse_and_verify_spkg(bad_spkg)

    def test_spkg_rejects_corrupted_file_sha256(self):
        with tempfile.TemporaryDirectory() as directory:
            spkg = Path(directory) / "corrupt.spkg"
            html_bytes = b"<html>good</html>"
            manifest = {
                "format": "SPKG1",
                "version": "99.1.0",
                "min_core_version": "1.0.119",
                "files": [
                    {"path": "ui/index.html", "size": len(html_bytes), "sha256": "0" * 64}
                ],
            }
            meta_bytes = json.dumps(manifest).encode("utf-8")
            raw = bundle_updater.SPKG_MAGIC + struct.pack(">I", len(meta_bytes)) + meta_bytes + html_bytes
            spkg.write_bytes(gzip.compress(raw))

            with self.assertRaises(bundle_updater.BundleVerificationError):
                bundle_updater.parse_and_verify_spkg(spkg)

    def test_spkg_rejects_min_core_version_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            spkg = Path(directory) / "future_core.spkg"
            gz_bytes, _ = bundle_updater.pack_spkg_bytes(
                version="2.0.0",
                file_map={"ui/index.html": b"<html>v2</html>"},
                min_core_version="2.0.0",
            )
            spkg.write_bytes(gz_bytes)

            with self.assertRaises(bundle_updater.HotpatchRequiresFullUpdateError):
                bundle_updater.parse_and_verify_spkg(spkg, bundled_version="1.0.119")

    def test_stage_commit_activate_and_rollback_on_repeated_crash(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            base_dir = tmp / "sdn_appdata"
            spkg = tmp / "auramedia-update.spkg"
            gz_bytes, _ = bundle_updater.pack_spkg_bytes(
                version="99.2.0",
                file_map={"ui/index.html": b"<html>v99.2.0</html>", "version.py": b'APP_VERSION = "99.2.0"\n'},
                min_core_version="1.0.119",
            )
            spkg.write_bytes(gz_bytes)

            bundle_updater.stage_spkg_bundle(spkg, expected_version="99.2.0", bundled_version="1.0.119", base_dir=base_dir)
            committed = bundle_updater.commit_staged_bundle(base_dir=base_dir)
            self.assertEqual(committed["version"], "99.2.0")

            # Healthy boot clears boot marker
            active = bundle_updater.activate_live_update("1.0.119", base_dir=base_dir, inject_sys_path=False)
            self.assertIsNotNone(active)
            self.assertEqual(active["version"], "99.2.0")
            bundle_updater.mark_live_update_healthy(base_dir=base_dir)
            self.assertFalse(bundle_updater.get_live_update_paths(base_dir)["boot_marker"].exists())

            # Simulate MAX_BOOT_FAILURES crashed boots without mark_live_update_healthy()
            for _ in range(bundle_updater.MAX_BOOT_FAILURES):
                res = bundle_updater.activate_live_update("1.0.119", base_dir=base_dir, inject_sys_path=False)
                self.assertIsNotNone(res)

            # Next boot auto-rolls back and removes live-update
            rolled_back = bundle_updater.activate_live_update("1.0.119", base_dir=base_dir, inject_sys_path=False)
            self.assertIsNone(rolled_back)
            self.assertFalse(bundle_updater.get_live_update_paths(base_dir)["live_dir"].exists())

    def test_activate_cleans_up_stale_live_update_when_bundled_is_newer(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            base_dir = tmp / "sdn_appdata"
            spkg = tmp / "auramedia-update.spkg"
            gz_bytes, _ = bundle_updater.pack_spkg_bytes(
                version="1.0.120",
                file_map={"ui/index.html": b"<html>v1.0.120</html>"},
                min_core_version="1.0.119",
            )
            spkg.write_bytes(gz_bytes)

            bundle_updater.stage_spkg_bundle(spkg, expected_version="1.0.120", base_dir=base_dir)
            bundle_updater.commit_staged_bundle(base_dir=base_dir)
            live_dir = bundle_updater.get_live_update_paths(base_dir)["live_dir"]
            self.assertTrue(live_dir.is_dir())

            # Newer full EXE installed (v1.0.125) -> stale live-update removed and ignored
            res = bundle_updater.activate_live_update("1.0.125", base_dir=base_dir, inject_sys_path=False)
            self.assertIsNone(res)
            self.assertFalse(live_dir.exists())

    def test_check_app_update_prefers_hotpatch_when_spkg_present(self):
        payload = {
            "tag_name": "v99.5.0",
            "html_url": "https://github.com/example/release",
            "assets": [
                {
                    "name": main.WINDOWS_HOTPATCH_ASSET,
                    "browser_download_url": "https://github.com/example/auramedia-update.spkg",
                    "digest": "sha256:" + ("c" * 64),
                    "size": 165000,
                },
                {
                    "name": main.WINDOWS_INSTALLER_ASSET,
                    "browser_download_url": "https://github.com/example/setup.exe",
                    "digest": "sha256:" + ("a" * 64),
                    "size": 70000000,
                },
                {
                    "name": main.WINDOWS_PORTABLE_ASSET,
                    "browser_download_url": "https://github.com/example/portable.exe",
                    "digest": "sha256:" + ("b" * 64),
                    "size": 52000000,
                },
            ],
        }
        with mock.patch("urllib.request.urlopen", return_value=FakeReleaseResponse(payload)):
            result = self.api.check_app_update()

        self.assertTrue(result["has_update"])
        self.assertEqual(result["update_kind"], "hotpatch")
        self.assertEqual(result["download_url"], "https://github.com/example/auramedia-update.spkg")
        self.assertEqual(result["hotpatch_sha256"], "c" * 64)
        self.assertEqual(result["portable_url"], "https://github.com/example/portable.exe")
        self.assertEqual(result["installer_url"], "https://github.com/example/setup.exe")

    def test_select_update_package_prefers_hotpatch_over_portable_and_installer(self):
        update_info = {
            "hotpatch_url": "https://github.com/example/auramedia-update.spkg",
            "hotpatch_sha256": "3" * 64,
            "hotpatch_size": 150000,
            "portable_url": "https://github.com/example/portable.exe",
            "portable_sha256": "1" * 64,
            "portable_size": 52000000,
            "installer_url": "https://github.com/example/setup.exe",
            "installer_sha256": "2" * 64,
            "installer_size": 70000000,
        }
        with mock.patch.object(self.api, "_can_apply_hotpatch", return_value=True):
            chosen = self.api._select_update_package(update_info)
        self.assertEqual(chosen["kind"], "hotpatch")

        with (
            mock.patch.object(self.api, "_can_apply_hotpatch", return_value=False),
            mock.patch.object(self.api, "_is_installed_instance", return_value=False),
            mock.patch.object(self.api, "_can_replace_current_executable", return_value=True),
        ):
            fallback = self.api._select_update_package(update_info)
        self.assertEqual(fallback["kind"], "portable")

    def test_restart_commits_hotpatch_and_relaunches_without_powershell(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            base_dir = tmp / "sdn_appdata"
            spkg = tmp / "SDN_Update_Hotpatch.spkg"
            gz_bytes, _ = bundle_updater.pack_spkg_bytes(
                version="99.9.0",
                file_map={"ui/index.html": b"<html>v99.9.0</html>"},
                min_core_version="1.0.119",
            )
            spkg.write_bytes(gz_bytes)
            bundle_updater.stage_spkg_bundle(spkg, expected_version="99.9.0", base_dir=base_dir)

            self.api.pending_update_path = str(spkg)
            self.api.pending_update_kind = "hotpatch"
            self.api.pending_update_sha256 = hashlib.sha256(gz_bytes).hexdigest()
            self.api.pending_update_size = len(gz_bytes)

            call_order = []
            mock_window = mock.MagicMock()
            mock_window.destroy.side_effect = lambda: call_order.append("destroy")
            self.api._window = mock_window

            def _fake_popen(*args, **kwargs):
                call_order.append("popen")
                return mock.MagicMock()

            orig_commit = bundle_updater.commit_staged_bundle
            with (
                mock.patch.dict(os.environ, {"_MEIPASS2": r"C:\old\_MEI123"}, clear=False),
                mock.patch.object(
                    bundle_updater,
                    "commit_staged_bundle",
                    side_effect=lambda **kw: orig_commit(base_dir=base_dir, fallback_spkg_path=kw.get("fallback_spkg_path")),
                ),
                mock.patch("main.subprocess.Popen", side_effect=_fake_popen) as popen,
                mock.patch("main.time.sleep"),
                mock.patch("main.os._exit") as exit_process,
            ):
                result = self.api.restart_and_apply_update(str(spkg))

            self.assertTrue(result["success"])
            popen.assert_called_once()
            self.assertEqual(call_order, ["popen", "destroy"])
            cmd = popen.call_args.args[0]
            env = popen.call_args.kwargs.get("env") or {}
            self.assertIn("--sdn-restarting", cmd)
            self.assertEqual(env.get("PYINSTALLER_RESET_ENVIRONMENT"), "1")
            self.assertNotIn("_MEIPASS2", env)
            self.assertFalse(any("powershell" in str(part).lower() for part in cmd))
            exit_process.assert_called_once_with(0)
            self.assertTrue((bundle_updater.get_live_update_paths(base_dir)["live_dir"] / "ui" / "index.html").is_file())

    def test_webview_http_cache_purged_on_version_change_preserving_local_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            ud = Path(directory) / "WebView2_Data"
            http_cache = ud / "EBWebView" / "Default" / "Cache" / "Cache_Data"
            code_cache = ud / "EBWebView" / "Default" / "Code Cache" / "js"
            local_storage = ud / "EBWebView" / "Default" / "Local Storage"
            http_cache.mkdir(parents=True)
            code_cache.mkdir(parents=True)
            local_storage.mkdir(parents=True)
            (http_cache / "stale_index").write_bytes(b"old-v123")
            (code_cache / "stale_js").write_bytes(b"old-js")
            (local_storage / "prefs.db").write_bytes(b"keep-me")

            main._purge_stale_webview_http_cache(str(ud), "1.0.125")
            self.assertFalse((ud / "EBWebView" / "Default" / "Cache").exists())
            self.assertFalse((ud / "EBWebView" / "Default" / "Code Cache").exists())
            self.assertTrue((local_storage / "prefs.db").is_file())
            self.assertEqual((ud / ".last_ui_version").read_text(encoding="utf-8").strip(), "1.0.125")

            # Same version again -> does not wipe newly created cache
            http_cache.mkdir(parents=True)
            (http_cache / "fresh").write_bytes(b"ok")
            main._purge_stale_webview_http_cache(str(ud), "1.0.125")
            self.assertTrue((http_cache / "fresh").is_file())

    def test_bottle_static_file_sets_nocache_headers(self):
        import bottle
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "index.html").write_text("<html>fresh</html>", encoding="utf-8")
            resp = bottle.static_file("index.html", root=directory)
            try:
                self.assertIn("no-store", str(resp.get_header("Cache-Control") or ""))
                self.assertEqual(resp.get_header("Pragma"), "no-cache")
            finally:
                if hasattr(resp, "body") and hasattr(resp.body, "close"):
                    resp.body.close()


if __name__ == "__main__":
    unittest.main()
