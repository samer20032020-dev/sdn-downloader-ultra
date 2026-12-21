import os
import re
import tempfile
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import downloader


class FakeYoutubeDL:
    instances = []
    info = {}

    def __init__(self, options):
        self.options = options
        self.__class__.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def extract_info(self, url, download=False):
        if not download:
            return self.__class__.info

        template = self.options["outtmpl"]
        title = "Sample"
        media_id = "abc123"
        extension = "mp4"
        postprocessors = self.options.get("postprocessors") or []
        if postprocessors and postprocessors[0].get("key") == "FFmpegExtractAudio":
            extension = postprocessors[0].get("preferredcodec", "mp3")
        output = (
            template
            .replace("%(title).180B", title)
            .replace("%(title).160B", title)
            .replace("%(playlist_title|Playlist).120B", "Playlist")
            .replace("%(playlist_index)03d", "001")
            .replace("%(id)s", media_id)
            .replace("%(ext)s", extension)
        )
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_bytes(b"media")

        info = {
            "id": media_id,
            "title": title,
            "filepath": output,
            "_filename": output,
            "playlist_index": 1,
            "n_entries": 1,
        }
        for hook in self.options.get("progress_hooks") or []:
            hook(
                {
                    "status": "downloading",
                    "downloaded_bytes": 50,
                    "total_bytes": 100,
                    "speed": 10,
                    "eta": 5,
                    "info_dict": info,
                }
            )
            hook({"status": "finished", "filename": output, "info_dict": info})
        for hook in self.options.get("postprocessor_hooks") or []:
            hook({"status": "finished", "info_dict": info})
        return info


