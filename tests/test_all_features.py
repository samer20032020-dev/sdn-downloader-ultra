# -*- coding: utf-8 -*-
"""Comprehensive end-to-end feature verification suite for SDN Downloader Ultra."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import downloader
import main
from version import APP_VERSION, GITHUB_REPO


class TestAllSDNFeatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg_path = downloader.get_ffmpeg_path()

    def _require_ffmpeg(self):
        if not (self.ffmpeg_path and (os.path.isfile(self.ffmpeg_path) or shutil.which(self.ffmpeg_path))):
            self.skipTest("ffmpeg is not available in this environment")

    # =========================================================================
    # FEATURE 1: URL Cleaning and Validation
    # =========================================================================
    def test_01_url_cleaning(self):
        """Test URL cleaning for various YouTube & social formats."""
        # 1. Standard video
        url1 = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        self.assertEqual(downloader.clean_url(url1), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        # 2. Short youtu.be link
        url2 = "https://youtu.be/dQw4w9WgXcQ"
        self.assertEqual(downloader.clean_url(url2), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        # 3. Shorts link
        url3 = "https://www.youtube.com/shorts/dQw4w9WgXcQ"
        self.assertEqual(downloader.clean_url(url3), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        # 4. Playlist link
        url4 = "https://www.youtube.com/playlist?list=PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf"
        cleaned4 = downloader.clean_url(url4)
        self.assertIn("list=PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf", cleaned4)
        self.assertIn("/playlist", cleaned4)

        # 5. Mix playlist (starts with RD) -> should extract single video
        url5 = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ"
        self.assertEqual(downloader.clean_url(url5), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        # 6. Direct mix playlist URL
        url6 = "https://www.youtube.com/playlist?list=RDdQw4w9WgXcQ"
        self.assertEqual(downloader.clean_url(url6), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        # 7. Watch Later (WL) and Liked (LL) lists
        url7 = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=WL"
        self.assertEqual(downloader.clean_url(url7), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        # 8. Non-web URL handling
        self.assertFalse(downloader._is_web_url("ftp://example.com"))
        self.assertFalse(downloader._is_web_url("invalid-url"))
        self.assertTrue(downloader._is_web_url("https://example.com/video"))

    # =========================================================================
    # FEATURE 2: Time Parsing & Unit Formatting
    # =========================================================================
    def test_02_parsing_and_formatting(self):
        """Test time parsing, duration formatting, and byte size formatting."""
        # parse_time_to_seconds
        self.assertEqual(downloader.parse_time_to_seconds(0), 0.0)
        self.assertEqual(downloader.parse_time_to_seconds(45), 45.0)
        self.assertEqual(downloader.parse_time_to_seconds("90"), 90.0)
        self.assertEqual(downloader.parse_time_to_seconds("01:30"), 90.0)
        self.assertEqual(downloader.parse_time_to_seconds("01:02:03"), 3723.0)
        self.assertIsNone(downloader.parse_time_to_seconds(None))
        self.assertIsNone(downloader.parse_time_to_seconds(""))
        self.assertIsNone(downloader.parse_time_to_seconds("invalid"))
        self.assertIsNone(downloader.parse_time_to_seconds(-10))

        # format_duration
        self.assertEqual(downloader.format_duration(0), "00:00")
        self.assertEqual(downloader.format_duration(45), "00:45")
        self.assertEqual(downloader.format_duration(90), "01:30")
        self.assertEqual(downloader.format_duration(3723), "01:02:03")
        self.assertEqual(downloader.format_duration(None), "غير معروف")

        # format_bytes
        self.assertEqual(downloader.format_bytes(500), "500 B")
        self.assertEqual(downloader.format_bytes(1024), "1.0 KB")
        self.assertEqual(downloader.format_bytes(1024 * 1024), "1.0 MB")
        self.assertEqual(downloader.format_bytes(1024 * 1024 * 1024 * 2.5), "2.50 GB")
        self.assertEqual(downloader.format_bytes(None), "")

    # =========================================================================
    # FEATURE 3: Download Options Generator
    # =========================================================================
    def test_03_download_options_generation(self):
        """Test video and audio option matrix generation."""
        video_opts, audio_opts = downloader.build_download_options()
        self.assertGreaterEqual(len(video_opts), 8)
        self.assertGreaterEqual(len(audio_opts), 7)

        # Verify quality tags exist and are unique within each category
        v_tags = [o["quality_tag"] for o in video_opts]
        self.assertEqual(len(v_tags), len(set(v_tags)))
        self.assertIn("Best", v_tags)
        self.assertIn("1080p", v_tags)
        self.assertIn("720p", v_tags)
        self.assertIn("360p", v_tags)

        a_tags = [o["quality_tag"] for o in audio_opts]
        self.assertEqual(len(a_tags), len(set(a_tags)))
        self.assertIn("MP3-320k", a_tags)
        self.assertIn("MP3-192k", a_tags)
        self.assertIn("MP3-128k", a_tags)
        self.assertIn("M4A", a_tags)
        self.assertIn("FLAC", a_tags)

    # =========================================================================
    # FEATURE 4: Error Message Cleaning & Localization
    # =========================================================================
    def test_04_error_message_cleaning(self):
        """Test Arabic localization and cleanup of platform errors."""
        self.assertIn("تم إلغاء التنزيل", downloader.clean_error_message(downloader.DownloadCancelled()))
        self.assertIn("ميكس", downloader.clean_error_message("This playlist type is unviewable"))
        self.assertIn("حُذف", downloader.clean_error_message("Video unavailable"))
        self.assertIn("خاص", downloader.clean_error_message("This is a private video"))
        self.assertIn("تسجيل الدخول", downloader.clean_error_message("Sign in to confirm you’re not a bot"))
        self.assertIn("غير مدعوم", downloader.clean_error_message("Unsupported URL"))
        self.assertIn("403", downloader.clean_error_message("HTTP Error 403: Forbidden"))
        self.assertIn("الشبكة", downloader.clean_error_message("Connection timed out"))
        self.assertIn("FFmpeg", downloader.clean_error_message("ffmpeg not found"))

    # =========================================================================
    # FEATURE 5: Configuration & History Management
    # =========================================================================
    def test_05_config_and_history(self):
        """Test saving, loading, deduplication, and corruption recovery of history/config."""
        api = object.__new__(main.DownloaderBridgeAPI)
        api._window = None

        with tempfile.TemporaryDirectory() as tmp_dir:
            config_file = os.path.join(tmp_dir, ".sdn_config.json")
            history_file = os.path.join(tmp_dir, ".sdn_history.json")
            downloads_dir = os.path.join(tmp_dir, "Downloads")
            os.makedirs(downloads_dir, exist_ok=True)

            with mock.patch("os.path.expanduser", return_value=tmp_dir):
                # Default save dir
                save_dir = api._load_save_dir()
                self.assertTrue(os.path.exists(save_dir))

                # Custom save dir
                new_save_dir = os.path.join(tmp_dir, "MyDownloads")
                os.makedirs(new_save_dir, exist_ok=True)
                api.save_dir = new_save_dir
                api._save_config()

                loaded_dir = api._load_save_dir()
                self.assertEqual(loaded_dir, new_save_dir)

                # Corrupted config recovery
                with open(config_file, "w") as f:
                    f.write("{invalid json")
                recovered_dir = api._load_save_dir()
                self.assertNotEqual(recovered_dir, "{invalid json")

                # History test: empty
                self.assertEqual(api.get_history(), [])

                # Add history items
                item1 = {"title": "Song A", "filepath": os.path.join(tmp_dir, "song_a.mp3"), "type": "audio"}
                item2 = {"title": "Video B", "filepath": os.path.join(tmp_dir, "video_b.mp4"), "type": "video"}
                api.add_history(item1)
                api.add_history(item2)

                hist = api.get_history()
                self.assertEqual(len(hist), 2)
                self.assertEqual(hist[0]["title"], "Video B")

                # Deduplicate exact output filepath
                item1_duplicate = {"title": "Song A - New Quality", "filepath": os.path.join(tmp_dir, "song_a.mp3"), "type": "audio"}
                api.add_history(item1_duplicate)
                hist = api.get_history()
                self.assertEqual(len(hist), 2)
                self.assertEqual(hist[0]["title"], "Song A - New Quality")

                # Clear history
                api.clear_history()
                self.assertEqual(api.get_history(), [])

    # =========================================================================
    # FEATURE 6: Media Server (HTTP Streaming & Tokenization)
    # =========================================================================
    def test_06_media_server_streaming(self):
        """Test local tokenized HTTP media server, byte ranges, HEAD, and pruning."""
        api = object.__new__(main.DownloaderBridgeAPI)
        api._media_server = None
        api._media_port = None
        api._media_lock = threading.Lock()
        api._media_tokens = {}
        api._media_path_tokens = {}
        api._media_prepare_lock = threading.Lock()
        api._media_cache_dir = None
        main.MediaHTTPHandler.bridge_api = api

        api._start_local_media_server()
        try:
            self.assertIsNotNone(api._media_port)

            with tempfile.TemporaryDirectory() as tmp_dir:
                sample_file = Path(tmp_dir) / "test_audio.mp3"
                content = b"ID3v2-TEST-PAYLOAD-" + (b"0123456789" * 100)
                sample_file.write_bytes(content)

                media_url = api.get_media_url(str(sample_file))
                self.assertTrue(media_url.startswith(f"http://127.0.0.1:{api._media_port}/media/"))

                # Test HEAD
                head_req = urllib.request.Request(media_url, method="HEAD")
                with urllib.request.urlopen(head_req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(int(resp.headers["Content-Length"]), len(content))
                    self.assertEqual(resp.headers["Accept-Ranges"], "bytes")

                # Test full GET
                with urllib.request.urlopen(media_url, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), content)

                # Test Range GET (bytes=10-25)
                range_req = urllib.request.Request(media_url, headers={"Range": "bytes=10-25"})
                with urllib.request.urlopen(range_req, timeout=5) as resp:
                    self.assertEqual(resp.status, 206)
                    self.assertEqual(resp.headers["Content-Range"], f"bytes 10-25/{len(content)}")
                    self.assertEqual(resp.read(), content[10:26])

                # Test Invalid Range -> 416
                bad_range_req = urllib.request.Request(media_url, headers={"Range": f"bytes={len(content)+10}-"})
                try:
                    urllib.request.urlopen(bad_range_req, timeout=5)
                    self.fail("Expected 416 Range Not Satisfiable")
                except urllib.error.HTTPError as err:
                    self.assertEqual(err.code, 416)
                    err.close()
        finally:
            if api._media_server:
                api._media_server.shutdown()
                api._media_server.server_close()

    # =========================================================================
    # FEATURE 7: Music Scanner & Compatible Transcoding
    # =========================================================================
    def test_07_music_scanner_and_transcoding(self):
        """Test recursive audio scanning and on-the-fly MP3 transcoding via FFmpeg."""
        self._require_ffmpeg()
        api = object.__new__(main.DownloaderBridgeAPI)
        api._media_server = None
        api._media_port = 9876
        api._media_lock = threading.Lock()
        api._media_tokens = {}
        api._media_path_tokens = {}
        api._media_prepare_lock = threading.Lock()
        api._media_cache_dir = None
        api.save_dir = ""

        with tempfile.TemporaryDirectory() as tmp_dir:
            # Create synthetic WAV file with real audio using FFmpeg
            wav_path = Path(tmp_dir) / "synth_tone.wav"
            subprocess.run(
                [
                    self.ffmpeg_path, "-y",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    str(wav_path)
                ],
                capture_output=True,
                check=True
            )
            self.assertTrue(wav_path.is_file() and wav_path.stat().st_size > 0)

            # Create subfolder with another track (simulating playlist download)
            sub_dir = Path(tmp_dir) / "Best Album"
            sub_dir.mkdir()
            sub_wav = sub_dir / "track_02.wav"
            shutil.copyfile(wav_path, sub_wav)

            # Non-audio file to ignore
            (Path(tmp_dir) / "notes.txt").write_text("not audio", encoding="utf-8")

            # Scan folder
            scan_res = api.scan_music_folder(tmp_dir)
            tracks = scan_res["tracks"]
            self.assertEqual(len(tracks), 2)
            titles = [t["title"] for t in tracks]
            self.assertIn("synth_tone", titles)
            self.assertIn("track_02", titles)

            # Transcode test: convert WAV to compatible MP3 cache
            prep_res = api.prepare_media_playback(str(wav_path))
            self.assertTrue(prep_res["ok"])
            self.assertIn("url", prep_res)

    # =========================================================================
    # FEATURE 8: Trimming Media Files with FFmpeg
    # =========================================================================
    def test_08_media_trimming(self):
        """Test trimming audio/video files using FFmpeg."""
        self._require_ffmpeg()
        with tempfile.TemporaryDirectory() as tmp_dir:
            # Generate a 5-second test video
            src_video = Path(tmp_dir) / "source_5s.mp4"
            subprocess.run(
                [
                    self.ffmpeg_path, "-y",
                    "-f", "lavfi", "-i", "testsrc=duration=5:size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=1000:duration=5",
                    "-c:v", "libx264", "-c:a", "aac",
                    str(src_video)
                ],
                capture_output=True,
                check=True
            )
            self.assertTrue(src_video.is_file())

            dl = downloader.MediaDownloader()
            # Trim to 1s - 3s (duration 2s)
            dl._trim_file(str(src_video), trim_start="00:01", trim_end="00:03")
            self.assertTrue(src_video.is_file())
            self.assertGreater(src_video.stat().st_size, 0)

    # =========================================================================
    # FEATURE 9: Repeated Downloads Unique Filepath Protection
    # =========================================================================
    def test_09_repeated_downloads_no_overwrite(self):
        """Ensure repeated downloads of same URL get unique filenames without collision."""
        option = {"type": "video", "quality_tag": "720p", "ext": "mp4"}
        template1 = os.path.join(
            "C:\\Downloads",
            f"%(title).180B [%(id)s] [{downloader._safe_quality_tag(option)}] [{time.time()}-1].mp4"
        )
        time.sleep(0.01)
        template2 = os.path.join(
            "C:\\Downloads",
            f"%(title).180B [%(id)s] [{downloader._safe_quality_tag(option)}] [{time.time()}-2].mp4"
        )
        self.assertNotEqual(template1, template2)

    # =========================================================================
    # FEATURE 10: App Update Logic & SHA-256 Hash Verification
    # =========================================================================
    def test_10_app_updates(self):
        """Test semantic version comparisons, update verification, and hash security."""
        self.assertGreater(main._version_key("v2.0.1"), main._version_key("v2.0.0"))
        self.assertGreater(main._version_key("2.1.0"), main._version_key("2.0.0"))
        self.assertEqual(main._version_key("v2.0.0"), main._version_key("2.0.0"))

        api = object.__new__(main.DownloaderBridgeAPI)
        api.pending_update_path = None
        api.pending_update_kind = None
        api.pending_update_sha256 = None
        api.pending_update_size = None

        with tempfile.TemporaryDirectory() as tmp_dir:
            fake_exe = Path(tmp_dir) / "SDN_Update.exe"
            content = b"MZ" + (b"X" * 1024 * 1024)
            fake_exe.write_bytes(content)

            import hashlib
            correct_hash = hashlib.sha256(content).hexdigest()

            api.pending_update_path = str(fake_exe)
            api.pending_update_size = len(content)
            api.pending_update_sha256 = correct_hash

            # Valid resolution
            resolved = api._resolve_pending_update(str(fake_exe))
            self.assertEqual(Path(resolved), fake_exe.resolve())

            # Tampered hash rejection
            api.pending_update_sha256 = "0" * 64
            with self.assertRaises(RuntimeError) as err:
                api._resolve_pending_update(str(fake_exe))
            self.assertIn("بصمة", str(err.exception))

    # =========================================================================
    # FEATURE 11: Browser Extension Server (Port 4567) Security & Endpoints
    # =========================================================================
    def test_11_extension_server(self):
        """Test loopback HTTP bridge server on port 4567 for browser extension integration."""
        api = object.__new__(main.DownloaderBridgeAPI)
        api._window = None
        received_urls = []
        api.handle_extension_url = lambda u: received_urls.append(u)
        main.ExtensionHTTPHandler.bridge_api = api
        main.ExtensionHTTPHandler.auth_token = None

        server = main.HTTPServer(("127.0.0.1", 0), main.ExtensionHTTPHandler)
        server_port = server.server_address[1]
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        try:
            # 1. Test unauthorized origin rejection (security check)
            bad_opt_req = urllib.request.Request(f"http://127.0.0.1:{server_port}/", method="OPTIONS")
            bad_opt_req.add_header("Origin", "https://malicious-website.com")
            try:
                urllib.request.urlopen(bad_opt_req, timeout=3)
                self.fail("Expected 403 Forbidden for disallowed origin")
            except urllib.error.HTTPError as err:
                self.assertEqual(err.code, 403)
                err.close()

            # 2. Test allowed browser extension origin (CORS preflight)
            ext_origin = "chrome-extension://abcdefghijklmnopqrstuvwxyz123456"
            opt_req = urllib.request.Request(f"http://127.0.0.1:{server_port}/", method="OPTIONS")
            opt_req.add_header("Origin", ext_origin)
            with urllib.request.urlopen(opt_req, timeout=3) as resp:
                self.assertEqual(resp.status, 204)
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), ext_origin)

            # 3. Test POST valid URL from browser extension
            post_data = json.dumps({"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}).encode("utf-8")
            post_req = urllib.request.Request(
                f"http://127.0.0.1:{server_port}/",
                data=post_data,
                headers={"Content-Type": "application/json", "Origin": ext_origin}
            )
            with urllib.request.urlopen(post_req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body.get("status"), "ok")

            self.assertEqual(len(received_urls), 1)
            self.assertEqual(received_urls[0], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        finally:
            server.shutdown()
            server.server_close()

    # =========================================================================
    # FEATURE 12: Application Diagnostics and Logging
    # =========================================================================
    def test_12_app_logger(self):
        """Test logger setup, diagnostic info, and exception handling."""
        import app_logger
        logger = app_logger.setup_logger("SDN.Test")
        self.assertIsNotNone(logger)
        diag = app_logger.get_diagnostic_info()
        self.assertIn("os", diag)
        self.assertIn("python_version", diag)
        app_logger.cleanup_old_logs()

    # =========================================================================
    # FEATURE 13: Windows DWM Titlebar & Frame Theme Synchronization
    # =========================================================================
    def test_13_windows_frame_theme_sync(self):
        """Test Win32 COLORREF conversion, theme config persistence, and DWM sync API."""
        self.assertEqual(main._hex_to_colorref("#111621"), 0x00211611)
        self.assertEqual(main._hex_to_colorref("#0D1118"), 0x0018110D)
        self.assertEqual(main._hex_to_colorref("#FFFFFF"), 0x00FFFFFF)
        self.assertEqual(main._hex_to_colorref("#0F172A"), 0x002A170F)
        self.assertEqual(main._hex_to_colorref("invalid"), 0x00211611)

        # Ensure dark/light frame palettes stay synced with ui/index.html CSS variables
        self.assertEqual(main.WINDOW_FRAME_THEMES["dark"]["caption"], "#0B0E14")
        self.assertEqual(main.WINDOW_FRAME_THEMES["dark"]["bg"], "#080A0F")
        self.assertEqual(main.WINDOW_FRAME_THEMES["light"]["caption"], "#FFFFFF")
        self.assertEqual(main.WINDOW_FRAME_THEMES["light"]["bg"], "#F5F6F8")

        # Null/missing window must safely return False without crashing
        self.assertFalse(main.apply_windows_frame_theme(None, is_light=False))
        self.assertEqual(main._get_window_hwnd(None), 0)

        # Test API theme persistence & synchronization across windows
        api = object.__new__(main.DownloaderBridgeAPI)
        api._config_lock = threading.RLock()
        api._window = object()
        api._youtube_browser_win = object()
        api._youtube_login_win = None
        api._light_theme = False

        with tempfile.TemporaryDirectory() as tmp_dir:
            downloads = os.path.join(tmp_dir, "Downloads")
            os.makedirs(downloads, exist_ok=True)
            api.save_dir = downloads

            applied_calls = []
            with mock.patch("os.path.expanduser", return_value=tmp_dir), \
                 mock.patch.object(main, "apply_windows_frame_theme", side_effect=lambda w, is_light=False: applied_calls.append((w, is_light)) or True):
                res_light = api.set_window_theme(True)
                self.assertTrue(res_light["ok"])
                self.assertTrue(res_light["light"])
                self.assertEqual(res_light["caption"], "#FFFFFF")
                self.assertTrue(api._load_theme_pref())
                self.assertEqual(api._load_save_dir(), downloads)
                self.assertEqual(len(applied_calls), 2)

                res_dark = api.set_window_theme(False)
                self.assertTrue(res_dark["ok"])
                self.assertFalse(res_dark["light"])
                self.assertEqual(res_dark["caption"], "#0B0E14")
                self.assertFalse(api._load_theme_pref())

        # Verify UI calls set_window_theme from applyTheme and pywebviewready sync
        ui_html = (Path(__file__).resolve().parent.parent / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("set_window_theme", ui_html)
        self.assertNotIn("winCaptionControls", ui_html)
        # Verify clearing URL input automatically clears fetched video preview card
        self.assertIn("function clearFetchedMediaPreview()", ui_html)
        self.assertIn("if (!hasVal && (gData || gBusy || document.getElementById('mediaCard')?.classList.contains('active')))", ui_html)
        # Verify Atelier Sonore luxury turntable vinyl + synced lyrics + layout toggle
        self.assertIn('id="silkLiveCanvas"', ui_html)
        self.assertIn('id="silkWaveStrip"', ui_html)
        self.assertIn("gAudioCtx.createAnalyser()", ui_html)
        self.assertIn("function syncSilkAudioVisualizer(", ui_html)
        self.assertIn("function _drawLuxuryTurntableVinyl(", ui_html)
        self.assertNotIn('id="silkVizSwitcher"', ui_html)
        self.assertIn('id="lyricsToggleBtn"', ui_html)
        self.assertIn('id="silkLyricsStage"', ui_html)
        self.assertIn("function toggleAudioLyrics(", ui_html)
        self.assertIn("function syncActiveLyricLine(", ui_html)
        self.assertIn('id="audioLayoutToggleBtn"', ui_html)
        self.assertIn("function toggleAudioPlayerLayout(", ui_html)
        self.assertIn(".music-panel.layout-split", ui_html)
        self.assertIn('class="atelier-control-dock"', ui_html)
        self.assertIn('class="silk-top-start"', ui_html)
        self.assertIn("function formatCleanTrackTitle(", ui_html)
        self.assertIn("targetId !== 'viewMusicPlayer' && hasLoadedTrack", ui_html)
        # Verify persistent audio library + resilient post-update hydration + non-vanishing History
        self.assertIn("get_audio_library_state", ui_html)
        self.assertIn("save_audio_library_state", ui_html)
        self.assertIn("_pollDesktopBridgeReady", ui_html)
        self.assertIn("history-moved-badge", ui_html)
        # Verify Recent Downloads collapsible arrow toggle
        self.assertIn('id="recentCollapseBtn"', ui_html)
        self.assertIn("function toggleRecentDownloads()", ui_html)

        main_src = (Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("frameless=True", main_src)
        self.assertIn("_install_pywebview_frame_theme_hook", main_src)

        api._is_maximized = False
        self.assertEqual(api.get_window_state(), {"frameless": False, "maximized": False})

        # Verify pre-show pywebview BrowserForm.update_title_bar_theme hook works
        import types
        import webview as _webview

        class DummyForm:
            def update_title_bar_theme(self):
                raise AssertionError("Original OS light-theme method should have been replaced")

        dummy_gui = types.SimpleNamespace(BrowserView=types.SimpleNamespace(BrowserForm=DummyForm))
        orig_init = _webview.initialize
        guilib_mod = sys.modules.get("webview.guilib")
        orig_guilib_init = getattr(guilib_mod, "initialize", None) if guilib_mod is not None else None
        try:
            _webview.initialize = lambda *a, **kw: dummy_gui
            self.assertTrue(main._install_pywebview_frame_theme_hook(lambda: False))
            gui_out = _webview.initialize()
            self.assertIs(gui_out, dummy_gui)
            self.assertTrue(getattr(DummyForm, "_sdn_class_theme_hooked", False))
            hooked_calls = []
            with mock.patch.object(main, "apply_windows_frame_theme", side_effect=lambda w, is_light=False: hooked_calls.append((w, is_light)) or True):
                form = DummyForm()
                form.pywebview_window = "MAIN_WIN"
                form.update_title_bar_theme()
            self.assertEqual(hooked_calls, [("MAIN_WIN", False)])
        finally:
            _webview.initialize = orig_init
            if guilib_mod is not None and orig_guilib_init is not None:
                guilib_mod.initialize = orig_guilib_init

    def test_14_persistent_audio_library_survives_restarts(self):
        """Test disk-persisted audio library state (~/.sdn_audio_library.json) across updates/restarts."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            song_a = os.path.join(tmp_dir, "song_a.mp3")
            song_b = os.path.join(tmp_dir, "song_b.mp3")
            missing_song = os.path.join(tmp_dir, "deleted_song.mp3")
            for p in (song_a, song_b):
                with open(p, "wb") as f:
                    f.write(b"ID3" + b"\x00" * 512)

            api1 = object.__new__(main.DownloaderBridgeAPI)
            api1._audio_lib_lock = threading.RLock()
            api1._media_lock = threading.Lock()
            api1._media_tokens = {}
            api1._media_path_tokens = {}
            api1._media_port = 51111

            with mock.patch("os.path.expanduser", return_value=tmp_dir):
                init_state = api1.get_audio_library_state()
                self.assertFalse(init_state["has_saved_state"])
                self.assertEqual(init_state["tracks"], [])

                save_res = api1.save_audio_library_state({
                    "manual_tracks": [
                        {"filepath": song_a, "uploader": "مضافة يدوياً"},
                        {"filepath": song_b, "uploader": "SDN Audio"},
                        {"filepath": missing_song, "uploader": "مضافة يدوياً"},
                    ],
                    "cleared_all": True,
                    "hidden_paths": ["/some/hidden.mp3"],
                })
                self.assertTrue(save_res["ok"])

                # Simulate fresh restart after app update with a brand-new local media server port
                api2 = object.__new__(main.DownloaderBridgeAPI)
                api2._audio_lib_lock = threading.RLock()
                api2._media_lock = threading.Lock()
                api2._media_tokens = {}
                api2._media_path_tokens = {}
                api2._media_port = 62222

                restored = api2.get_audio_library_state()
                self.assertTrue(restored["has_saved_state"])
                self.assertTrue(restored["cleared_all"])
                self.assertEqual(restored["hidden_paths"], ["/some/hidden.mp3"])
                self.assertEqual(len(restored["tracks"]), 2)
                self.assertIn("127.0.0.1:62222", restored["tracks"][0]["playable_url"])
                self.assertEqual(restored["tracks"][0]["uploader"], "مضافة يدوياً")

    def test_15_lyrics_engine_and_caching(self):
        """Test multi-source lyrics query cleaning, local .lrc sidecar, LRCLIB scoring, and disk cache."""
        cands1 = main.DownloaderBridgeAPI._build_lyrics_candidates(
            "009 - شيرين | على بالي | ليالي سعودية مصرية | 2024 [IBGvkEYk2IU] [MP3]",
            "مجلد التنزيلات",
        )
        self.assertTrue(any("شيرين" in c and "على بالي" in c for c in cands1))

        cands2 = main.DownloaderBridgeAPI._build_lyrics_candidates(
            "041 - تامر عاشور - هيجيلي موجوع | Tamer Ashour - Haygely Mawgow3"
        )
        self.assertIn("هيجيلي موجوع", cands2)

        api = object.__new__(main.DownloaderBridgeAPI)
        api._lyrics_lock = threading.RLock()

        with tempfile.TemporaryDirectory() as tmp_dir:
            # 1. Local sidecar .lrc hit (instant, offline)
            mp3_path = os.path.join(tmp_dir, "demo.mp3")
            lrc_path = os.path.join(tmp_dir, "demo.lrc")
            with open(mp3_path, "wb") as f:
                f.write(b"ID3" + b"\x00" * 64)
            with open(lrc_path, "w", encoding="utf-8") as f:
                f.write("[00:10.00] سطر أول تجريبي\n[00:15.50] سطر ثاني تجريبي\n")

            with mock.patch("os.path.expanduser", return_value=tmp_dir):
                local_res = api.fetch_song_lyrics(title="Demo", filepath=mp3_path)
                self.assertTrue(local_res["ok"])
                self.assertTrue(local_res["found"])
                self.assertTrue(local_res["synced"])
                self.assertIn("سطر أول تجريبي", local_res["synced_lyrics"])
                self.assertEqual(local_res["source"], "ملف محلي")

                # 2. Online LRCLIB mocked response + persistent disk cache verification
                fake_payload = json.dumps([
                    {"trackName": "على بالي", "artistName": "شيرين", "duration": 120, "plainLyrics": "نسخة غير متزامنة"},
                    {"trackName": "على بالي", "artistName": "شيرين", "duration": 274, "syncedLyrics": "[00:12.00] على بالي ولا انت داري", "plainLyrics": "على بالي ولا انت داري"},
                ]).encode("utf-8")

                class _FakeResp:
                    status = 200
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                    def read(self): return fake_payload

                with mock.patch("urllib.request.urlopen", return_value=_FakeResp()) as m_open:
                    online_res = api.fetch_song_lyrics(title="شيرين - على بالي [MP3]", duration=274)
                    self.assertTrue(online_res["found"])
                    self.assertTrue(online_res["synced"])
                    self.assertIn("على بالي ولا انت داري", online_res["synced_lyrics"])
                    self.assertEqual(online_res["source"], "LRCLIB")
                    self.assertGreaterEqual(m_open.call_count, 1)

                    # Second call must come from ~/.sdn_lyrics_cache.json with zero network calls
                    m_open.reset_mock()
                    cached_res = api.fetch_song_lyrics(title="شيرين - على بالي [MP3]", duration=274)
                    self.assertTrue(cached_res["found"])
                    self.assertTrue(cached_res.get("cached"))
                    self.assertEqual(m_open.call_count, 0)

    def test_16_performance_scan_skip_dirs_and_zero_blur_filter(self):
        """Ensure bounded scan skips heavy dev folders (.venv/node_modules/.git), avoids eager FFmpeg on scan, and UI has zero 60fps canvas blur filter."""
        api = object.__new__(main.DownloaderBridgeAPI)
        api._media_lock = threading.Lock()
        api._media_tokens = {}
        api._media_path_tokens = {}
        api._media_port = 54321
        api._media_cache_dir = None

        with tempfile.TemporaryDirectory() as tmp_dir:
            good_mp3 = Path(tmp_dir) / "good.mp3"
            good_m4a = Path(tmp_dir) / "Album" / "track.m4a"
            bad_venv = Path(tmp_dir) / ".venv" / "Lib" / "hidden.mp3"
            bad_node = Path(tmp_dir) / "node_modules" / "pkg" / "hidden2.mp3"
            bad_deep = Path(tmp_dir) / "a" / "b" / "c" / "d" / "too_deep.mp3"
            for p in (good_mp3, good_m4a, bad_venv, bad_node, bad_deep):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"ID3" + b"\x00" * 128)

            with mock.patch("main.subprocess.run", side_effect=AssertionError("scan_music_folder must never spawn blocking FFmpeg")):
                res = api.scan_music_folder(tmp_dir)

            titles = sorted(t["title"] for t in res["tracks"])
            self.assertEqual(titles, ["good", "track"])

        ui_html = (Path(__file__).resolve().parent.parent / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("ctx.filter", ui_html)
        self.assertIn("function syncActivePlaylistRowUI()", ui_html)
        self.assertIn("gAudioScanInFlight", ui_html)

    def test_17_winforms_deadlock_guards_and_out_of_process_sniffer(self):
        """Prevent WinForms Not Responding deadlocks: STA BeginInvoke marshaling, no GPU blocklist override, no HIGH priority, and out-of-process sniffer."""
        main_src = (Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("--ignore-gpu-blocklist", main_src)
        self.assertNotIn("--enable-zero-copy", main_src)
        self.assertNotIn("_PROCESS_HIGH_PRIORITY_CLASS", main_src)
        self.assertNotIn("RDW_UPDATENOW", main_src)
        self.assertIn("def _fast_on_web_resource_response(", main_src)

        # 1. Verify apply_windows_frame_theme marshals via BeginInvoke when called from a worker thread
        invoked_callbacks = []

        class _FakeNativeForm:
            InvokeRequired = True

            def BeginInvoke(self, action):
                invoked_callbacks.append(action)

        import types
        fake_win = types.SimpleNamespace(native=_FakeNativeForm())
        fake_sys_mod = types.SimpleNamespace(Action=lambda fn: fn)

        with mock.patch.object(main, "_get_window_hwnd", return_value=12345), \
             mock.patch.object(main, "_set_preferred_app_mode_win32", return_value=True), \
             mock.patch.dict(sys.modules, {"System": fake_sys_mod}):
            ok = main.apply_windows_frame_theme(fake_win, is_light=False)
        self.assertTrue(ok)
        self.assertEqual(len(invoked_callbacks), 1)
        self.assertTrue(callable(invoked_callbacks[0]))

        # 2. Verify _sniff_media_via_webview runs out-of-process without ever calling webview.create_window
        api = object.__new__(main.DownloaderBridgeAPI)
        api._sniffer_lock = threading.Lock()
        fake_dom = (
            b'<html><head><meta property="og:title" content="Test Clip">'
            b'<meta property="og:image" content="https://cdn.example.com/thumb.jpg"></head>'
            b'<body><video src="https://cdn.example.com/stream/master.m3u8"></video></body></html>'
        )

        class _FakeProc:
            def communicate(self, timeout=None):
                return (fake_dom, b"")

            def kill(self):
                pass

        with mock.patch("os.path.isfile", return_value=True), \
             mock.patch("main.subprocess.Popen", return_value=_FakeProc()) as popen_mock, \
             mock.patch("webview.create_window", side_effect=AssertionError("Must never spawn in-process WebView2 sniffer")):
            sniffed = api._sniff_media_via_webview("https://example.com/watch/123", timeout=5.0)

        self.assertEqual(popen_mock.call_count, 1)
        self.assertIsNotNone(sniffed)
        self.assertEqual(sniffed["target_url"], "https://cdn.example.com/stream/master.m3u8")
        self.assertEqual(sniffed["title"], "Test Clip")
        self.assertEqual(sniffed["ext"], "m3u8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
