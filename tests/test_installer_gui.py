import os
import sys
import unittest
import tempfile
import json
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from installer_gui import (
    check_dir_is_installation,
    find_existing_installation,
    InstallerAPI,
    APP_VERSION,
    _fast_copy_file,
    _files_match_fast,
)

class TestInstallerGUI(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_check_dir_nonexistent(self):
        is_inst, ver = check_dir_is_installation(os.path.join(self.temp_dir.name, "does_not_exist"))
        self.assertFalse(is_inst)
        self.assertIsNone(ver)

    def test_check_dir_empty(self):
        is_inst, ver = check_dir_is_installation(self.temp_dir.name)
        self.assertFalse(is_inst)
        self.assertIsNone(ver)

    def test_check_dir_with_exe(self):
        exe_path = os.path.join(self.temp_dir.name, "AuraMedia.exe")
        with open(exe_path, "w") as f:
            f.write("mock_exe")
        is_inst, ver = check_dir_is_installation(self.temp_dir.name)
        self.assertTrue(is_inst)
        self.assertIsNone(ver)

    def test_check_dir_with_version_json(self):
        with open(os.path.join(self.temp_dir.name, "AuraMedia.exe"), "w", encoding="utf-8") as f:
            f.write("mock_exe")
        vjson_path = os.path.join(self.temp_dir.name, "version.json")
        with open(vjson_path, "w", encoding="utf-8") as f:
            json.dump({"version": "1.0.6", "name": "AuraMedia"}, f)
        is_inst, ver = check_dir_is_installation(self.temp_dir.name)
        self.assertTrue(is_inst)
        self.assertEqual(ver, "1.0.6")

    def test_api_get_install_info(self):
        api = InstallerAPI()
        info = api.get_install_info()
        self.assertIn("install_dir", info)
        self.assertIn("is_update", info)
        self.assertIn("existing_version", info)
        self.assertIn("app_version", info)
        self.assertEqual(info["app_version"], APP_VERSION)

    def test_api_start_install_no_double_append(self):
        api = InstallerAPI()
        existing_path = self.temp_dir.name
        # Create executable + version.json so it's treated as existing install
        with open(os.path.join(existing_path, "AuraMedia.exe"), "w", encoding="utf-8") as f:
            f.write("mock_exe")
        with open(os.path.join(existing_path, "version.json"), "w", encoding="utf-8") as f:
            json.dump({"version": "1.0.6"}, f)

        with patch.object(api, '_run_installation') as mock_run:
            api.start_install(existing_path, create_desktop=False)
            self.assertEqual(api.install_dir, existing_path)
            self.assertTrue(api.is_update)

    def test_fast_copy_and_match_helpers(self):
        src = os.path.join(self.temp_dir.name, "src.bin")
        dst = os.path.join(self.temp_dir.name, "sub", "dst.bin")
        with open(src, "wb") as f:
            f.write(b"SDN" * 50000)
        self.assertFalse(_files_match_fast(src, dst))
        _fast_copy_file(src, dst)
        self.assertTrue(_files_match_fast(src, dst))

    def test_organize_downloads_and_media_magic_guards(self):
        import main
        api = main.DownloaderBridgeAPI.__new__(main.DownloaderBridgeAPI)
        api.save_dir = self.temp_dir.name
        api._history_lock = main.threading.RLock()
        api._read_history_raw = lambda: []
        api._atomic_write_json = lambda p, d: None

        for name in ("clip.mp4", "song.mp3", "alert_ringtone.mp3", "anim.gif", "in_progress.part"):
            with open(os.path.join(self.temp_dir.name, name), "wb") as f:
                f.write(b"data")

        res = api.organize_downloads_folder()
        self.assertTrue(res["ok"])
        self.assertEqual(res["moved"], 4)
        self.assertTrue(os.path.isfile(os.path.join(self.temp_dir.name, "فيديوهات", "clip.mp4")))
        self.assertTrue(os.path.isfile(os.path.join(self.temp_dir.name, "صوتيات", "song.mp3")))
        self.assertTrue(os.path.isfile(os.path.join(self.temp_dir.name, "نغمات", "alert_ringtone.mp3")))
        self.assertTrue(os.path.isfile(os.path.join(self.temp_dir.name, "صور متحركة GIF", "anim.gif")))
        self.assertTrue(os.path.isfile(os.path.join(self.temp_dir.name, "in_progress.part")))

        bad = api.convert_local_media(os.path.join(self.temp_dir.name, "missing.mp4"), "mp3")
        self.assertFalse(bad["ok"])
        bad_mode = api.convert_local_media(os.path.join(self.temp_dir.name, "فيديوهات", "clip.mp4"), "unknown")
        self.assertFalse(bad_mode["ok"])

    def test_v1094_ytdlp_wheel_staging_and_extension_folder(self):
        import zipfile
        import downloader
        import main

        whl_path = os.path.join(self.temp_dir.name, "fake_ytdlp.whl")
        target_dir = os.path.join(self.temp_dir.name, "ytdlp_out")
        with zipfile.ZipFile(whl_path, "w") as zf:
            zf.writestr("yt_dlp/__init__.py", "__version__ = '2026.01.01'\n")
        downloader._extract_ytdlp_wheel(whl_path, target_dir)
        self.assertTrue(os.path.isfile(os.path.join(target_dir, "yt_dlp", "__init__.py")))

        api = main.DownloaderBridgeAPI.__new__(main.DownloaderBridgeAPI)
        ext_dir = api.get_extension_folder()
        self.assertTrue(os.path.isdir(ext_dir))
        self.assertTrue(os.path.isfile(os.path.join(ext_dir, "manifest.json")))
        self.assertTrue(os.path.isfile(os.path.join(ext_dir, "content.js")))

        self.assertIn("window.chrome.webview.postMessage", main.YOUTUBE_IDM_ADBLOCK_SCRIPT)
        self.assertIn("isPlaylistPage:", main.YOUTUBE_IDM_ADBLOCK_SCRIPT)

    def test_v1094_extension_http_handler_ping_and_download(self):
        import http.server
        import threading
        import urllib.request
        import main

        mock_api = MagicMock()
        mock_api._dl_state_lock = threading.RLock()
        mock_api._download_thread = None
        mock_api.quick_download_from_browser.return_value = {"success": True}

        prev_api = main.ExtensionHTTPHandler.bridge_api
        prev_tok = main.ExtensionHTTPHandler.auth_token
        main.ExtensionHTTPHandler.bridge_api = mock_api
        main.ExtensionHTTPHandler.auth_token = ""
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), main.ExtensionHTTPHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            req_ping = urllib.request.Request(
                f"http://127.0.0.1:{port}/ping",
                headers={"Origin": "chrome-extension://abcdefghijklmnop"},
            )
            with urllib.request.urlopen(req_ping, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["status"], "ok")
                self.assertIn("version", data)
                self.assertFalse(data["busy"])

            body = json.dumps({
                "action": "download",
                "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "quality": "1080p",
                "mode": "single",
            }).encode("utf-8")
            req_dl = urllib.request.Request(
                f"http://127.0.0.1:{port}/",
                data=body,
                method="POST",
                headers={
                    "Origin": "chrome-extension://abcdefghijklmnop",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req_dl, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["status"], "ok")
                self.assertTrue(data["success"])
            mock_api.quick_download_from_browser.assert_called_once_with(
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                quality="1080p",
                mode="single",
                force=False,
                title=None,
            )
        finally:
            server.shutdown()
            server.server_close()
            main.ExtensionHTTPHandler.bridge_api = prev_api
            main.ExtensionHTTPHandler.auth_token = prev_tok

    def test_v1095_install_extension_page_and_open_folder_csrf(self):
        import http.server
        import threading
        import urllib.request
        import urllib.error
        import main

        mock_api = MagicMock()
        mock_api.get_extension_folder.return_value = self.temp_dir.name
        mock_api.open_extension_folder.return_value = {"ok": True, "path": self.temp_dir.name}

        prev_api = main.ExtensionHTTPHandler.bridge_api
        main.ExtensionHTTPHandler.bridge_api = mock_api
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), main.ExtensionHTTPHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/install-extension", timeout=3) as resp:
                html = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertIn("SDN_EXT_INSTALLED", html)
                self.assertIn("openFolderBtn", html)

            # Wrong origin rejected
            req_bad_origin = urllib.request.Request(
                f"http://127.0.0.1:{port}/open-ext-folder",
                data=json.dumps({"nonce": main._SETUP_PAGE_NONCE}).encode("utf-8"),
                method="POST",
                headers={"Origin": "https://evil.example", "Content-Type": "application/json"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_bad_origin, timeout=3)
            self.assertEqual(ctx.exception.code, 403)

            # Valid local origin + valid nonce succeeds
            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{port}/open-ext-folder",
                data=json.dumps({"nonce": main._SETUP_PAGE_NONCE}).encode("utf-8"),
                method="POST",
                headers={"Origin": "http://127.0.0.1:4567", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req_ok, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["status"], "ok")
            mock_api.open_extension_folder.assert_called_once()
        finally:
            server.shutdown()
            server.server_close()
            main.ExtensionHTTPHandler.bridge_api = prev_api

    def test_v1097_webview2_on_script_notify_ipc_and_cancel_aborts_playlist(self):
        import main
        import downloader

        # 1. Verify EdgeChrome.on_script_notify intercepts __sdn_ipc payloads cleanly (Windows WebView2)
        if hasattr(main, "_sdn_on_script_notify"):
            mock_api = MagicMock()
            prev_global = main._global_downloader_api
            main._global_downloader_api = mock_api

            class _FakeArgs:
                def __init__(self, raw):
                    self._raw = raw
                def get_WebMessageAsJson(self):
                    return self._raw

            try:
                inner = json.dumps({
                    "__sdn_ipc": True,
                    "token": main._NATIVE_IPC_SECRET,
                    "cmd": "download",
                    "url": "https://www.youtube.com/watch?v=abc12345678&list=RDabc12345678",
                    "quality": "mp3",
                    "mode": "playlist_all",
                    "force": "0",
                    "title": "Mix ATP 2026",
                })
                args_dl = _FakeArgs(json.dumps(inner))
                with patch.object(main, "_dispatch_native_ipc_params") as mock_disp:
                    main._sdn_on_script_notify(MagicMock(), MagicMock(), args_dl)
                    mock_disp.assert_called_once()
                    cmd, payload = mock_disp.call_args[0]
                    self.assertEqual(cmd, "download")
                    self.assertEqual(payload["quality"], "mp3")
                    self.assertEqual(payload["mode"], "playlist_all")

                inner_cancel = json.dumps({
                    "__sdn_ipc": True,
                    "token": main._NATIVE_IPC_SECRET,
                    "cmd": "cancel",
                })
                with patch.object(main, "_dispatch_native_ipc_params") as mock_disp:
                    main._sdn_on_script_notify(MagicMock(), MagicMock(), _FakeArgs(json.dumps(inner_cancel)))
                    mock_disp.assert_called_once()
                    self.assertEqual(mock_disp.call_args[0][0], "cancel")

                bad_tok = json.dumps({"__sdn_ipc": True, "token": "wrong", "cmd": "download"})
                with patch.object(main, "_dispatch_native_ipc_params") as mock_disp:
                    main._sdn_on_script_notify(MagicMock(), MagicMock(), _FakeArgs(json.dumps(bad_tok)))
                    mock_disp.assert_not_called()
            finally:
                main._global_downloader_api = prev_global

        # 2. Verify _AbortPlaylistNow is a BaseException (cannot be swallowed by yt-dlp ignoreerrors=True!)
        self.assertTrue(issubclass(downloader._AbortPlaylistNow, BaseException))
        self.assertFalse(issubclass(downloader._AbortPlaylistNow, Exception))

        dl = downloader.MediaDownloader()
        calls = []

        class _FakeYDL:
            def __init__(self, opts):
                self.opts = opts
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def extract_info(self, url, download=True):
                hook = self.opts["progress_hooks"][0]
                for idx in (1, 2, 3):
                    calls.append(idx)
                    dl.cancel()
                    try:
                        hook({"status": "downloading", "info_dict": {"id": f"vid{idx}", "playlist_index": idx}})
                    except Exception:
                        # Simulates yt-dlp ignoreerrors=True catching Exception!
                        continue
                return {"entries": []}

        with patch.object(downloader.yt_dlp, "YoutubeDL", _FakeYDL):
            with self.assertRaises(downloader.DownloadCancelled):
                dl.download(
                    "https://www.youtube.com/playlist?list=PL1234567890",
                    {"type": "audio", "ext": "mp3", "is_playlist": True, "media_title": "Test Mix"},
                    self.temp_dir.name,
                )
        # Must stop on item 1 — NEVER advance to item 2 or 3!
        self.assertEqual(calls, [1])
        self.assertTrue(os.path.isdir(os.path.join(self.temp_dir.name, "Test Mix")))

    def test_v1099_trusted_html_ytdlp_version_gate_and_no_idm_branding(self):
        import main
        import downloader

        # 1. Zero .innerHTML assignments in YouTube injected script (TrustedHTML CSP safety!)
        self.assertNotIn(".innerHTML", main.YOUTUBE_IDM_ADBLOCK_SCRIPT)
        self.assertIn("sdnBarOpenBtn", main.YOUTUBE_IDM_ADBLOCK_SCRIPT)

        # 2. Version comparison prevents stale yt_dlp_update from downgrading newer bundled yt_dlp
        self.assertLess(
            downloader._parse_ver_nums("2026.12.06"),
            downloader._parse_ver_nums("2026.12.12"),
        )
        # 3. _common_ydl_options must NOT force player_skip=['configs'] (avoids yt-dlp UnboundLocalError)
        opts = downloader._common_ydl_options()
        self.assertNotIn("extractor_args", opts)

        # 4. Zero third-party "IDM" user-facing branding in setup page & extension manifests
        html_setup = main._render_extension_setup_html("C:\\ext", "Google Chrome", "chrome://extensions", "nonce")
        self.assertNotIn("IDM", html_setup)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ("extension/manifest.json", "extension/manifest.firefox.json", "extension/install.html"):
            with open(os.path.join(root, rel), encoding="utf-8") as fh:
                txt = fh.read()
            self.assertNotIn("IDM", txt, f"IDM branding leaked in {rel}")

    def test_v10101_open_chrome_extension_setup_no_import_error_and_bump_preserves_ids(self):
        import main
        import version
        import bump_version

        # 1. version.py must always expose CHROME_WEB_STORE_ID & EDGE_ADDONS_ID
        self.assertTrue(hasattr(version, "CHROME_WEB_STORE_ID"))
        self.assertTrue(hasattr(version, "EDGE_ADDONS_ID"))

        # 2. bump_version.update_version_py must preserve CHROME_WEB_STORE_ID & EDGE_ADDONS_ID
        tmp_root = self.temp_dir.name
        ver_path = os.path.join(tmp_root, "version.py")
        with open(ver_path, "w", encoding="utf-8") as f:
            f.write(
                'APP_VERSION = "1.0.100"\n'
                'GITHUB_REPO = "samer20032020-dev/sdn-downloader-ultra"\n'
                'RELEASE_TAG = f"v{APP_VERSION}"\n'
                'CHROME_WEB_STORE_ID = "abc123"\n'
                'EDGE_ADDONS_ID = "def456"\n'
            )
        with patch.object(bump_version, "ROOT", bump_version.Path(tmp_root)):
            bump_version.update_version_py("1.0.101")
        with open(ver_path, encoding="utf-8") as fh:
            bumped_txt = fh.read()
        self.assertIn('APP_VERSION = "1.0.101"', bumped_txt)
        self.assertIn('CHROME_WEB_STORE_ID = "abc123"', bumped_txt)
        self.assertIn('EDGE_ADDONS_ID = "def456"', bumped_txt)

        # 3. open_chrome_extension_setup must succeed cleanly (no ImportError/NameError)
        api = main.DownloaderBridgeAPI.__new__(main.DownloaderBridgeAPI)
        fake_chrome = os.path.join(tmp_root, "chrome.exe")
        with open(fake_chrome, "wb") as f:
            f.write(b"MZ")

        with patch.object(main, "_find_installed_chromium_browser", return_value=("Google Chrome", fake_chrome, "chrome://extensions")), \
             patch.object(main.subprocess, "Popen") as mock_popen, \
             patch.object(main.threading, "Timer") as mock_timer, \
             patch.object(main.socket, "create_connection", side_effect=OSError("port closed")):
            res = api.open_chrome_extension_setup()
            self.assertTrue(res.get("ok"), f"Expected ok=True, got: {res}")
            self.assertEqual(res.get("browser"), "Google Chrome")
            self.assertTrue(res.get("ext_dir"))
            mock_popen.assert_called_once()
            launched_cmd = mock_popen.call_args[0][0]
            self.assertEqual(launched_cmd[0], fake_chrome)
            self.assertEqual(launched_cmd[1], "chrome://extensions")
            # When port 4567 is unreachable, must fall back to local install.html rather than dead localhost URL
            self.assertTrue(launched_cmd[2].startswith("file:///") and launched_cmd[2].endswith("/install.html"))
            mock_timer.assert_called_once()

        # 4. Quoted Registry path in _find_installed_chromium_browser must still resolve cleanly
        class _FakeRegKey:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        import winreg
        with patch.object(winreg, "OpenKey", return_value=_FakeRegKey()), \
             patch.object(winreg, "QueryValueEx", return_value=(f'"{fake_chrome}"', 1)):
            b_name, b_exe, b_ext = main._find_installed_chromium_browser()
            self.assertEqual(b_name, "Google Chrome")
            self.assertEqual(b_exe, fake_chrome)
            self.assertEqual(b_ext, "chrome://extensions")

    def test_v10105_parallel_playlist_speed_and_translucent_hud(self):
        import main
        import downloader

        # 1. Verify high-throughput defaults
        opts = downloader._common_ydl_options()
        self.assertGreaterEqual(opts["concurrent_fragment_downloads"], 12)
        self.assertGreaterEqual(opts["buffersize"], 1024 * 1024)
        self.assertTrue(
            opts["cachedir"] is False
            or (isinstance(opts["cachedir"], str) and opts["cachedir"].endswith("yt_dlp_cache")),
            f"Unexpected cachedir: {opts['cachedir']!r}",
        )

        # 2. Verify translucent frosted glass YouTube HUD & zero TrustedHTML innerHTML
        self.assertIn("rgba(10, 16, 28, 0.38)", main.YOUTUBE_IDM_ADBLOCK_SCRIPT)
        self.assertNotIn(".innerHTML", main.YOUTUBE_IDM_ADBLOCK_SCRIPT)

        # 3. Verify parallel playlist worker pool runs concurrently, preserves order, and skips existing disk tracks
        pl_dir = os.path.join(self.temp_dir.name, "FastMix")
        os.makedirs(pl_dir, exist_ok=True)
        existing_fp = os.path.join(pl_dir, "002 - Track Two [vid00000002] [MP3].mp3")
        with open(existing_fp, "wb") as fh:
            fh.write(b"ID3" + b"0" * 2048)

        active_now = [0]
        peak_concurrent = [0]
        conc_lock = downloader.threading.Lock()
        seen_outtmpls = {}
        progress_events = []

        class _FakeParallelYDL:
            def __init__(self, ydl_opts):
                self.opts = ydl_opts
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def extract_info(self, url, download=True):
                if self.opts.get("extract_flat") == "in_playlist":
                    return {
                        "_type": "playlist",
                        "entries": [
                            {"id": f"vid0000000{i}", "title": f"Track {i}", "url": f"https://www.youtube.com/watch?v=vid0000000{i}", "playlist_index": i}
                            for i in (1, 2, 3, 4)
                        ],
                    }
                with conc_lock:
                    active_now[0] += 1
                    peak_concurrent[0] = max(peak_concurrent[0], active_now[0])
                try:
                    downloader.time.sleep(0.08)
                    vid_id = url.split("v=")[-1]
                    idx_num = int(vid_id[-1])
                    seen_outtmpls[idx_num] = str(self.opts.get("outtmpl") or "")
                    out_fp = os.path.join(pl_dir, f"00{idx_num} - Track {idx_num} [{vid_id}] [MP3].mp3")
                    with open(out_fp, "wb") as fh:
                        fh.write(b"ID3" + b"1" * 2048)
                    for hook in self.opts.get("progress_hooks") or []:
                        hook({"status": "downloading", "downloaded_bytes": 500, "total_bytes": 1000, "speed": 2_000_000, "info_dict": {"title": f"Track {idx_num}"}})
                        hook({"status": "finished", "filename": out_fp, "info_dict": {"title": f"Track {idx_num}", "filepath": out_fp}})
                    return {"id": vid_id, "title": f"Track {idx_num}", "filepath": out_fp}
                finally:
                    with conc_lock:
                        active_now[0] -= 1

        dl = downloader.MediaDownloader()
        with patch.object(downloader.yt_dlp, "YoutubeDL", _FakeParallelYDL):
            res = dl.download(
                "https://www.youtube.com/playlist?list=PLFAST123456",
                {
                    "type": "audio",
                    "ext": "mp3",
                    "is_playlist": True,
                    "playlist_dir": pl_dir,
                    "media_title": "FastMix",
                    "turbo": True,
                    "_force_parallel_for_test": True,
                },
                self.temp_dir.name,
                progress_callback=progress_events.append,
            )

        self.assertGreaterEqual(peak_concurrent[0], 2, "Expected >= 2 playlist items to download concurrently")
        self.assertEqual(res["count"], 4)
        self.assertEqual(res["skipped_count"], 1)
        self.assertEqual(res["new_count"], 3)
        self.assertNotIn(2, seen_outtmpls)  # Track 2 skipped before network fetch!
        self.assertTrue(any("001" in v for v in seen_outtmpls.values()))
        self.assertTrue(any("003" in v for v in seen_outtmpls.values()))
        self.assertTrue(any("004" in v for v in seen_outtmpls.values()))
        self.assertTrue(len(progress_events) >= 2)

    def test_v10106_complete_history_records_playlists_and_singles_and_group_delete(self):
        import main

        with patch.object(os.path, "expanduser", return_value=self.temp_dir.name):
            api = main.DownloaderBridgeAPI.__new__(main.DownloaderBridgeAPI)
            api._history_lock = main.threading.RLock()
            api._window = None
            api.save_dir = self.temp_dir.name

            pl_dir = os.path.join(self.temp_dir.name, "Mix ATP 2026")
            os.makedirs(pl_dir, exist_ok=True)
            mp3_1 = os.path.join(pl_dir, "001 - Song A.mp3")
            mp3_2 = os.path.join(pl_dir, "002 - Song B.mp3")
            single_mp3 = os.path.join(self.temp_dir.name, "Single Hit.mp3")
            for p in (mp3_1, mp3_2, single_mp3):
                with open(p, "wb") as fh:
                    fh.write(b"ID3" + b"0" * 512)

            # 1. Pre-conversion .m4a path resolves cleanly to existing .mp3 on disk!
            pre_conv_m4a = os.path.join(pl_dir, "001 - Song A.m4a")
            ok1 = api._record_download_history_item(
                pre_conv_m4a,
                title="Song A",
                quality="صوت MP3",
                media_type="audio",
                url="https://www.youtube.com/playlist?list=PL1",
                is_playlist_item=True,
                playlist_title="Mix ATP 2026",
                playlist_dir=pl_dir,
                output_ext="mp3",
                notify=False,
            )
            ok2 = api._record_download_history_item(
                mp3_2,
                title="Song B",
                quality="صوت MP3",
                media_type="audio",
                url="https://www.youtube.com/playlist?list=PL1",
                is_playlist_item=True,
                playlist_title="Mix ATP 2026",
                playlist_dir=pl_dir,
                output_ext="mp3",
                notify=False,
            )
            ok3 = api._record_download_history_item(
                single_mp3,
                title="Single Hit",
                quality="صوت MP3 (320kbps)",
                media_type="audio",
                url="https://www.youtube.com/watch?v=abc12345678",
                is_playlist_item=False,
                notify=False,
            )
            self.assertTrue(ok1 and ok2 and ok3)

            hist = api.get_history()
            self.assertEqual(len(hist), 3)
            song_a_entry = next(h for h in hist if h["title"] == "Song A")
            self.assertEqual(os.path.normpath(song_a_entry["filepath"]), os.path.normpath(mp3_1))
            self.assertTrue(song_a_entry["file_exists"])
            self.assertTrue(song_a_entry["is_playlist_item"])
            self.assertEqual(song_a_entry["playlist_title"], "Mix ATP 2026")
            self.assertTrue(song_a_entry["playlist_dir_exists"])

            # 2. delete_history_group removes ONLY that playlist's tracks, leaving single downloads intact
            del_res = api.delete_history_group(pl_dir)
            self.assertTrue(del_res["success"])
            self.assertEqual(del_res["removed"], 2)
            remaining = api.get_history()
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0]["title"], "Single Hit")

    def test_v10107_store_extension_packager_and_privacy_policy(self):
        import zipfile
        from pack_extension_store import pack_extension_store, STORE_FILES

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        privacy_path = os.path.join(root, "privacy.html")
        self.assertTrue(os.path.isfile(privacy_path))
        with open(privacy_path, encoding="utf-8") as fh:
            priv_html = fh.read()
        self.assertIn("127.0.0.1:4567", priv_html)
        self.assertIn("Privacy Policy", priv_html)

        out_zip = os.path.join(self.temp_dir.name, "store_test.zip")
        pack_extension_store(os.path.join(self.temp_dir.name, "store_test.zip") if False else __import__("pathlib").Path(out_zip))
        self.assertTrue(os.path.isfile(out_zip))
        with zipfile.ZipFile(out_zip, "r") as zf:
            self.assertIsNone(zf.testzip())
            names = set(zf.namelist())
            self.assertEqual(names, set(STORE_FILES))
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            self.assertEqual(manifest["manifest_version"], 3)
            # Chrome Web Store policy compliance: no YouTube downloading claim in manifest description
            self.assertNotIn("youtube", manifest["description"].lower())

    def test_v10108_audio_player_redesign_and_permanent_clear_guard(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "ui", "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        # 1. Exact short clear toast requested by user
        self.assertIn("toast('تم حذف القائمة', 'info');", html)
        # 2. switchTab must route through refreshAudioPlaylist (never raw scanMusicLibrary -> addTracksToPlaylist)
        switch_idx = html.index("if (targetId === 'viewMusicPlayer')")
        switch_snippet = html[switch_idx:switch_idx + 220]
        self.assertIn("refreshAudioPlaylist()", switch_snippet)
        self.assertNotIn("scanMusicLibrary", switch_snippet)
        # 3. #emptyMusicPlaylist must be a sibling of #audioPlaylist (not destroyed on innerHTML = '')
        self.assertIn('<div id="audioPlaylist" class="audio-queue-scroll"></div>', html)
        # 4. New cinematic horizontal studio deck + library stage present
        self.assertIn('class="studio-hero-deck"', html)
        self.assertIn('class="studio-library-panel"', html)

    def test_v10109_firefox_amo_packager_and_brave_registry_support(self):
        import zipfile
        import installer_gui
        from pack_extension_store import pack_firefox_extension_amo, STORE_FILES

        # 1. Firefox AMO ZIP packs manifest.firefox.json as manifest.json with gecko ID & zero data_collection_permissions
        ff_zip = os.path.join(self.temp_dir.name, "firefox_amo.zip")
        pack_firefox_extension_amo(__import__("pathlib").Path(ff_zip))
        with zipfile.ZipFile(ff_zip, "r") as zf:
            self.assertIsNone(zf.testzip())
            self.assertEqual(set(zf.namelist()), set(STORE_FILES))
            mf = json.loads(zf.read("manifest.json").decode("utf-8"))
            gecko = mf["browser_specific_settings"]["gecko"]
            self.assertEqual(gecko["id"], "sdn-downloader@sdn.local")
            self.assertEqual(gecko["data_collection_permissions"]["required"], ["none"])

        # 2. register_external_store_extensions registers Chrome, Brave, AND Edge when IDs are populated
        created_keys = []
        class _FakeRegCtx:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def _fake_create_key(hive, path):
            created_keys.append(path)
            return _FakeRegCtx()

        with patch.object(installer_gui, "CHROME_WEB_STORE_ID", "a" * 32), \
             patch.object(installer_gui, "EDGE_ADDONS_ID", "b" * 32), \
             patch.object(installer_gui.winreg, "CreateKey", side_effect=_fake_create_key), \
             patch.object(installer_gui.winreg, "SetValueEx"):
            reg = installer_gui.register_external_store_extensions()
            self.assertIn("chrome", reg)
            self.assertIn("brave", reg)
            self.assertIn("edge", reg)
            self.assertTrue(any("BraveSoftware\\Brave-Browser\\Extensions" in k for k in created_keys))

    def test_v10113_complus_remote_sources_set_before_webview(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for fname in ("installer_gui.py", "main.py"):
            src = open(os.path.join(root, fname), encoding="utf-8").read()
            pos_env = src.find('COMPLUS_LoadFromRemoteSources')
            pos_wv = src.find('import webview')
            self.assertNotEqual(pos_env, -1, f"{fname} must set COMPLUS_LoadFromRemoteSources")
            self.assertNotEqual(pos_wv, -1, f"{fname} must import webview")
            self.assertLess(pos_env, pos_wv, f"{fname} must set COMPLUS_LoadFromRemoteSources before import webview")

    def test_v10114_installer_frameless_drag_and_close_controls(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        gui_src = open(os.path.join(root, "installer_gui.py"), encoding="utf-8").read()
        html_src = open(os.path.join(root, "ui", "installer.html"), encoding="utf-8").read()
        # easy_drag must be False so clicks on X / Minimize / Browse are never swallowed
        self.assertIn("easy_drag=False", gui_src)
        self.assertIn("def minimize_window", gui_src)
        self.assertIn("window.events.loaded", gui_src)
        self.assertIn("pywebview-drag-region", html_src)
        self.assertIn("window.applyInstallInfo = applyInstallInfo", html_src)
        self.assertIn("fetchInstallInfoFromBridge", html_src)

    def test_v10115_specs_collect_webview_and_installer_2col_layout(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for spec_name in ("installer_gui.spec", "build_onefile.spec"):
            spec_src = open(os.path.join(root, spec_name), encoding="utf-8").read()
            self.assertIn("'webview'", spec_src, f"{spec_name} must collect_all('webview')")
            self.assertNotIn("'pywebview'", spec_src, f"{spec_name} must not pass invalid package name 'pywebview'")
        html_src = open(os.path.join(root, "ui", "installer.html"), encoding="utf-8").read()
        self.assertIn('class="drag-strip pywebview-drag-region"', html_src)
        self.assertIn('class="win-controls"', html_src)
        self.assertIn('id="closeBtn"', html_src)
        self.assertIn('id="minBtn"', html_src)
        self.assertIn('class="brand-rail"', html_src)
        self.assertIn('class="stage"', html_src)
        gui_src = open(os.path.join(root, "installer_gui.py"), encoding="utf-8").read()
        self.assertIn("width=680", gui_src)
        self.assertIn("height=490", gui_src)
        self.assertIn("easy_drag=False", gui_src)
        self.assertIn("def minimize_window", gui_src)
        self.assertIn("def close_window", gui_src)

    def test_v10116_uac_elevation_error_recovery_and_animated_installer(self):
        import installer_gui
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        gui_src = open(os.path.join(root, "installer_gui.py"), encoding="utf-8").read()
        html_src = open(os.path.join(root, "ui", "installer.html"), encoding="utf-8").read()

        # 1. Backend helpers and interactive CLI flag support
        self.assertTrue(callable(installer_gui.is_user_admin))
        self.assertTrue(callable(installer_gui._ensure_dir_writable))
        self.assertTrue(hasattr(installer_gui.InstallerAPI, "relaunch_as_admin"))
        self.assertTrue(hasattr(installer_gui.InstallerAPI, "_show_error"))
        self.assertIn("--autostart", gui_src)
        self.assertIn("--dir=", gui_src)

        # 2. Mocked UAC relaunch_as_admin passes runas + --dir + --autostart
        api = installer_gui.InstallerAPI()
        with patch.object(installer_gui.ctypes.windll.shell32, "ShellExecuteW", return_value=42) as mock_se, \
             patch.object(api, "close_window") as mock_close:
            res = api.relaunch_as_admin(r"C:\Program Files\SDN Downloader Ultra", True, False, True)
            self.assertEqual(res, {"ok": True})
            mock_close.assert_called_once()
            args = mock_se.call_args[0]
            self.assertEqual(args[1], "runas")
            self.assertIn('--dir="C:\\Program Files\\SDN Downloader Ultra"', args[3])
            self.assertIn("--autostart", args[3])
            self.assertIn("--launch=0", args[3])

        # 3. Animated UI & Error Recovery panel markers
        for token in (
            "window.showInstallError",
            'id="errorBox"',
            'id="adminRetryBtn"',
            'id="changeDirBtn"',
            'id="retryInstallBtn"',
            'id="mile1"',
            'id="mile2"',
            'id="mile3"',
            "@keyframes emblemFloat",
            "@keyframes ctaSheen",
            "@keyframes barShimmer",
        ):
            self.assertIn(token, html_src, f"ui/installer.html missing {token}")

    def test_v10117_installer_spec_requests_uac_admin(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec_src = open(os.path.join(root, "installer_gui.spec"), encoding="utf-8").read()
        self.assertIn("uac_admin=True", spec_src)
        self.assertIn("runtime_tmpdir=None", spec_src)

    def test_v10118_clean_youtube_mix_playlist_title(self):
        import main
        noisy = (
            "ميكس Sherine – Mathasbnesh (Laylat El Domo' Concert) | شيرين – متحاسبنيش (حفل ليلة الدموع)"
            "التالي: Siilawy - Nassaba (Official Music Video) | سيلاوي - نصابة"
            "ميكس Sherine – Mathasbneshالميكسات عبارة عن قوائم تشغيل تنشئها لك منصة YouTube. 1 / NaN"
        )
        cleaned = main._clean_playlist_title(noisy)
        self.assertLessEqual(len(cleaned), 49)
        self.assertTrue(cleaned.startswith("ميكس Sherine"))
        for bad in ("التالي", "الميكسات عبارة عن", "NaN", "Siilawy"):
            self.assertNotIn(bad, cleaned)

        folder_name = main._clean_playlist_title(noisy, max_len=42, for_folder=True)
        self.assertLessEqual(len(folder_name), 42)
        self.assertNotIn("…", folder_name)
        for ch in '<>:"/\\|?*':
            self.assertNotIn(ch, folder_name)

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        ui_src = open(os.path.join(root, "ui", "index.html"), encoding="utf-8").read()
        self.assertIn("cleanPlaylistDisplayTitle", ui_src)

if __name__ == '__main__':
    unittest.main()
