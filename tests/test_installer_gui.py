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
        exe_path = os.path.join(self.temp_dir.name, "SDN_Downloader.exe")
        with open(exe_path, "w") as f:
            f.write("mock_exe")
        is_inst, ver = check_dir_is_installation(self.temp_dir.name)
        self.assertTrue(is_inst)
        self.assertIsNone(ver)

    def test_check_dir_with_version_json(self):
        with open(os.path.join(self.temp_dir.name, "SDN_Downloader.exe"), "w", encoding="utf-8") as f:
            f.write("mock_exe")
        vjson_path = os.path.join(self.temp_dir.name, "version.json")
        with open(vjson_path, "w", encoding="utf-8") as f:
            json.dump({"version": "1.0.6", "name": "SDN Downloader Ultra"}, f)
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
        with open(os.path.join(existing_path, "SDN_Downloader.exe"), "w", encoding="utf-8") as f:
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

if __name__ == '__main__':
    unittest.main()
