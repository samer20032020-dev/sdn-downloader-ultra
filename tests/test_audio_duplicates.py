# -*- coding: utf-8 -*-
"""Unit tests for AuraMedia audio duplicate detection and batch cleanup."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main


class TestAudioDuplicates(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(main.DownloaderBridgeAPI)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_audio(self, name: str, data: bytes) -> dict:
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return {
            "title": p.stem,
            "filepath": str(p),
            "uploader": p.parent.name,
            "format": p.suffix.lstrip(".").upper(),
            "size": len(data),
        }

    def test_exact_sha256_duplicate_even_with_different_names(self):
        payload = b"ID3" + (b"AUDIO_FRAME_1234" * 200)
        t1 = self._make_audio("Song Original.mp3", payload)
        t2 = self._make_audio("sub/Renamed_Copy (1).mp3", payload)
        t3 = self._make_audio("Totally Different.mp3", b"ID3" + (b"OTHER_AUDIO" * 150))

        res = self.api.find_duplicate_music_tracks([t1, t2, t3])
        self.assertTrue(res["ok"])
        self.assertEqual(res["total_groups"], 1)
        self.assertEqual(res["total_duplicates"], 1)
        self.assertEqual(res["reclaimable_bytes"], len(payload))

        grp = res["groups"][0]
        self.assertEqual(grp["reason"], "exact")
        self.assertEqual(len(grp["items"]), 2)
        # Clean original name wins over "(1)" copy name
        self.assertEqual(grp["items"][0]["title"], "Song Original")
        self.assertTrue(grp["items"][0]["is_original"])
        self.assertFalse(grp["items"][0]["selected"])
        self.assertFalse(grp["items"][1]["is_original"])
        self.assertTrue(grp["items"][1]["selected"])

    def test_same_source_id_prefers_higher_quality_format(self):
        t_mp3 = self._make_audio("Track [dQw4w9WgXcQ] [20261231-120000].mp3", b"a" * 5000)
        t_flac = self._make_audio("Track [dQw4w9WgXcQ].flac", b"b" * 12000)

        res = self.api.find_duplicate_music_tracks([t_mp3, t_flac])
        self.assertEqual(res["total_groups"], 1)
        grp = res["groups"][0]
        self.assertEqual(grp["reason"], "source_id")
        self.assertEqual(grp["items"][0]["format"], "FLAC")
        self.assertTrue(grp["items"][0]["is_original"])
        self.assertEqual(grp["items"][1]["format"], "MP3")
        self.assertTrue(grp["items"][1]["selected"])

    def test_normalized_arabic_and_copy_suffix_titles(self):
        t1 = self._make_audio("شيرين - متحاسبنيش.mp3", b"1" * 4000)
        t2 = self._make_audio("01 - شيرين - متحاسبنيش (1).mp3", b"2" * 3500)
        t3 = self._make_audio("شيرين - متحاسبنيش [MP3].mp3", b"3" * 3000)
        unique = self._make_audio("أغنية مختلفة تماما.mp3", b"4" * 2500)

        res = self.api.find_duplicate_music_tracks([t1, t2, t3, unique])
        self.assertEqual(res["total_groups"], 1)
        self.assertEqual(res["total_duplicates"], 2)
        grp = res["groups"][0]
        self.assertEqual(grp["reason"], "title")
        self.assertEqual(grp["items"][0]["filepath"], t1["filepath"])
        self.assertTrue(grp["items"][0]["is_original"])
        self.assertTrue(all(x["selected"] for x in grp["items"][1:]))

    def test_batch_delete_only_deletes_valid_audio_files(self):
        a1 = self._make_audio("dup1.mp3", b"x" * 1024)
        a2 = self._make_audio("dup2.m4a", b"y" * 2048)
        non_audio = self.dir / "important.txt"
        non_audio.write_text("keep me", encoding="utf-8")

        res = self.api.delete_music_tracks_batch([a1["filepath"], a2["filepath"], str(non_audio)])
        self.assertTrue(res["ok"])
        self.assertEqual(res["deleted_count"], 2)
        self.assertEqual(res["freed_bytes"], 3072)
        self.assertFalse(os.path.exists(a1["filepath"]))
        self.assertFalse(os.path.exists(a2["filepath"]))
        self.assertTrue(non_audio.is_file())
        self.assertEqual(len(res["failed"]), 1)

    def test_ui_exposes_duplicates_toolbar_and_modal(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        for token in (
            'id="findDuplicatesBtn"',
            'id="dupCountPill"',
            'id="duplicatesModal"',
            'function openDuplicatesModal',
            'function closeDuplicatesModal',
            'function runDeleteSelectedDuplicates',
            'function deleteSingleDuplicateItem',
            'function previewDuplicateTrack',
        ):
            self.assertIn(token, html, f"ui/index.html missing {token}")


if __name__ == "__main__":
    unittest.main()
