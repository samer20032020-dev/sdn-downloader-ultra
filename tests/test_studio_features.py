# -*- coding: utf-8 -*-
"""End-to-end tests for v1.0.153 Studio & Connectivity features:
  1. Pure-Python ISO QR Code SVG generator
  2. SDN AirBeam ephemeral local Wi-Fi server (HTML page, JSON meta, Range download, transfer counter)
  3. Studio Audio Remix Exporter (FFmpeg Slowed / 8D / Bass / Vocal / Karaoke)
  4. Auto-DJ Continuous Mixtape Builder (FFmpeg acrossfade chain)
  5. Lyric-to-Track Search & snippet extraction
  6. Desktop & Mobile UI wiring contract checks
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import studio_features
from downloader import get_ffmpeg_path


def _has_ffmpeg() -> bool:
    ff = get_ffmpeg_path()
    return bool(ff and (os.path.isfile(ff) or shutil.which(ff)))


def _make_sine_mp3(path: Path, freq: int = 440, dur: float = 2.5):
    ffmpeg = get_ffmpeg_path()
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={dur}",
        "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k", str(path),
    ]
    subprocess.run(cmd, check=True, timeout=30)


class TestStudioFeatures(unittest.TestCase):
    def test_qr_encoder_generates_valid_iso_matrix_and_svg(self):
        for payload, min_size in [
            ("http://192.168.1.5:51234/s/abc123XY", 25),
            ("https://github.com/samer20032020-dev/sdn-downloader-ultra/releases/tag/v1.0.153", 33),
        ]:
            mat = studio_features.encode_qr_matrix(payload)
            n = len(mat)
            self.assertGreaterEqual(n, min_size)
            self.assertEqual(len(mat[0]), n)
            # Verify all 3 finder patterns (7x7 outer ring dark, 3x3 center dark)
            for fr, fc in ((0, 0), (0, n - 7), (n - 7, 0)):
                self.assertEqual(mat[fr][fc], 1)
                self.assertEqual(mat[fr + 3][fc + 3], 1)
                self.assertEqual(mat[fr + 1][fc + 1], 0)
            # Fixed dark module at (n - 8, 8)
            self.assertEqual(mat[n - 8][8], 1)

            svg = studio_features.generate_qr_svg(payload)
            self.assertTrue(svg.startswith("<svg "))
            self.assertIn("</svg>", svg)
            self.assertIn("<rect ", svg)

    def test_airbeam_server_serves_page_meta_and_range_download(self):
        mgr = studio_features.AirBeamManager()
        try:
            with tempfile.TemporaryDirectory() as td:
                sample = Path(td) / "شيرين - أغنية اختبار.mp3"
                payload = b"SDN_AIRBEAM_TEST_DATA_" * 2048
                sample.write_bytes(payload)

                info = mgr.start_share(str(sample))
                self.assertTrue(info["ok"])
                self.assertIn("<svg ", info["qr_svg"])
                self.assertEqual(info["size_bytes"], len(payload))
                port = info["port"]
                tok = info["token"]

                # 1. Landing HTML page (/s/<token>)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/s/{tok}", timeout=5) as r:
                    html = r.read().decode("utf-8")
                    self.assertEqual(r.status, 200)
                    self.assertIn("AuraMedia AirBeam", html)
                    self.assertIn("شيرين - أغنية اختبار.mp3", html)

                # 2. JSON metadata (/meta/<token>)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/meta/{tok}", timeout=5) as r:
                    meta = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(meta["ok"])
                    self.assertEqual(meta["filename"], sample.name)
                    self.assertEqual(meta["size_bytes"], len(payload))

                # 3. Full download (/dl/<token>) increments transfer counter
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/dl/{tok}", timeout=5) as r:
                    got = r.read()
                    self.assertEqual(got, payload)
                    self.assertIn("attachment;", r.headers.get("Content-Disposition", ""))

                st = mgr.get_status()
                self.assertEqual(st["downloads"], 1)

                # 4. Partial byte Range request (206 Partial Content)
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/dl/{tok}",
                    headers={"Range": "bytes=0-127"},
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertEqual(r.status, 206)
                    self.assertEqual(r.read(), payload[:128])
        finally:
            mgr.stop_share()
            self.assertFalse(mgr.get_status()["active"])

    @unittest.skipUnless(_has_ffmpeg(), "FFmpeg binary not installed on CI runner")
    def test_audio_remix_export_real_ffmpeg(self):
        ffmpeg = get_ffmpeg_path()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "demo_song.mp3"
            _make_sine_mp3(src, freq=440, dur=2.0)

            for mood in ("slowed", "8d", "bass", "vocal", "karaoke"):
                res = studio_features.export_audio_remix_file(str(src), mood, ffmpeg)
                self.assertTrue(res["ok"], f"Remix failed for {mood}: {res}")
                out_p = Path(res["output_path"])
                self.assertTrue(out_p.is_file())
                self.assertGreater(out_p.stat().st_size, 1000)

            bad = studio_features.export_audio_remix_file(str(src), "normal", ffmpeg)
            self.assertFalse(bad["ok"])

    @unittest.skipUnless(_has_ffmpeg(), "FFmpeg binary not installed on CI runner")
    def test_auto_dj_mixtape_builder_real_ffmpeg(self):
        ffmpeg = get_ffmpeg_path()
        with tempfile.TemporaryDirectory() as td:
            t1 = Path(td) / "track1.mp3"
            t2 = Path(td) / "track2.mp3"
            _make_sine_mp3(t1, freq=440, dur=3.0)
            _make_sine_mp3(t2, freq=554, dur=3.0)

            res = studio_features.build_continuous_mixtape(
                filepaths=[str(t1), str(t2)],
                output_dir=td,
                mixtape_name="ميكس السيارة التجريبي",
                crossfade_sec=1.5,
                ffmpeg_path=ffmpeg,
            )
            self.assertTrue(res["ok"], f"Mixtape failed: {res}")
            self.assertEqual(res["track_count"], 2)
            out_p = Path(res["output_path"])
            self.assertTrue(out_p.is_file())
            self.assertGreater(out_p.stat().st_size, 5000)

            too_few = studio_features.build_continuous_mixtape([str(t1)], td, "x", 3.0, ffmpeg)
            self.assertFalse(too_few["ok"])

    def test_remix_and_mixtape_ffmpeg_commands_portable(self):
        """Runs on all CI environments (even without ffmpeg binary) to verify filtergraphs & validation."""
        with tempfile.TemporaryDirectory() as td:
            f1 = Path(td) / "song1.mp3"
            f2 = Path(td) / "song2.mp3"
            f1.write_bytes(b"FAKE_MP3_1")
            f2.write_bytes(b"FAKE_MP3_2")

            self.assertFalse(studio_features.export_audio_remix_file(str(f1), "normal", "ffmpeg")["ok"])
            self.assertFalse(studio_features.build_continuous_mixtape([str(f1)], td, "mix", 5.0, "ffmpeg")["ok"])

            captured = []

            def _fake_run(cmd, **kwargs):
                captured.append(cmd)
                Path(cmd[-1]).write_bytes(b"RENDERED_MP3_OUTPUT")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with mock.patch("studio_features.subprocess.run", side_effect=_fake_run):
                r_kar = studio_features.export_audio_remix_file(str(f1), "karaoke", "ffmpeg")
                self.assertTrue(r_kar["ok"])
                self.assertIn("[كاريوكي]", r_kar["filename"])
                self.assertIn("c0-c1", " ".join(captured[-1]))

                r_mix = studio_features.build_continuous_mixtape([str(f1), str(f2)], td, "ميكس", 5.0, "ffmpeg")
                self.assertTrue(r_mix["ok"])
                self.assertEqual(r_mix["track_count"], 2)
                self.assertIn("acrossfade=d=5.0", " ".join(captured[-1]))

    def test_lyric_snippet_extraction(self):
        lrc = "[00:12.40] على بالي ولا انت داري\n[00:18.10] باللي جرالي والليالي\n"
        snip = studio_features._extract_lyric_snippet(lrc, "انت داري")
        self.assertIn("على بالي", snip)
        self.assertNotIn("[00:12", snip)

    def test_smart_arabic_english_track_deduplication(self):
        raw = [
            {
                "id": "1", "title": "انتي معلمه", "artist": "Hamo Bikaو Omar Kamal",
                "duration": 193, "has_synced": True, "synced_lyrics": "[00:01] x",
                "preview_url": "", "artwork": "", "snippet": "DJ Saso",
            },
            {
                "id": "2", "title": "انتي معلمة", "artist": "Omar Kamal, Hamo Bika",
                "duration": 192, "has_synced": True, "synced_lyrics": "[00:01] x",
                "preview_url": "https://audio.example/1.m4a", "artwork": "https://img/1.jpg", "snippet": "DJ Saso",
            },
            {
                "id": "3", "title": "انتي قلبي", "artist": "Omar Kamal, Shaimaa El Maghraby",
                "duration": 192, "has_synced": True, "synced_lyrics": "[00:01] y",
                "preview_url": "https://audio.example/2.m4a", "artwork": "https://img/2.jpg", "snippet": "ما تيجي",
            },
            {
                "id": "4", "title": "انتي قلبي", "artist": "Omar Kamal",
                "duration": 192, "has_synced": False, "synced_lyrics": "",
                "preview_url": "", "artwork": "", "snippet": "ما تيجي",
            },
            {
                "id": "5", "title": "انتي الونس", "artist": "ليل المحمدي",
                "duration": 229, "has_synced": True, "synced_lyrics": "[00:01] z",
                "preview_url": "", "artwork": "", "snippet": "سلفيني",
            },
            {
                "id": "6", "title": "عدت الايام خدتني - موالي", "artist": "Ahmed Mashal",
                "duration": 189, "has_synced": False, "synced_lyrics": "",
                "preview_url": "https://audio.example/3.m4a", "artwork": "", "snippet": "موالي موال حزين",
            },
            {
                "id": "7", "title": "عدت الايام خدتني - موالي", "artist": "احمد مشعل",
                "duration": 189, "has_synced": True, "synced_lyrics": "[00:01] m",
                "preview_url": "", "artwork": "", "snippet": "موالي موال حزين",
            },
        ]
        deduped = studio_features._dedupe_tracks(raw)
        self.assertEqual(len(deduped), 4)
        titles = [studio_features._norm_arabic_latin(x["title"]) for x in deduped]
        self.assertEqual(titles, ["انتي معلمه", "انتي قلبي", "انتي الونس", "عدت الايام خدتني موالي"])
        # Winner merges best synced lyrics + preview URL + cover art + cleaner artist name
        self.assertEqual(deduped[0]["preview_url"], "https://audio.example/1.m4a")
        self.assertTrue(deduped[0]["has_synced"])
        self.assertEqual(deduped[1]["artwork"], "https://img/2.jpg")
        # Arabic vs English transliterated artist for same song merged into ONE with both lyrics & preview!
        self.assertTrue(deduped[3]["has_synced"])
        self.assertEqual(deduped[3]["preview_url"], "https://audio.example/3.m4a")

    def test_desktop_and_mobile_ui_contracts(self):
        root = Path(__file__).resolve().parent.parent
        pc_html = (root / "ui" / "index.html").read_text(encoding="utf-8")
        mob_html = (root / "www" / "index.html").read_text(encoding="utf-8")

        for token in (
            'data-mood="karaoke"',
            'id="saveRemixBtn"',
            'id="djCrossfadeBtn"',
            'id="crossfadeDeck"',
            'id="lyricRadarModal"',
            'id="mixtapeModal"',
            'id="airbeamModal"',
            'function exportCurrentAudioRemix',
            'function checkAndTriggerDjCrossfade',
            'function runBuildMixtape',
            'function runLyricRadarSearch',
            'function openAirBeamModal',
        ):
            self.assertIn(token, pc_html, f"Missing Desktop UI hook: {token}")

        for token in (
            'id="airbeamReceiveModal"',
            'function openAirBeamReceiveModal',
            'function probeAirBeamLink',
            'function downloadAirBeamFile',
        ):
            self.assertIn(token, mob_html, f"Missing Mobile UI hook: {token}")


if __name__ == "__main__":
    unittest.main()
