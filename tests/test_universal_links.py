import http.server
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import downloader


class _UniversalHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        if self.path == "/loop":
            self.send_response(301)
            self.send_header("Location", "/loop")
            self.end_headers()
        elif self.path == "/loop/":
            html = (
                "<html><head>"
                "<title>Loop Broken Video</title>"
                '<meta property="og:image" content="/thumb.jpg">'
                "</head><body>"
                '<video><source src="/media/clip.mp4" type="video/mp4"></video>'
                "</body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        elif self.path == "/media/clip.mp4":
            payload = b"FAKE_MP4_DATA_1234567890"
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        elif self.path == "/files/sample.pdf":
            payload = b"%PDF-1.4\n%test\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self.send_response(404)
            self.end_headers()


class UniversalLinksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _UniversalHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_clean_url_normalizes_bare_domains_and_embedded_text(self):
        self.assertEqual(downloader.clean_url("example.com/watch/123"), "https://example.com/watch/123")
        self.assertEqual(downloader.clean_url("//cdn.example.com/video.mp4"), "https://cdn.example.com/video.mp4")
        self.assertEqual(
            downloader.clean_url("شاهد المقطع \u200fhttps://site.org/v/99! رائع"),
            "https://site.org/v/99",
        )

    def test_extract_media_from_html_parses_streams_videos_and_iframes(self):
        html = r'''
        <html>
          <head>
            <meta property="og:title" content="Test &amp; Video">
            <meta property="og:video" content="https:\/\/cdn.example.com\/v1.mp4">
          </head>
          <body>
            <script>var hls = "https:\/\/stream.example.com\/live\/master.m3u8?token=abc";</script>
            <iframe src="/embed/player1"></iframe>
          </body>
        </html>
        '''
        res = downloader._extract_media_from_html(html, "https://example.com/page")
        self.assertEqual(res["title"], "Test & Video")
        urls = [c["url"] for c in res["candidates"]]
        self.assertIn("https://cdn.example.com/v1.mp4", urls)
        self.assertIn("https://stream.example.com/live/master.m3u8?token=abc", urls)
        self.assertIn("https://example.com/embed/player1", urls)

    def test_fetch_info_and_download_recover_from_301_redirect_loop(self):
        import time
        loop_url = f"http://127.0.0.1:{self.port}/loop"
        dl = downloader.MediaDownloader()

        class FailingLoopYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                raise RuntimeError(
                    "Unable to download webpage: HTTP Error 301: Moved Permanently (redirect loop detected)"
                )

        with patch.object(downloader.yt_dlp, "YoutubeDL", FailingLoopYDL):
            t0 = time.monotonic()
            info = dl.fetch_info(loop_url)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 3.0)
            self.assertEqual(info["title"], "Loop Broken Video")
            self.assertEqual(info["cleaned_url"], loop_url)
            self.assertTrue(len(info["video_options"]) > 0)

            with tempfile.TemporaryDirectory() as tmp_dir:
                result = dl.download(loop_url, info["video_options"][0], tmp_dir)
                self.assertEqual(result["count"], 1)
                self.assertTrue(os.path.isfile(result["filepath"]))
                self.assertEqual(Path(result["filepath"]).read_bytes(), b"FAKE_MP4_DATA_1234567890")

    def test_fetch_info_prefers_full_stream_over_preview_and_skips_extra_ytdlp(self):
        html = (
            "<html><head><title>Fast Video</title></head><body>"
            '<video><source src="https://cdn.example.com/preview_clip.mp4"></video>'
            '<script>var src="https://cdn.example.com/full_hd.m3u8";</script>'
            "</body></html>"
        )
        res = downloader._extract_media_from_html(html, "https://example.com/watch/1")
        with patch.object(
            downloader,
            "_fetch_url_resilient",
            return_value={
                "final_url": "https://example.com/watch/1",
                "status": 200,
                "content_type": "text/html",
                "content_disposition": "",
                "content_length": None,
                "html": html,
                "cookies": "",
                "is_html": True,
            },
        ), patch.object(downloader.yt_dlp, "YoutubeDL") as mock_ydl:
            ydl_info, card = downloader._probe_universal_source("https://example.com/watch/1")
            self.assertIsNone(ydl_info)
            self.assertIsNotNone(card)
            self.assertEqual(card["title"], "Fast Video")
            mock_ydl.assert_not_called()
            cached = downloader._get_cached_source("https://example.com/watch/1")
            self.assertEqual(cached["target_url"], "https://cdn.example.com/full_hd.m3u8")
            self.assertIn("https://cdn.example.com/preview_clip.mp4", cached.get("backup_urls", []))

    def test_extract_media_from_html_decodes_kvs_trailing_slash_and_atob(self):
        import base64
        encoded = base64.b64encode(b"https://cdn.example.com/secret/hd_video.m3u8?k=1").decode()
        html = (
            "<html><head><title>Tube Video</title></head><body><script>"
            "var flashvars = {video_url: 'function/0/https:\\/\\/cdn.example.com\\/get_file\\/1\\/999.mp4\\/?br=1500\\u0026rnd=12'};"
            f"var u = atob('{encoded}');"
            "</script></body></html>"
        )
        res = downloader._extract_media_from_html(html, "https://tube.example.com/videos/1/slug")
        urls = [c["url"] for c in res["candidates"]]
        self.assertIn("https://cdn.example.com/get_file/1/999.mp4/?br=1500&rnd=12", urls)
        self.assertIn("https://cdn.example.com/secret/hd_video.m3u8?k=1", urls)

    def test_fetch_info_falls_back_to_browser_sniffer_on_cloudflare_page(self):
        called = []

        def fake_sniffer(target_url):
            called.append(target_url)
            return {
                "target_url": "https://cdn.example.com/live/stream.m3u8",
                "title": "Sniffed Stream",
                "thumbnail": "https://cdn.example.com/poster.jpg",
                "referer": target_url,
                "cookie_header": "cf_clearance=abc123",
                "user_agent": "Mozilla/5.0 Edge",
                "ext": "m3u8",
            }

        dl = downloader.MediaDownloader(browser_sniffer=fake_sniffer)

        class BlockedYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                raise RuntimeError("HTTP Error 403: Forbidden")

        with patch.object(downloader.yt_dlp, "YoutubeDL", BlockedYDL), patch.object(
            downloader, "_fetch_url_resilient", return_value=None
        ):
            info = dl.fetch_info("https://protected.example.com/video/123")
            self.assertEqual(called, ["https://protected.example.com/video/123"])
            self.assertEqual(info["title"], "Sniffed Stream")
            cached = downloader._get_cached_source("https://protected.example.com/video/123")
            self.assertEqual(cached["target_url"], "https://cdn.example.com/live/stream.m3u8")
            self.assertEqual(cached["cookie_header"], "cf_clearance=abc123")

    def test_isp_block_fails_fast_with_clear_vpn_proxy_message(self):
        dl = downloader.MediaDownloader(browser_sniffer=lambda u: (_ for _ in ()).throw(AssertionError("sniffer should be skipped")))

        class ResetYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                raise RuntimeError("Connection aborted: ConnectionResetError(10054, 'forcibly closed')")

        with patch.object(downloader.yt_dlp, "YoutubeDL", ResetYDL), patch.object(
            downloader,
            "_fetch_url_resilient",
            return_value={"final_url": "https://blocked.example.com/", "status": 0, "blocked": True, "error": "WinError 10054"},
        ):
            with self.assertRaises(RuntimeError) as ctx:
                dl.fetch_info("https://blocked.example.com/v/1")
            self.assertIn("VPN", str(ctx.exception))
            self.assertIn("Proxy", str(ctx.exception))

    def test_doh_getaddrinfo_falls_back_when_system_dns_fails(self):
        with patch.object(downloader, "_ORIG_GETADDRINFO", side_effect=OSError(11001, "getaddrinfo failed")), patch.object(
            downloader, "_resolve_via_doh", return_value=["172.66.167.9"]
        ):
            downloader._DOH_CACHE.pop("blocked-dns.example", None)
            res = downloader._doh_getaddrinfo("blocked-dns.example", 443)
            self.assertEqual(res[0][4], ("172.66.167.9", 443))

    def test_fetch_info_and_download_handle_direct_non_media_file(self):
        pdf_url = f"http://127.0.0.1:{self.port}/files/sample.pdf"
        dl = downloader.MediaDownloader()

        class UnsupportedYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                raise RuntimeError("ERROR: Unsupported URL")

        with patch.object(downloader.yt_dlp, "YoutubeDL", UnsupportedYDL):
            info = dl.fetch_info(pdf_url)
            self.assertEqual(info["extractor"], "DirectFile")
            self.assertEqual(info["video_options"][0]["type"], "file")
            self.assertEqual(info["video_options"][0]["ext"], "pdf")

            with tempfile.TemporaryDirectory() as tmp_dir:
                result = dl.download(pdf_url, info["video_options"][0], tmp_dir)
                self.assertTrue(os.path.isfile(result["filepath"]))
                self.assertTrue(result["filepath"].endswith(".pdf"))
                self.assertEqual(Path(result["filepath"]).read_bytes(), b"%PDF-1.4\n%test\n")

    def test_kvs_url_decoding_and_hd_ranking(self):
        html = """
        <html><head><title>KVS Clip</title></head><body><script>
        var flashvars = {
            license_code: '$556333218354406',
            video_url: 'function/0/https://sexalarab.com/get_file/1/a8949189a569d3826b9012da31d9ec5c743f6b3e98/2000/2618/2618_360p.mp4/',
            video_alt_url2: 'function/0/https://sexalarab.com/get_file/1/aae8915e59657d7897353674d122485409bfe273fa/2000/2618/2618_720p.mp4/?br=1487'
        };
        </script>
        <video poster="https://sexalarab.com/contents/videos_screenshots/2000/2618/preview.jpg" src="https://sexalarab.com/contents/videos_screenshots/2000/2618/preview_360p.mp4"></video>
        </body></html>
        """
        res = downloader._extract_media_from_html(html, "https://sexalarab.com/video/2618/")
        urls = [c["url"] for c in res["candidates"]]
        self.assertEqual(
            urls[0],
            "https://sexalarab.com/get_file/1/e8877962d454728ea9da19536535174509bfe273fa/2000/2618/2618_720p.mp4/?br=1487",
        )
        self.assertIn(
            "https://sexalarab.com/get_file/1/94cdb9693aaedd29a5381651299018c8743f6b3e98/2000/2618/2618_360p.mp4/",
            urls,
        )
        self.assertEqual(urls[-1], "https://sexalarab.com/contents/videos_screenshots/2000/2618/preview_360p.mp4")

    def test_download_direct_http_rejects_html_payload_and_creates_no_fake_mp4(self):
        dl = downloader.MediaDownloader()

        class FakeHtmlResp:
            status_code = 200
            url = "https://cdn.example.com/404.mp4"
            headers = {"Content-Type": "text/html; charset=utf-8"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                pass

            def iter_content(self, chunk_size=131072):
                yield b"<!DOCTYPE html><html><body>Not Found</body></html>" * 30

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch("requests.get", return_value=FakeHtmlResp()), patch.object(
                downloader.shutil, "which", return_value=None
            ):
                with self.assertRaises(RuntimeError):
                    dl._download_direct_http(
                        "https://cdn.example.com/video.mp4",
                        save_dir=tmp_dir,
                        title="Broken Clip",
                        ext="mp4",
                        headers={},
                        is_direct_file=False,
                    )
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_direct_http_routes_extm3u_body_through_ffmpeg(self):
        dl = downloader.MediaDownloader()

        class FakeM3U8Resp:
            status_code = 200
            url = "https://cdn.example.com/stream/video.mp4/"
            headers = {"Content-Type": "application/octet-stream"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                pass

            def iter_content(self, chunk_size=131072):
                yield b"#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:10.0,\nseg0.ts\n"

        def fake_run(cmd, **kwargs):
            out_path = cmd[-1]
            with open(out_path, "wb") as f:
                f.write(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 1024)
            return MagicMock(returncode=0)

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch("requests.get", return_value=FakeM3U8Resp()), patch.object(
                downloader.subprocess, "run", side_effect=fake_run
            ) as mock_run:
                res = dl._download_direct_http(
                    "https://cdn.example.com/stream/video.mp4/",
                    save_dir=tmp_dir,
                    title="Stream Clip",
                    ext="mp4",
                    headers={},
                    is_direct_file=False,
                )
            mock_run.assert_called_once()
            self.assertTrue(res["filepath"].endswith(".mp4"))
            self.assertTrue(Path(res["filepath"]).read_bytes().startswith(b"\x00\x00\x00\x18ftypisom"))

    def test_download_locked_fallback_scan_ignores_preexisting_files(self):
        dl = downloader.MediaDownloader()

        class EmptyYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                return {}

        with tempfile.TemporaryDirectory() as tmp_dir:
            old_file = os.path.join(tmp_dir, "old_unrelated.mp4")
            with open(old_file, "wb") as f:
                f.write(b"old-bytes")
            stale_ts = time.time() - 3600
            os.utime(old_file, (stale_ts, stale_ts))
            with patch.object(downloader.yt_dlp, "YoutubeDL", EmptyYDL):
                with self.assertRaises(RuntimeError):
                    dl.download(
                        "https://example.com/empty_video",
                        {"format_id": "best", "ext": "mp4", "type": "video"},
                        tmp_dir,
                    )

    def test_ytdlnis_sponsorblock_chapters_thumbnail_and_custom_args(self):
        tmpl = downloader._sanitize_filename_template(
            "../../%(uploader)s - %(title)s",
            is_playlist=False,
            quality_tag="1080p",
            run_token="tok",
        )
        self.assertNotIn("..", tmpl)
        self.assertTrue(tmpl.endswith(".%(ext)s"))

        dl = downloader.MediaDownloader()
        captured_opts = {}

        class CaptureYDL:
            def __init__(self, opts):
                captured_opts.update(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                out_p = captured_opts["outtmpl"]["default"] if isinstance(captured_opts["outtmpl"], dict) else captured_opts["outtmpl"]
                fake_file = out_p.replace("%(uploader)s", "Chan").replace("%(title)s", "Vid").replace("%(ext)s", "mp4")
                os.makedirs(os.path.dirname(fake_file), exist_ok=True)
                with open(fake_file, "wb") as f:
                    f.write(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 1024)
                return {"id": "abc", "title": "Vid", "filepath": fake_file}

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(downloader.yt_dlp, "YoutubeDL", CaptureYDL):
                res = dl.download(
                    "https://youtube.com/watch?v=dQw4w9WgXcQ",
                    {
                        "format_id": "best",
                        "ext": "mp4",
                        "type": "video",
                        "sponsorblock": True,
                        "sponsorblock_categories": "sponsor,intro",
                        "split_chapters": True,
                        "embed_thumbnail": True,
                        "download_subtitles": True,
                        "embed_subtitles": True,
                        "filename_template": "%(uploader)s - %(title)s",
                        "po_token": "web+TESTTOKEN",
                        "custom_args": '--force-keyframes-at-cuts --exec "calc.exe"',
                    },
                    tmp_dir,
                )
            self.assertTrue(os.path.isfile(res["filepath"]))
            pp_keys = [p["key"] for p in captured_opts.get("postprocessors", [])]
            self.assertIn("SponsorBlock", pp_keys)
            self.assertIn("ModifyChapters", pp_keys)
            self.assertIn("FFmpegSplitChapters", pp_keys)
            self.assertIn("EmbedThumbnail", pp_keys)
            self.assertIn("FFmpegEmbedSubtitle", pp_keys)
            # Validate every postprocessor key & kwarg against real yt_dlp.YoutubeDL
            real_opts = dict(captured_opts)
            real_opts["quiet"] = True
            with downloader.yt_dlp.YoutubeDL(real_opts) as real_ydl:
                self.assertIsNotNone(real_ydl)
            self.assertTrue(captured_opts.get("force_keyframes_at_cuts"))
            self.assertNotIn("exec", captured_opts)
            self.assertEqual(captured_opts.get("extractor_args", {}).get("youtube", {}).get("po_token"), ["web+TESTTOKEN"])

    def test_sanitize_custom_args_blocks_dangerous_flags(self):
        opts = {}
        downloader._apply_safe_custom_ytdlp_args(opts, '--exec "rm -rf /" -o /tmp/evil --force-keyframes-at-cuts --no-check-certificates')
        self.assertTrue(opts.get("force_keyframes_at_cuts"))
        self.assertNotIn("nocheckcertificate", opts)
        self.assertNotIn("exec", opts)
        self.assertNotIn("outtmpl", opts)


if __name__ == "__main__":
    unittest.main()
