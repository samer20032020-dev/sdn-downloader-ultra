# -*- coding: utf-8 -*-
"""Unit tests for v1.0.169 features: Smart Clipboard Popup, ID3 Tag Editor, LUFS Normalizer & Titanium Obsidian theme."""

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main


class TestV10169Features(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(main.DownloaderBridgeAPI)
        self.api._config_lock = threading.RLock()
        self.api._clipboard_stop = threading.Event()
        self.api._clipboard_watcher = True
        self.api.save_dir = tempfile.gettempdir()
        self.api._light_theme = False
        self.api._minimize_to_tray = True
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_detect_supported_media_url(self):
        url, plat = main.DownloaderBridgeAPI._detect_supported_media_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(plat, "YouTube")
        self.assertTrue(url.startswith("https://"))

        url2, plat2 = main.DownloaderBridgeAPI._detect_supported_media_url("https://www.tiktok.com/@user/video/7724072351737842983")
        self.assertEqual(plat2, "TikTok")
        self.assertIn("tiktok.com", url2)

        url3, plat3 = main.DownloaderBridgeAPI._detect_supported_media_url("https://cdn.example.com/song.mp3?token=1")
        self.assertEqual(plat3, "رابط مباشر")
        self.assertIn("song.mp3", url3)

        # Bare homepages, non-URLs, multi-line text, unsupported sites must be ignored
        for bad in (
            "",
            "hello world",
            "https://www.youtube.com/",
            "https://example.com/article",
            "https://youtu.be/abc\nhttps://youtu.be/def",
        ):
            u, p = main.DownloaderBridgeAPI._detect_supported_media_url(bad)
            self.assertIsNone(u, f"Should reject {bad!r}")
            self.assertEqual(p, "")

    def test_clipboard_quick_action_dispatch(self):
        with mock.patch.object(self.api, "handle_extension_url") as mock_ext, \
             mock.patch.object(self.api, "quick_download_from_browser") as mock_qdl, \
             mock.patch.object(self.api, "restore_from_tray") as mock_restore:
            self.api._trigger_clipboard_quick_action("https://youtu.be/dQw4w9WgXcQ", "video")
            mock_qdl.assert_called_with("https://youtu.be/dQw4w9WgXcQ", quality="best", mode="single")

            self.api._trigger_clipboard_quick_action("https://youtu.be/dQw4w9WgXcQ", "mp3")
            mock_qdl.assert_called_with("https://youtu.be/dQw4w9WgXcQ", quality="mp3", mode="single")

            self.api._trigger_clipboard_quick_action("https://youtu.be/dQw4w9WgXcQ", "open")
            mock_restore.assert_called_once()
            mock_ext.assert_called_with("https://youtu.be/dQw4w9WgXcQ")

    def test_js_runtime_discovery_includes_bundled_quickjs(self):
        import downloader
        opts = downloader._common_ydl_options()
        js_rt = opts.get("js_runtimes") or {}
        qjs_local = ROOT / "qjs.exe"
        if qjs_local.is_file():
            self.assertIn("quickjs", js_rt)
            self.assertEqual(Path(js_rt["quickjs"]["path"]).name.lower(), "qjs.exe")

    def test_mp3_tag_editor_save_and_read_roundtrip_with_cover(self):
        # Minimal valid MPEG1 Layer3 frame so mutagen recognizes the MP3 file
        mp3_path = self.dir / "sample_song.mp3"
        mp3_path.write_bytes(b"\xff\xfb\x90\x00" + (b"\x00" * 413))

        # Minimal 1x1 PNG cover image
        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        cov_path = self.dir / "cover.png"
        cov_path.write_bytes(png_bytes)

        saved = self.api.save_audio_tags(
            str(mp3_path),
            title="متحاسبنيش",
            artist="شيرين",
            album="ليلة الدموع",
            cover_path=str(cov_path),
        )
        self.assertTrue(saved["ok"], saved)
        self.assertTrue(saved["cover_data_url"].startswith("data:image/png;base64,"))

        read_back = self.api.get_audio_tags(str(mp3_path))
        self.assertTrue(read_back["ok"])
        self.assertEqual(read_back["title"], "متحاسبنيش")
        self.assertEqual(read_back["artist"], "شيرين")
        self.assertEqual(read_back["album"], "ليلة الدموع")
        self.assertTrue(read_back["cover_data_url"].startswith("data:image/png;base64,"))

    def test_normalize_music_tracks_invokes_ffmpeg_loudnorm_atomically(self):
        mp3_path = self.dir / "loud_test.mp3"
        mp3_path.write_bytes(b"ORIG_AUDIO" * 100)

        def fake_run(cmd, **kwargs):
            out_file = Path(cmd[-1])
            out_file.write_bytes(b"NORM_AUDIO" * 120)
            res = mock.MagicMock()
            res.returncode = 0
            res.stderr = ""
            return res

        with mock.patch("shutil.which", return_value="ffmpeg"), \
             mock.patch.object(self.api, "_ensure_downloader", side_effect=RuntimeError("mock")), \
             mock.patch("subprocess.run", side_effect=fake_run) as mock_run:
            res = self.api.normalize_music_tracks([str(mp3_path)], target_lufs=-14.0)
            self.assertTrue(res["ok"])
            self.assertEqual(res["normalized_count"], 1)
            self.assertEqual(res["target_lufs"], -14.0)
            cmd = mock_run.call_args[0][0]
            self.assertIn("loudnorm=I=-14.0:TP=-1.5:LRA=11", cmd)
            self.assertIn("-map_metadata", cmd)
            self.assertEqual(mp3_path.read_bytes(), b"NORM_AUDIO" * 120)

    def test_titanium_obsidian_theme_and_ui_hooks(self):
        self.assertEqual(main.WINDOW_FRAME_THEMES["dark"]["bg"], "#080A0F")
        self.assertEqual(main.WINDOW_FRAME_THEMES["dark"]["caption"], "#0B0E14")
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        for token in (
            "--bg: #080A0F;",
            'id="clipboardWatcherToggle"',
            'id="normalizeAudioBtn"',
            'id="tagEditorModal"',
            'id="normalizeModal"',
            "function openTagEditorModal",
            "function runSaveAudioTags",
            "function openNormalizeModal",
            "function runBatchNormalizeTracks",
            '<option value="auto" selected>',
            "}, 120000);",
        ):
            self.assertIn(token, html, f"ui/index.html missing {token}")

    def test_youtube_bot_check_retries_with_saved_session_even_on_default_no_cookies(self):
        import downloader

        self.assertFalse(downloader.ensure_fast_js_runtime_async())
        fake_cookie = Path(self.tmp.name) / "youtube_session_cookies.txt"
        fake_cookie.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t9999999999\tSID\tabc\n", encoding="utf-8")

        calls = []

        class _FakeYDL:
            def __init__(self, opts):
                self.opts = dict(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                calls.append(self.opts.get("cookiefile"))
                if not self.opts.get("cookiefile"):
                    raise RuntimeError("ERROR: [youtube] KJcMprzNIFM: Sign in to confirm you're not a bot.")
                return {
                    "id": "KJcMprzNIFM",
                    "title": "Test Video",
                    "uploader": "Channel",
                    "duration": 60,
                    "formats": [{"format_id": "18", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 360}],
                }

        dl = downloader.MediaDownloader()
        with mock.patch.object(downloader, "get_youtube_session_cookie_path", return_value=str(fake_cookie)), \
             mock.patch.object(downloader.yt_dlp, "YoutubeDL", _FakeYDL):
            info = dl.fetch_info("https://www.youtube.com/watch?v=KJcMprzNIFM", browser_cookies="no_cookies")
        self.assertEqual(calls, [None, str(fake_cookie)])
        self.assertEqual(info["title"], "Test Video")


if __name__ == "__main__":
    unittest.main()
