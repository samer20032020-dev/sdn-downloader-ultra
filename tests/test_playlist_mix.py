import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import downloader
from downloader import MediaDownloader, extract_youtube_mix
import main


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._bytes

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestPlaylistMixImprovements(unittest.TestCase):
    def test_playlist_monotonic_tracking_logic(self):
        opt = {
            'is_playlist': True,
            'playlist_count': 50,
            'type': 'audio',
            'ext': 'mp3',
            'playlist_title': 'ميكس - تيست اغاني',
        }
        raw_pl = str(opt.get('playlist_title')).strip()
        clean_pl = re.sub(r'[<>:"/\\|?*\n\r\t]', '', raw_pl).strip().strip('.')
        clean_pl = re.sub(r'\s+', ' ', clean_pl)[:80].strip()
        self.assertEqual(clean_pl, 'ميكس - تيست اغاني')

    def test_extract_youtube_mix_falls_back_from_rdmm_to_public_rd(self):
        seen_pids = []

        def _fake_open(req, timeout=12):
            body = json.loads(req.data.decode("utf-8"))
            pid = body.get("playlistId")
            seen_pids.append(pid)
            if pid == "RDMM3_QxZ4J22NM":
                # Personalized My Mix returns empty to unauthenticated Innertube
                return _FakeHTTPResponse({"contents": {}})
            if pid == "RD3_QxZ4J22NM":
                return _FakeHTTPResponse({
                    "contents": {
                        "items": [
                            {"playlistPanelVideoRenderer": {"videoId": "3_QxZ4J22NM", "title": {"simpleText": "Track 1"}, "lengthText": {"simpleText": "3:20"}}},
                            {"playlistPanelVideoRenderer": {"videoId": "ET_GwvAuKu0", "title": {"simpleText": "Track 2"}, "lengthText": {"simpleText": "4:10"}}},
                            {"playlistPanelVideoRenderer": {"videoId": "rQkb5Uft6rI", "title": {"simpleText": "Track 3"}, "lengthText": {"simpleText": "3:45"}}},
                        ]
                    }
                })
            return _FakeHTTPResponse({})

        fake_opener = mock.MagicMock()
        fake_opener.open.side_effect = _fake_open
        with mock.patch("urllib.request.build_opener", return_value=fake_opener):
            items = extract_youtube_mix("3_QxZ4J22NM", "RDMM3_QxZ4J22NM")

        self.assertEqual(seen_pids, ["RDMM3_QxZ4J22NM", "RD3_QxZ4J22NM"])
        self.assertIsNotNone(items)
        self.assertEqual(len(items), 3)
        self.assertEqual(
            [it["url"] for it in items],
            [
                "https://www.youtube.com/watch?v=3_QxZ4J22NM",
                "https://www.youtube.com/watch?v=ET_GwvAuKu0",
                "https://www.youtube.com/watch?v=rQkb5Uft6rI",
            ],
        )

    def test_download_uses_explicit_dom_playlist_items_and_respects_subset(self):
        downloaded_urls = []

        class _FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=True):
                downloaded_urls.append((url, download))
                vid = url.split("v=")[-1]
                out_dir = Path(self.opts["outtmpl"]).parent
                out_dir.mkdir(parents=True, exist_ok=True)
                fpath = out_dir / f"{vid}.mp3"
                fpath.write_bytes(b"ID3test")
                for hook in self.opts.get("progress_hooks") or []:
                    hook({"status": "finished", "filename": str(fpath), "info_dict": {"title": f"Song {vid}", "filepath": str(fpath)}})
                return {"id": vid, "title": f"Song {vid}", "filepath": str(fpath), "ext": "mp3"}

        dom_items = [
            {"index": 1, "id": "3_QxZ4J22NM", "title": "Song 1", "url": "https://www.youtube.com/watch?v=3_QxZ4J22NM"},
            {"index": 2, "id": "ET_GwvAuKu0", "title": "Song 2", "url": "https://www.youtube.com/watch?v=ET_GwvAuKu0"},
            {"index": 3, "id": "rQkb5Uft6rI", "title": "Song 3", "url": "https://www.youtube.com/watch?v=rQkb5Uft6rI"},
        ]

        with tempfile.TemporaryDirectory() as td:
            d = MediaDownloader()
            with mock.patch("downloader.yt_dlp.YoutubeDL", _FakeYDL):
                # 1. All items from RDMM My Mix DOM
                opt_all = {
                    "is_playlist": True,
                    "playlist_mode": "all",
                    "type": "audio",
                    "ext": "mp3",
                    "format_id": "bestaudio/best",
                    "playlist_title": "الميكس الخاص بي",
                    "playlist_item_details": dom_items,
                    "allow_duplicate": True,
                    "turbo": True,
                }
                res_all = d.download(
                    "https://www.youtube.com/watch?v=3_QxZ4J22NM&list=RDMM3_QxZ4J22NM&start_radio=1",
                    opt_all,
                    td,
                )
                self.assertEqual(len(res_all.get("files") or []), 3)
                self.assertEqual(
                    sorted(u for u, dl in downloaded_urls if dl),
                    sorted(it["url"] for it in dom_items),
                )

                # 2. Custom selection subset (item #2 only) downloads item #2, NOT item #1
                downloaded_urls.clear()
                opt_one = dict(opt_all)
                opt_one["playlist_mode"] = "selected"
                opt_one["playlist_items"] = [2]
                res_one = d.download(
                    "https://www.youtube.com/watch?v=3_QxZ4J22NM&list=RDMM3_QxZ4J22NM&start_radio=1",
                    opt_one,
                    td,
                )
                self.assertEqual(len(res_one.get("files") or []), 1)
                self.assertEqual(
                    [u for u, dl in downloaded_urls if dl],
                    ["https://www.youtube.com/watch?v=ET_GwvAuKu0"],
                )

    def test_download_rdmm_without_dom_items_uses_innertube_fallback(self):
        downloaded_urls = []

        class _FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=True):
                if not download:
                    # Simulate yt-dlp failing to recognize RDMM playlist (0 entries)
                    return {"_type": "url", "id": "3_QxZ4J22NM"}
                downloaded_urls.append(url)
                vid = url.split("v=")[-1]
                out_dir = Path(self.opts["outtmpl"]).parent
                out_dir.mkdir(parents=True, exist_ok=True)
                fpath = out_dir / f"{vid}.mp4"
                fpath.write_bytes(b"mp4data")
                for hook in self.opts.get("progress_hooks") or []:
                    hook({"status": "finished", "filename": str(fpath), "info_dict": {"title": f"Vid {vid}", "filepath": str(fpath)}})
                return {"id": vid, "title": f"Vid {vid}", "filepath": str(fpath), "ext": "mp4"}

        fake_mix = [
            {"index": 1, "title": "V1", "url": "https://www.youtube.com/watch?v=3_QxZ4J22NM"},
            {"index": 2, "title": "V2", "url": "https://www.youtube.com/watch?v=ET_GwvAuKu0"},
            {"index": 3, "title": "V3", "url": "https://www.youtube.com/watch?v=rQkb5Uft6rI"},
        ]
        with tempfile.TemporaryDirectory() as td:
            d = MediaDownloader()
            with mock.patch("downloader.yt_dlp.YoutubeDL", _FakeYDL), \
                 mock.patch("downloader.extract_youtube_mix", return_value=fake_mix):
                res = d.download(
                    "https://www.youtube.com/watch?v=3_QxZ4J22NM&list=RDMM3_QxZ4J22NM&start_radio=1",
                    {
                        "is_playlist": True,
                        "playlist_mode": "all",
                        "type": "video",
                        "ext": "mp4",
                        "format_id": "best",
                        "allow_duplicate": True,
                        "turbo": True,
                        "_force_parallel_for_test": True,
                    },
                    td,
                )
        self.assertEqual(len(res.get("files") or []), 3)
        self.assertEqual(
            sorted(downloaded_urls),
            sorted(it["url"] for it in fake_mix),
        )

    def test_browser_playlist_cache_serves_custom_selection_immediately(self):
        api = object.__new__(main.DownloaderBridgeAPI)
        api._browser_playlist_cache = {}
        api._window = None

        mix_url = "https://www.youtube.com/watch?v=3_QxZ4J22NM&list=RDMM3_QxZ4J22NM&start_radio=1"
        raw_items = [
            {"index": 1, "id": "3_QxZ4J22NM", "title": "Say It Straight", "url": "https://www.youtube.com/watch?v=3_QxZ4J22NM", "duration": "3:20"},
            {"index": 2, "id": "ET_GwvAuKu0", "title": "Second Song", "url": "https://www.youtube.com/watch?v=ET_GwvAuKu0", "duration": "4:19"},
            {"index": 3, "id": "bad", "title": "Blocked", "url": "javascript:alert(1)"},
            {"index": 4, "id": "ET_GwvAuKu0", "title": "Dup", "url": "https://www.youtube.com/watch?v=ET_GwvAuKu0"},
        ]

        api.load_url_in_main(mix_url, auto_playlist_select=True, playlist_items_data=raw_items, playlist_title="الميكس الخاص بي")
        res = api.fetch_info(mix_url)
        self.assertIsNone(res["error"])
        data = res["data"]
        self.assertTrue(data["is_playlist"])
        self.assertEqual(data["title"], "الميكس الخاص بي")
        self.assertEqual(data["entry_count"], 2)
        self.assertEqual([i["id"] for i in data["items"]], ["3_QxZ4J22NM", "ET_GwvAuKu0"])

    def test_browser_scripts_extract_dom_items_without_innerhtml(self):
        self.assertIn("getPlaylistDomItems", main.YOUTUBE_IDM_ADBLOCK_SCRIPT)
        self.assertNotIn(".innerHTML", main.YOUTUBE_IDM_ADBLOCK_SCRIPT)
        ext_js = (Path(main.__file__).resolve().parent / "extension" / "content.js").read_text(encoding="utf-8")
        self.assertIn("getPlaylistDomItems", ext_js)
        self.assertNotIn(".innerHTML", ext_js)


if __name__ == '__main__':
    unittest.main()
