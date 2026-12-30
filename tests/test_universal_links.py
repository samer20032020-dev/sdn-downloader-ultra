import http.server
import os
import re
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
        elif self.path.startswith("/img/avatar"):
            payload = b"RIFF\x1a\x00\x00\x00WEBPVP8 FAKE_WEBP_BYTES"
            self.send_response(200)
            self.send_header("Content-Type", "image/webp")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        elif self.path == "/photos/hero.jpg":
            payload = b"\xff\xd8\xff\xe0FAKE_HERO_JPEG_BYTES"
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        elif self.path == "/photos/second.png":
            payload = b"\x89PNG\r\n\x1a\nFAKE_SECOND_PNG_BYTES"
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        elif self.path == "/gallery":
            html = (
                "<html><head>"
                "<title>Photo Showcase</title>"
                '<meta property="og:image" content="/photos/hero.jpg">'
                "</head><body>"
                '<img src="/favicon.ico" width="16" height="16">'
                '<img src="/pixel.gif" width="1" height="1">'
                '<img src="/photos/second.png" width="1200" height="800">'
                "</body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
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

    def test_ffmpeg_probe_fallback_and_mutagen_thumbnail_embedding(self):
        # 1. Verify _parse_ffmpeg_probe_output handles duration, streams, attached_pic & metadata
        sample_stderr = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'sample.mp4':\n"
            "  Duration: 00:10:35.30, start: 0.000000, bitrate: 994 kb/s\n"
            "  Stream #0:0[0x1](und): Video: h264 (High), yuv420p, 1920x1080, 30 fps\n"
            "  Stream #0:1[0x2](ara): Audio: aac (LC), 44100 Hz, stereo\n"
            "  Stream #0:2: Video: png, rgba, 320x180 (attached pic)\n"
            "      Metadata:\n"
            "        mimetype        : image/png\n"
        )
        parsed = downloader._parse_ffmpeg_probe_output(sample_stderr)
        self.assertAlmostEqual(float(parsed["format"]["duration"]), 635.30, places=2)
        self.assertEqual(len(parsed["streams"]), 3)
        self.assertEqual(parsed["streams"][0]["codec_name"], "h264")
        self.assertEqual(parsed["streams"][1]["codec_name"], "aac")
        self.assertEqual(parsed["streams"][2]["disposition"]["attached_pic"], 1)
        self.assertEqual(parsed["streams"][2]["tags"].get("mimetype"), "image/png")

        # 2. Verify mutagen is installed and available for yt-dlp EmbedThumbnailPP
        import mutagen
        from mutagen.mp4 import MP4
        self.assertTrue(bool(mutagen))

        # 3. Verify clean_error_message distinguishes ffprobe/mutagen from missing ffmpeg
        self.assertIn("ffprobe", downloader.clean_error_message("Unable to embed using ffprobe & ffmpeg; ffprobe not found"))
        self.assertNotIn("FFmpeg", downloader.clean_error_message("Unable to embed using ffprobe & ffmpeg; ffprobe not found"))
        self.assertIn("mutagen", downloader.clean_error_message("module mutagen was not found"))
        self.assertIn("FFmpeg", downloader.clean_error_message("ffmpeg not found"))

        # 4. End-to-end real ffmpeg probe fallback + real MP4 thumbnail embedding (without ffprobe!)
        ffmpeg_exe = downloader.get_ffmpeg_path()
        if not (ffmpeg_exe and os.path.isfile(ffmpeg_exe)):
            return

        import subprocess
        from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
        from yt_dlp.postprocessor.embedthumbnail import EmbedThumbnailPP

        with tempfile.TemporaryDirectory() as tmp_dir:
            mp4_path = os.path.join(tmp_dir, "clip.mp4")
            png_path = os.path.join(tmp_dir, "clip.png")
            # Generate 1s valid MP4 + 1-frame PNG using bundled ffmpeg.exe
            subprocess.run(
                [ffmpeg_exe, "-y", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1",
                 "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "1",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", mp4_path],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            subprocess.run(
                [ffmpeg_exe, "-y", "-f", "lavfi", "-i", "color=c=red:s=32x32:d=1",
                 "-frames:v", "1", png_path],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            with downloader.yt_dlp.YoutubeDL({"quiet": True, "ffmpeg_location": ffmpeg_exe}) as ydl:
                ff_pp = FFmpegPostProcessor(ydl)
                # Force probe_basename=None to simulate standalone EXE without ffprobe.exe
                with patch.object(type(ff_pp), "probe_basename", new_callable=lambda: property(lambda self: None)):
                    meta = ff_pp.get_metadata_object(mp4_path)
                    self.assertGreater(float(meta["format"]["duration"]), 0.5)
                    self.assertGreaterEqual(len(meta["streams"]), 2)
                    dur = ff_pp._get_real_video_duration(mp4_path)
                    self.assertGreater(dur, 0.5)

                # Real EmbedThumbnailPP on MP4 via mutagen
                emb_pp = EmbedThumbnailPP(ydl)
                info = {
                    "filepath": mp4_path,
                    "ext": "mp4",
                    "thumbnails": [{"filepath": png_path}],
                }
                emb_pp.run(info)
                mp4_tags = MP4(mp4_path).tags
                self.assertIn("covr", mp4_tags)
                self.assertFalse(os.path.exists(png_path))

                # Resilient guard: corrupt thumbnail must NOT raise and must clean stray files
                bad_thumb = os.path.join(tmp_dir, "clip.png")
                with open(bad_thumb, "wb") as bf:
                    bf.write(b"NOT_A_VALID_IMAGE_BYTES")
                bad_info = {
                    "filepath": mp4_path,
                    "ext": "unsupported_ext",
                    "thumbnails": [{"filepath": bad_thumb}],
                }
                out_del, out_info = emb_pp.run(bad_info)
                self.assertEqual(out_del, [])
                self.assertEqual(out_info["filepath"], mp4_path)
                self.assertFalse(os.path.exists(bad_thumb))

    def test_sponsorblock_hook_does_not_block_video_history_recording(self):
        import main as app_main

        dl = downloader.MediaDownloader()
        completed_callbacks = []

        class FakeYDLWithSponsorBlock:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                pp_hooks = self.opts.get("postprocessor_hooks") or []
                out_tmpl = self.opts["outtmpl"]
                if isinstance(out_tmpl, dict):
                    out_tmpl = out_tmpl["default"]
                target_mp4 = os.path.join(os.path.dirname(out_tmpl), "Quiz Video [PZywgKG9_Ks].mp4")
                # 1. SponsorBlock finishes BEFORE download (filepath is None)
                for hk in pp_hooks:
                    hk({
                        "status": "finished",
                        "postprocessor": "SponsorBlock",
                        "info_dict": {"id": "PZywgKG9_Ks", "title": "Quiz Video", "filepath": None},
                    })
                # 2. FFmpegMerger creates the real MP4 and finishes
                with open(target_mp4, "wb") as f:
                    f.write(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 2048)
                for hk in pp_hooks:
                    hk({
                        "status": "finished",
                        "postprocessor": "FFmpegMerger",
                        "info_dict": {"id": "PZywgKG9_Ks", "title": "Quiz Video", "filepath": target_mp4},
                    })
                # 3. FFmpegMetadata finishes on the same MP4 (should deduplicate cleanly)
                for hk in pp_hooks:
                    hk({
                        "status": "finished",
                        "postprocessor": "FFmpegMetadata",
                        "info_dict": {"id": "PZywgKG9_Ks", "title": "Quiz Video", "filepath": target_mp4},
                    })
                return {"id": "PZywgKG9_Ks", "title": "Quiz Video", "filepath": target_mp4}

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(downloader.yt_dlp, "YoutubeDL", FakeYDLWithSponsorBlock):
                res = dl.download(
                    "https://www.youtube.com/watch?v=PZywgKG9_Ks",
                    {
                        "format_id": "best",
                        "ext": "mp4",
                        "type": "video",
                        "sponsorblock": True,
                        "embed_thumbnail": True,
                        "media_title": "Quiz Video",
                    },
                    tmp_dir,
                    item_complete_callback=lambda idx, t, fp: completed_callbacks.append((idx, t, fp)),
                )
            self.assertEqual(len(completed_callbacks), 1)
            self.assertEqual(completed_callbacks[0][1], "Quiz Video")
            self.assertTrue(os.path.isfile(completed_callbacks[0][2]))
            self.assertEqual(res["filepath"], completed_callbacks[0][2])

            # Verify DownloaderBridgeAPI records & retrieves the video in History and prunes stale pre-conversion entries
            api = object.__new__(app_main.DownloaderBridgeAPI)
            api._history_lock = threading.RLock()
            api._window = None
            with patch("os.path.expanduser", return_value=tmp_dir):
                # Pre-seed a dead pre-conversion entry with same stem
                dead_m4a = os.path.splitext(res["filepath"])[0] + ".m4a"
                api.add_history({"title": "Quiz Video", "type": "audio", "filepath": dead_m4a})
                ok = api._record_download_history_item(
                    res["filepath"],
                    title="Quiz Video",
                    quality="1080p",
                    media_type="video",
                    url="https://www.youtube.com/watch?v=PZywgKG9_Ks",
                    notify=False,
                )
                self.assertTrue(ok)
                hist = api.get_history()
                self.assertEqual(len(hist), 1)
                self.assertEqual(hist[0]["title"], "Quiz Video")
                self.assertEqual(hist[0]["type"], "video")
                self.assertTrue(hist[0]["file_exists"])

    def test_subtitle_http_429_recovers_and_cleans_orphan_srt_files(self):
        """Subtitle HTTP 429 must auto-recover video download, avoid greedy lang wildcards, and remove orphan .srt/.part files."""
        dl = downloader.MediaDownloader()
        calls = []

        with tempfile.TemporaryDirectory() as tmp_dir:
            # Unrelated existing file that must NEVER be deleted
            keep_file = os.path.join(tmp_dir, "keep_me.srt")
            with open(keep_file, "w", encoding="utf-8") as f:
                f.write("1\n00:00:01,000 --> 00:00:02,000\nKeep\n")

            class FakeYDLSub429:
                def __init__(self, opts):
                    self.opts = dict(opts)
                    calls.append(self.opts)

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def extract_info(self, url, download=True):
                    out_tmpl = self.opts["outtmpl"]
                    # Extract run_token embedded inside outtmpl (e.g. [20261227-...])
                    m = re.search(r"\[(\d{8}-\d{6}-\d{3}-[0-9a-f]{6})\]", str(out_tmpl))
                    tok = m.group(1) if m else "tok"
                    if self.opts.get("writesubtitles"):
                        # Simulate yt-dlp writing partial .srt + .part before YouTube returns HTTP 429 on timedtext
                        orphan_srt = os.path.join(tmp_dir, f"Video [{tok}].ar.srt")
                        orphan_part = os.path.join(tmp_dir, f"Video [{tok}].f299.mp4.part")
                        with open(orphan_srt, "w", encoding="utf-8") as f:
                            f.write("subtitle")
                        with open(orphan_part, "wb") as f:
                            f.write(b"partial")
                        raise RuntimeError("ERROR: Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests")

                    final_mp4 = os.path.join(tmp_dir, f"Video [{tok}].mp4")
                    with open(final_mp4, "wb") as f:
                        f.write(b"ftypmp42" + b"\x00" * 2048)
                    for hook in self.opts.get("progress_hooks", []):
                        hook({"status": "finished", "filename": final_mp4, "info_dict": {"id": "KVIj3PXBUOE", "title": "Jordan Video", "filepath": final_mp4}})
                    return {"id": "KVIj3PXBUOE", "title": "Jordan Video", "filepath": final_mp4}

            statuses = []
            with patch.object(downloader.yt_dlp, "YoutubeDL", FakeYDLSub429):
                res = dl.download(
                    "https://www.youtube.com/watch?v=KVIj3PXBUOE",
                    {
                        "format_id": "best",
                        "ext": "mp4",
                        "type": "video",
                        "download_subtitles": True,
                        "embed_subtitles": True,
                        "subtitle_langs": "ar,en",
                    },
                    tmp_dir,
                    status_callback=statuses.append,
                )

            self.assertEqual(len(calls), 2)
            # First attempt must use exact deduplicated language codes (no ar.*/en.* wildcards) + subtitle sleep
            self.assertEqual(calls[0].get("subtitleslangs"), ["ar", "en"])
            self.assertEqual(calls[0].get("sleep_interval_subtitles"), 1)
            # Second attempt must strip subtitles & FFmpegEmbedSubtitle
            self.assertFalse(calls[1].get("writesubtitles"))
            self.assertFalse(calls[1].get("writeautomaticsub"))
            pp_keys_retry = [p.get("key") for p in calls[1].get("postprocessors", []) if isinstance(p, dict)]
            self.assertNotIn("FFmpegEmbedSubtitle", pp_keys_retry)
            # Final video must exist, orphan .srt & .part must be gone, unrelated file untouched
            self.assertTrue(os.path.isfile(res["filepath"]))
            remaining = os.listdir(tmp_dir)
            self.assertIn("keep_me.srt", remaining)
            self.assertFalse(any(fn.endswith(".part") for fn in remaining))
            self.assertEqual([fn for fn in remaining if fn.endswith(".srt")], ["keep_me.srt"])
            self.assertTrue(any("429" in s for s in statuses))

    def test_tls_handshake_timeout_fails_fast_with_isp_block_message(self):
        dl = downloader.MediaDownloader(
            browser_sniffer=lambda u: (_ for _ in ()).throw(AssertionError("sniffer must be skipped on TLS block"))
        )

        class TlsBlockedYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                inner = TimeoutError("_ssl.c:983: The handshake operation timed out")
                raise RuntimeError("ERROR: [TikTok] 7723355457435225350: Read timed out. (read timeout=6.0)") from inner

        with patch.object(downloader.yt_dlp, "YoutubeDL", TlsBlockedYDL), patch.object(
            downloader,
            "_probe_universal_source",
            side_effect=AssertionError("universal probe must be skipped on TLS block"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                dl.fetch_info("https://www.tiktok.com/@ahmed_jakk/video/7723355457435225350")
            self.assertIn("VPN", str(ctx.exception))
            self.assertIn("Proxy", str(ctx.exception))

        # _fetch_url_resilient must also flag TLS handshake timeout as blocked without falling back to curl
        tls_err = TimeoutError("_ssl.c:983: The handshake operation timed out")
        wrapped_err = RuntimeError("Read timed out")
        wrapped_err.__cause__ = tls_err
        with patch("requests.Session.get", side_effect=wrapped_err), patch.object(
            downloader, "_curl_fetch_probe", side_effect=AssertionError("curl probe must be skipped on TLS block")
        ):
            res = downloader._fetch_url_resilient("https://www.tiktok.com/@ahmed_jakk/video/123")
            self.assertIsNotNone(res)
            self.assertTrue(res.get("blocked"))

    def test_direct_image_url_with_and_without_extension_returns_image_card_and_downloads(self):
        img_url = f"http://127.0.0.1:{self.port}/img/avatar?id=99"
        dl = downloader.MediaDownloader()

        # Case A: yt-dlp does not support it -> universal probe detects Content-Type: image/webp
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
            info = dl.fetch_info(img_url)
            self.assertTrue(info.get("is_image"))
            self.assertEqual(info["thumbnail"], img_url)
            self.assertEqual(info["audio_options"], [])
            self.assertEqual(info["video_options"][0]["type"], "file")
            self.assertEqual(info["video_options"][0]["ext"], "webp")

            with tempfile.TemporaryDirectory() as tmp_dir:
                res = dl.download(img_url, info["video_options"][0], tmp_dir)
                self.assertTrue(res["filepath"].endswith(".webp"))
                self.assertEqual(Path(res["filepath"]).read_bytes(), b"RIFF\x1a\x00\x00\x00WEBPVP8 FAKE_WEBP_BYTES")

        # Case B: yt-dlp Generic extractor matches a direct PNG URL -> must still return clean image card (not 9 MP4 options!)
        png_url = f"http://127.0.0.1:{self.port}/photos/second.png"

        class GenericImageYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                return {
                    "id": "second",
                    "title": "second",
                    "extractor_key": "Generic",
                    "ext": "png",
                    "url": png_url,
                    "vcodec": "none",
                    "acodec": "none",
                }

        with patch.object(downloader.yt_dlp, "YoutubeDL", GenericImageYDL):
            info2 = dl.fetch_info(png_url)
            self.assertTrue(info2.get("is_image"))
            self.assertEqual(info2["thumbnail"], png_url)
            self.assertNotIn("i.ytimg.com", info2["thumbnail"])
            self.assertEqual(info2["audio_options"], [])
            self.assertEqual(len(info2["video_options"]), 1)
            self.assertEqual(info2["video_options"][0]["type"], "file")
            self.assertEqual(info2["video_options"][0]["ext"], "png")

        # Case C: real yt-dlp Generic returns ext='unknown_video' for extensionless CDN images (e.g. httpbin.org/image/png)
        class GenericUnknownVideoImageYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                return {
                    "id": "avatar",
                    "title": "avatar",
                    "extractor_key": "Generic",
                    "ext": "unknown_video",
                    "url": img_url,
                    "vcodec": None,
                    "acodec": None,
                    "formats": None,
                }

        with patch.object(downloader.yt_dlp, "YoutubeDL", GenericUnknownVideoImageYDL):
            info3 = dl.fetch_info(img_url)
            self.assertTrue(info3.get("is_image"))
            self.assertEqual(info3["thumbnail"], img_url)
            self.assertEqual(info3["audio_options"], [])
            self.assertEqual(info3["video_options"][0]["type"], "file")
            self.assertEqual(info3["video_options"][0]["ext"], "webp")

    def test_webpage_with_images_only_extracts_images_and_downloads_selected_image(self):
        gallery_url = f"http://127.0.0.1:{self.port}/gallery"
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
            info = dl.fetch_info(gallery_url)
            self.assertTrue(info.get("is_image"))
            self.assertEqual(info["title"], "Photo Showcase")
            self.assertEqual(info["audio_options"], [])
            opt_urls = [o.get("direct_url", "") for o in info["video_options"]]
            self.assertTrue(any(u.endswith("/photos/hero.jpg") for u in opt_urls))
            self.assertTrue(any(u.endswith("/photos/second.png") for u in opt_urls))
            self.assertFalse(any("favicon.ico" in u or "pixel.gif" in u for u in opt_urls))

            second_opt = next(o for o in info["video_options"] if o.get("direct_url", "").endswith("/photos/second.png"))
            with tempfile.TemporaryDirectory() as tmp_dir:
                res = dl.download(gallery_url, second_opt, tmp_dir)
                self.assertTrue(res["filepath"].endswith(".png"))
                self.assertEqual(Path(res["filepath"]).read_bytes(), b"\x89PNG\r\n\x1a\nFAKE_SECOND_PNG_BYTES")

    def test_non_youtube_media_never_fabricates_ytimg_thumbnail(self):
        dl = downloader.MediaDownloader()

        class NoThumbTikTokYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                return {
                    "id": "7723355457435225350",
                    "title": "Sample Clip",
                    "uploader": "ahmed_jakk",
                    "extractor_key": "TikTok",
                    "ext": "mp4",
                }

        with patch.object(downloader.yt_dlp, "YoutubeDL", NoThumbTikTokYDL):
            info = dl.fetch_info("https://www.tiktok.com/@ahmed_jakk/video/7723355457435225350")
            self.assertEqual(info["thumbnail"], "")

    def test_browser_sniffer_image_result_propagates_direct_file_flag(self):
        def fake_img_sniffer(target_url):
            return {
                "target_url": "https://cdn.example.com/photo_hd.jpg",
                "title": "JS Rendered Photo",
                "thumbnail": "https://cdn.example.com/photo_hd.jpg",
                "referer": target_url,
                "cookie_header": "",
                "user_agent": "",
                "ext": "jpg",
                "is_direct_file": True,
                "is_image": True,
            }

        dl = downloader.MediaDownloader(browser_sniffer=fake_img_sniffer)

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
            info = dl.fetch_info("https://example.com/p/photo123")
            self.assertTrue(info.get("is_image"))
            self.assertEqual(info["audio_options"], [])
            self.assertEqual(info["video_options"][0]["type"], "file")
            self.assertEqual(info["video_options"][0]["ext"], "jpg")

    def test_clean_error_message_never_matches_403_429_404_inside_video_ids(self):
        err_403_id = (
            "ERROR: [TikTok] 7722913888664030485: Unable to download webpage: "
            "Failed to perform, curl: (28) Connection timed out after 5011 milliseconds."
        )
        msg1 = downloader.clean_error_message(err_403_id)
        self.assertNotIn("403", msg1)
        self.assertIn("VPN", msg1)
        self.assertIn("Proxy", msg1)

        err_429_id = (
            "ERROR: [TikTok] 7724072351737842983: Unable to download webpage: "
            "Failed to perform, curl: (28) Connection timed out after 5011 milliseconds."
        )
        msg2 = downloader.clean_error_message(err_429_id)
        self.assertNotIn("429", msg2)
        self.assertIn("VPN", msg2)

        err_404_id = (
            "ERROR: [TikTok] 7724041234567890123: Unable to download webpage: "
            "Failed to perform, curl: (35) SSL connect error."
        )
        msg3 = downloader.clean_error_message(err_404_id)
        self.assertNotIn("غير موجود", msg3)
        self.assertIn("VPN", msg3)

        # Real HTTP status codes must still map accurately
        self.assertIn("403", downloader.clean_error_message("HTTP Error 403: Forbidden"))
        self.assertIn("429", downloader.clean_error_message("HTTP Error 429: Too Many Requests"))
        self.assertIn("غير موجود", downloader.clean_error_message("HTTP Error 404: Not Found"))

    def test_download_fails_fast_on_isp_block_and_never_runs_direct_http_on_major_platform(self):
        dl = downloader.MediaDownloader()
        calls = []

        class Curl28YDL:
            def __init__(self, opts):
                calls.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                raise RuntimeError(
                    "ERROR: [TikTok] 7722913888664030485: Unable to download webpage: "
                    "Failed to perform, curl: (28) Connection timed out after 5011 milliseconds."
                )

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(downloader.yt_dlp, "YoutubeDL", Curl28YDL), patch.object(
                downloader, "_probe_universal_source", side_effect=AssertionError("probe must be skipped on ISP block")
            ), patch.object(
                dl, "_download_direct_http", side_effect=AssertionError("direct_http must be skipped on ISP block")
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    dl.download(
                        "https://www.tiktok.com/@makariosfaiz/video/7722913888664030485",
                        {"type": "video", "ext": "mp4"},
                        tmp_dir,
                    )
                self.assertEqual(len(calls), 1)
                self.assertIn("VPN", str(ctx.exception))
                self.assertNotIn("403", str(ctx.exception))

        # Definitive HTTP 429 on major platform must also skip webpage direct-http fallback
        calls.clear()

        class Http429YDL:
            def __init__(self, opts):
                calls.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                raise RuntimeError("ERROR: [TikTok] 12345: Unable to download webpage: HTTP Error 429: Too Many Requests")

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(downloader.yt_dlp, "YoutubeDL", Http429YDL), patch.object(
                downloader, "_probe_universal_source", side_effect=AssertionError("probe must be skipped on major 429")
            ), patch.object(
                dl, "_download_direct_http", side_effect=AssertionError("direct_http must be skipped on major 429")
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    dl.download(
                        "https://www.tiktok.com/@user/video/12345",
                        {"type": "video", "ext": "mp4"},
                        tmp_dir,
                    )
                self.assertEqual(len(calls), 1)
                self.assertIn("429", str(ctx.exception))

    def test_download_cancellation_aborts_ytdlp_logger_immediately(self):
        dl = downloader.MediaDownloader()
        continued_after_log = [False]

        class SlowRetryYDL:
            def __init__(self, opts):
                self.logger = opts.get("logger")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                dl.cancel()
                if self.logger:
                    self.logger.debug("Retrying download...")
                continued_after_log[0] = True
                return {}

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(downloader.yt_dlp, "YoutubeDL", SlowRetryYDL), patch.object(
                downloader, "_probe_universal_source", side_effect=AssertionError("probe must not run after cancel")
            ):
                with self.assertRaises(downloader.DownloadCancelled):
                    dl.download(
                        "https://www.tiktok.com/@user/video/99999",
                        {"type": "video", "ext": "mp4"},
                        tmp_dir,
                    )
                self.assertFalse(continued_after_log[0], "logger.debug must abort yt-dlp immediately on cancel")

    def test_parallel_batch_queue_runs_up_to_3_downloads_concurrently_and_cancel_stops_all(self):
        import main as app_main

        api = object.__new__(app_main.DownloaderBridgeAPI)
        api._window = None
        api._youtube_browser_win = None
        api._active_yt_hud = None
        api._dl_state_lock = threading.RLock()
        api._queue_lock = threading.RLock()
        api._history_lock = threading.RLock()
        api._sniffer_lock = threading.Lock()
        api._download_thread = None
        api._active_queue_id = None
        api._batch_workers = {}
        api._batch_progress = {}
        api._cancel_requested = False
        api.downloader = None
        api._queue_items = []

        active_count = [0]
        peak_concurrency = [0]
        done_event = threading.Event()
        cnt_lock = threading.Lock()

        with tempfile.TemporaryDirectory() as tmp_dir:
            api.save_dir = tmp_dir
            api._save_queue_items = lambda: None
            api._notify_queue_updated = lambda: None
            api._notify_history_updated = lambda force=False: None
            api._record_download_history_item = lambda *a, **kw: True

            class FakeBatchDownloader:
                def __init__(self, browser_sniffer=None):
                    self._cancelled = threading.Event()

                def cancel(self):
                    self._cancelled.set()

                def download(self, url, option, save_dir, **kwargs):
                    with cnt_lock:
                        active_count[0] += 1
                        peak_concurrency[0] = max(peak_concurrency[0], active_count[0])
                    try:
                        for _ in range(15):
                            if self._cancelled.is_set():
                                raise downloader.DownloadCancelled("Download cancelled by user")
                            time.sleep(0.02)
                        fp = os.path.join(save_dir, f"{url.rsplit('/', 1)[-1]}.mp4")
                        Path(fp).write_bytes(b"ftypmp42" + b"\x00" * 2048)
                        return {"filepath": fp, "files": [{"filepath": fp, "title": url.rsplit('/', 1)[-1]}], "count": 1}
                    finally:
                        with cnt_lock:
                            active_count[0] -= 1

            urls = [f"https://example.com/v/{i}" for i in range(4)]
            with patch("downloader.MediaDownloader", FakeBatchDownloader):
                res = api.enqueue_batch_downloads(urls, {"type": "video", "ext": "mp4", "turbo": True})
                self.assertEqual(res["added"], 4)
                deadline = time.time() + 5.0
                while time.time() < deadline:
                    statuses = [it["status"] for it in api.get_download_queue()]
                    if all(s == "completed" for s in statuses):
                        done_event.set()
                        break
                    time.sleep(0.03)
                self.assertTrue(done_event.is_set(), f"Batch did not finish in time: {api.get_download_queue()}")
                self.assertGreaterEqual(peak_concurrency[0], 2)
                self.assertLessEqual(peak_concurrency[0], 3)

                # Now verify cancel_download cancels active batch workers AND queued batch items immediately
                api._queue_items = []
                api.enqueue_batch_downloads([f"https://example.com/c/{i}" for i in range(5)], {"type": "video", "ext": "mp4", "turbo": True})
                time.sleep(0.08)
                api.cancel_download()
                deadline2 = time.time() + 2.0
                while time.time() < deadline2:
                    statuses2 = [it["status"] for it in api.get_download_queue()]
                    if all(s in ("cancelled", "completed", "failed") for s in statuses2):
                        break
                    time.sleep(0.03)
                final_statuses = [it["status"] for it in api.get_download_queue()]
                self.assertTrue(all(s == "cancelled" for s in final_statuses), f"Expected all cancelled, got {final_statuses}")

    def test_chrome_extension_supports_browser_vpn_direct_and_batch_downloads(self):
        import json
        import shutil
        import subprocess

        root = Path(__file__).resolve().parent.parent
        ext_dir = root / "extension"

        for mf_name in ("manifest.json", "manifest.firefox.json"):
            mf = json.loads((ext_dir / mf_name).read_text(encoding="utf-8"))
            self.assertEqual(mf["manifest_version"], 3)
            self.assertIn("downloads", mf.get("permissions", []), f"{mf_name} missing downloads permission")
            self.assertIn("tabs", mf.get("permissions", []), f"{mf_name} missing tabs permission")
            hosts = mf.get("host_permissions", [])
            self.assertIn("https://*.tiktok.com/*", hosts, f"{mf_name} missing tiktok host permission")
            self.assertNotIn("youtube", mf.get("description", "").lower())

        content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
        self.assertNotIn(".innerHTML", content_js, "content.js must remain TrustedHTML-safe (zero .innerHTML)")
        self.assertIn("SDN_CAPTURE_TAB_MEDIA", content_js)
        self.assertIn("__UNIVERSAL_DATA_FOR_REHYDRATION__", content_js)

        popup_html = (ext_dir / "popup.html").read_text(encoding="utf-8")
        self.assertIn('id="btnBrowserDl"', popup_html)
        self.assertIn('id="batchBrowserArea"', popup_html)
        self.assertIn('id="btnBatchBrowserGo"', popup_html)

        node_bin = shutil.which("node")
        if not node_bin:
            return

        # Execute real extension/background.js inside Node.js to test SDN_BROWSER_DOWNLOAD & SDN_BROWSER_BATCH
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const bgCode = fs.readFileSync(process.argv[1], 'utf8');

const downloads = [];
const listeners = [];
const storageData = {};

const fakeTikTokHtml = (id, title) =>
  '<html><head></head><body><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">' +
  JSON.stringify({
    __DEFAULT_SCOPE__: {
      'webapp.video-detail': {
        itemInfo: {
          itemStruct: {
            id,
            desc: title,
            author: { uniqueId: 'creator_' + id },
            video: {
              playAddr: 'https://v16-webapp-prime.tiktok.com/video/tos/' + id + '.mp4',
              bitrateInfo: [{ PlayAddr: { UrlList: ['https://v16-webapp-prime.tiktok.com/video/tos/' + id + '_hd.mp4'] } }]
            },
            music: { playUrl: 'https://sf16.tiktokcdn.com/obj/' + id + '.mp3' }
          }
        }
      }
    }
  }) + '</script></body></html>';

const sandbox = {
  console,
  URL,
  setTimeout,
  clearTimeout,
  fetch: async (url) => {
    const m = String(url).match(/video\/(\d+)/);
    if (m) {
      return { ok: true, status: 200, text: async () => fakeTikTokHtml(m[1], 'Clip ' + m[1]) };
    }
    return { ok: false, status: 404, text: async () => '' };
  },
  chrome: {
    runtime: {
      lastError: null,
      onInstalled: { addListener: () => {} },
      onMessage: { addListener: (fn) => listeners.push(fn) }
    },
    contextMenus: {
      removeAll: (cb) => cb && cb(),
      create: () => {},
      onClicked: { addListener: () => {} }
    },
    commands: { onCommand: { addListener: () => {} } },
    notifications: { create: () => {} },
    tabs: { query: (_q, cb) => cb([]), sendMessage: () => {} },
    storage: {
      session: {
        get: async (k) => (typeof k === 'string' ? { [k]: storageData[k] } : { ...storageData }),
        set: async (obj) => Object.assign(storageData, obj)
      }
    },
    downloads: {
      download: (opts, cb) => {
        downloads.push(opts);
        const id = downloads.length;
        if (cb) cb(id);
        return Promise.resolve(id);
      }
    }
  }
};

vm.runInNewContext(bgCode, sandbox, { filename: 'background.js' });

function sendMsg(msg) {
  return new Promise((resolve) => {
    listeners[0](msg, {}, resolve);
  });
}

(async () => {
  const r1 = await sendMsg({
    type: 'SDN_BROWSER_DOWNLOAD',
    url: 'https://cdn.example.com/pic.png',
    filename: 'my_pic.png'
  });
  if (!r1 || !r1.ok || downloads.length !== 1 || downloads[0].filename !== 'my_pic.png') {
    throw new Error('SDN_BROWSER_DOWNLOAD failed: ' + JSON.stringify({ r1, downloads }));
  }

  const r2 = await sendMsg({
    type: 'SDN_BROWSER_BATCH',
    urls: [
      'https://www.tiktok.com/@a/video/7722913888664030485',
      'https://www.tiktok.com/@b/video/7724072351737842983',
      'https://cdn.example.com/direct_photo.jpg'
    ]
  });
  if (!r2 || !r2.ok || r2.downloaded !== 3 || downloads.length !== 4) {
    throw new Error('SDN_BROWSER_BATCH failed: ' + JSON.stringify({ r2, downloads }));
  }
  const dlUrls = downloads.map(d => d.url);
  if (!dlUrls.some(u => u.includes('7722913888664030485')) || !dlUrls.some(u => u.includes('7724072351737842983'))) {
    throw new Error('Expected extracted TikTok MP4 URLs, got: ' + JSON.stringify(dlUrls));
  }
  console.log('EXT_NODE_HARNESS_OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", harness, str(ext_dir / "background.js")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node extension test failed:\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("EXT_NODE_HARNESS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