class DownloaderTests(unittest.TestCase):
    def setUp(self):
        FakeYoutubeDL.instances = []

    def test_clean_url_promotes_playlist_links_to_the_complete_list(self):
        single = downloader.clean_url("https://youtu.be/abc123?list=PL42&t=5")
        self.assertEqual(single, "https://www.youtube.com/watch?v=abc123&t=5")
        cleaned = downloader.clean_url("https://youtu.be/abc123?list=PL42&t=5", keep_mix_playlist=True)
        parsed = downloader.urllib.parse.urlsplit(cleaned)
        self.assertEqual(parsed.path, "/playlist")
        self.assertEqual(downloader.urllib.parse.parse_qs(parsed.query), {"list": ["PL42"]})

    def test_clean_url_extracts_video_from_mix_playlist(self):
        cleaned = downloader.clean_url("https://www.youtube.com/watch?v=97AHPDXsSEY&list=RD97AHPDXsSEY&start_radio=1")
        self.assertEqual(cleaned, "https://www.youtube.com/watch?v=97AHPDXsSEY")
        # When explicitly requesting full playlist mode:
        cleaned_pl = downloader.clean_url("https://www.youtube.com/watch?v=97AHPDXsSEY&list=RD97AHPDXsSEY&start_radio=1", keep_mix_playlist=True)
        self.assertEqual(cleaned_pl, "https://www.youtube.com/watch?v=97AHPDXsSEY&list=RD97AHPDXsSEY")

    def test_clean_url_extracts_video_from_direct_mix_playlist_url(self):
        cleaned = downloader.clean_url("https://www.youtube.com/playlist?list=RD97AHPDXsSEY")
        self.assertEqual(cleaned, "https://www.youtube.com/watch?v=97AHPDXsSEY")
        cleaned_pl = downloader.clean_url("https://www.youtube.com/playlist?list=RD97AHPDXsSEY", keep_mix_playlist=True)
        self.assertEqual(cleaned_pl, "https://www.youtube.com/watch?v=97AHPDXsSEY&list=RD97AHPDXsSEY")

    def test_clean_url_extracts_video_from_watch_later_or_liked(self):
        cleaned = downloader.clean_url("https://www.youtube.com/watch?v=97AHPDXsSEY&list=WL")
        self.assertEqual(cleaned, "https://www.youtube.com/watch?v=97AHPDXsSEY")
        cleaned_pl = downloader.clean_url("https://www.youtube.com/watch?v=97AHPDXsSEY&list=WL", keep_mix_playlist=True)
        self.assertEqual(cleaned_pl, "https://www.youtube.com/watch?v=97AHPDXsSEY&list=WL")

    def test_clean_error_message_translates_unviewable_playlist(self):
        msg = downloader.clean_error_message("ERROR: [youtube:tab] RD97AHPDXsSEY: YouTube said: This playlist type is unviewable.")
        self.assertIn("ميكس", msg)

    def test_clean_error_message_translates_watch_later_playlist(self):
        msg = downloader.clean_error_message("ERROR: [youtube:tab] WL: YouTube said: The playlist does not exist.")
        self.assertIn("المشاهدة لاحقاً", msg)
        self.assertIn("Watch Later", msg)
        self.assertIn("cookies", msg.lower())

    def test_clean_error_message_translates_liked_videos_playlist(self):
        msg = downloader.clean_error_message("ERROR: [youtube:tab] LL: YouTube said: The playlist does not exist.")
        self.assertIn("الفيديوهات التي أعجبتني", msg)

    def test_clean_error_message_translates_dpapi_cookie_lock(self):
        msg = downloader.clean_error_message("ERROR: Failed to decrypt with DPAPI. See https://github.com/yt-dlp/yt-dlp/issues/10927")
        self.assertIn("تشفير", msg)
        self.assertIn("cookies.txt", msg)

    def test_clean_error_message_translates_page_needs_to_be_reloaded(self):
        msg = downloader.clean_error_message("ERROR: [youtube] Wpv-yx3Zbvk: The page needs to be reloaded.")
        self.assertIn("تحديث الجلسة", msg)
        self.assertNotIn("Wpv-yx3Zbvk", msg)

    def test_apply_cookies_respects_no_cookies(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", delete=False) as tf:
            tf.write("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tLOGIN_INFO\tval123\n")
            path = tf.name

        try:
            with patch("downloader.get_youtube_session_cookie_path", return_value=path):
                opts = {}
                downloader._apply_cookies(opts, "no_cookies")
                self.assertNotIn("cookiefile", opts)
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_save_cookies_to_netscape_file_creates_valid_file(self):
        import tempfile, http.cookiejar
        from http.cookies import SimpleCookie
        c = SimpleCookie()
        c["LOGIN_INFO"] = "sample_login_token"
        c["LOGIN_INFO"]["domain"] = ".youtube.com"
        c["LOGIN_INFO"]["path"] = "/"
        c["LOGIN_INFO"]["secure"] = True

        with tempfile.NamedTemporaryFile("w", delete=False) as tf:
            path = tf.name

        try:
            ok = downloader.save_cookies_to_netscape_file([c], path)
            self.assertTrue(ok)
            jar = http.cookiejar.MozillaCookieJar(path)
            jar.load()
            self.assertIn(".youtube.com", jar._cookies)
            self.assertIn("LOGIN_INFO", jar._cookies[".youtube.com"]["/"])
            self.assertEqual(jar._cookies[".youtube.com"]["/"]["LOGIN_INFO"].value, "sample_login_token")
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_is_youtube_logged_in_and_logout(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", delete=False) as tf:
            path = tf.name

        try:
            with patch("downloader.get_youtube_session_cookie_path", return_value=path):
                self.assertFalse(downloader.is_youtube_logged_in())
                with open(path, "w", encoding="utf-8") as f:
                    f.write("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tLOGIN_INFO\tval123\n")
                self.assertTrue(downloader.is_youtube_logged_in())
                self.assertTrue(downloader.logout_youtube())
                self.assertFalse(downloader.is_youtube_logged_in())
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_apply_cookies_uses_youtube_session(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", delete=False) as tf:
            tf.write("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tLOGIN_INFO\tval123\n")
            path = tf.name

        try:
            with patch("downloader.get_youtube_session_cookie_path", return_value=path):
                opts = {}
                downloader._apply_cookies(opts, "none")
                self.assertNotIn("cookiefile", opts)

                opts_auto = {}
                downloader._apply_cookies(opts_auto, "auto")
                self.assertEqual(opts_auto.get("cookiefile"), path)

                opts2 = {}
                downloader._apply_cookies(opts2, "youtube_login")
                self.assertEqual(opts2.get("cookiefile"), path)
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_clean_url_keeps_a_single_shared_video(self):
        cleaned = downloader.clean_url("https://youtu.be/abc123?t=5")
        self.assertIn("v=abc123", cleaned)
        self.assertIn("t=5", cleaned)

    def test_options_have_distinct_quality_tags(self):
        video, audio = downloader.build_download_options()
        tags = [item["quality_tag"] for item in video + audio]
        self.assertEqual(len(tags), len(set(tags)))
        self.assertTrue(any(item["ext"] == "m4a" for item in audio))
        self.assertTrue(any(item["ext"] == "flac" for item in audio))

    @patch("downloader.yt_dlp.YoutubeDL", FakeYoutubeDL)
    def test_fetch_playlist_exposes_selectable_entries(self):
        FakeYoutubeDL.info = {
            "_type": "playlist",
            "title": "My list",
            "entries": [
                {"id": "one", "title": "First", "playlist_index": 1},
                {"id": "two", "title": "Second", "playlist_index": 2},
            ],
        }
        result = downloader.MediaDownloader().fetch_info("https://example.com/list")
        self.assertTrue(result["is_playlist"])
        self.assertEqual(result["entry_count"], 2)
        self.assertEqual([item["index"] for item in result["items"]], [1, 2])

    @patch("downloader.yt_dlp.YoutubeDL", FakeYoutubeDL)
    def test_repeated_downloads_get_unique_paths(self):
        FakeYoutubeDL.info = {"id": "abc123", "title": "Sample"}
        engine = downloader.MediaDownloader()
        option = {
            "type": "video",
            "ext": "mp4",
            "quality_tag": "720p",
            "format_id": "best",
        }
        with tempfile.TemporaryDirectory() as directory:
            first = engine.download("https://example.com/video", option, directory)
            second = engine.download("https://example.com/video", option, directory)
            self.assertNotEqual(first["filepath"], second["filepath"])
            self.assertTrue(os.path.isfile(first["filepath"]))
            self.assertTrue(os.path.isfile(second["filepath"]))

    @patch("downloader.yt_dlp.YoutubeDL", FakeYoutubeDL)
    def test_playlist_selection_and_audio_codec_reach_ytdlp(self):
        engine = downloader.MediaDownloader()
        option = {
            "type": "audio",
            "ext": "m4a",
            "quality_tag": "M4A",
            "format_id": "bestaudio",
            "is_playlist": True,
            "playlist_items": [3, 1, 3, "bad"],
            "playlist_count": 2,
        }
        with tempfile.TemporaryDirectory() as directory:
            result = engine.download("https://example.com/list", option, directory)
        settings = FakeYoutubeDL.instances[-1].options
        self.assertEqual(settings["playlist_items"], "1,3")
        self.assertFalse(settings["noplaylist"])
        self.assertEqual(settings["postprocessors"][0]["preferredcodec"], "m4a")
        self.assertEqual(result["media_type"], "audio")
        self.assertTrue(result["files"][0]["playable_url"].startswith("file:"))

    @patch("downloader.yt_dlp.YoutubeDL", FakeYoutubeDL)
    def test_full_playlist_download_does_not_limit_playlist_items(self):
        option = {
            "type": "video",
            "ext": "mp4",
            "quality_tag": "720p",
            "format_id": "best",
            "is_playlist": True,
            "playlist_items": [],
            "playlist_count": 25,
        }
        with tempfile.TemporaryDirectory() as directory:
            downloader.MediaDownloader().download("https://example.com/list", option, directory)
        settings = FakeYoutubeDL.instances[-1].options
        self.assertFalse(settings["noplaylist"])
        self.assertNotIn("playlist_items", settings)

    def test_error_messages_are_user_friendly(self):
        self.assertIn("خاص", downloader.clean_error_message("ERROR: Private video"))
        self.assertIn("الشبكة", downloader.clean_error_message("connection timed out"))
        self.assertIn("403", downloader.clean_error_message("unable to download video data: HTTP Error 403: Forbidden"))

    def test_parse_time_to_seconds(self):
        self.assertEqual(downloader.parse_time_to_seconds("01:30"), 90.0)
        self.assertEqual(downloader.parse_time_to_seconds("03:15"), 195.0)
        self.assertEqual(downloader.parse_time_to_seconds("01:02:03"), 3723.0)
        self.assertEqual(downloader.parse_time_to_seconds("90"), 90.0)
        self.assertEqual(downloader.parse_time_to_seconds(120), 120.0)
        self.assertIsNone(downloader.parse_time_to_seconds(""))
        self.assertIsNone(downloader.parse_time_to_seconds(None))

    @patch("downloader.yt_dlp.YoutubeDL", FakeYoutubeDL)
    def test_trim_option_calls_trim_file(self):
        option = {
            "type": "video",
            "ext": "mp4",
            "quality_tag": "720p",
            "format_id": "best",
            "trim_start": "01:30",
            "trim_end": "03:15",
        }
        with tempfile.TemporaryDirectory() as directory:
            dl = downloader.MediaDownloader()
            with patch.object(dl, "_trim_file") as mock_trim:
                dl.download("https://example.com/video", option, directory)
                mock_trim.assert_called_once()


if __name__ == "__main__":
    unittest.main()

