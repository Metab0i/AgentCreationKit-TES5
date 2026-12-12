import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ack import ini


class IniSwitchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        (self.folder / 'Skyrim.ini').write_text('user main', encoding='utf8')
        (self.folder / 'SkyrimPrefs.ini').write_text('user prefs', encoding='utf8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_enable_keeps_user_file_and_disable_restores_it(self):
        (self.folder / 'Skyrim.moddev.ini').write_text('dev main', encoding='utf8')
        (self.folder / 'SkyrimPrefs.moddev.ini').write_text('dev prefs', encoding='utf8')
        ini.enable(self.folder)
        self.assertEqual((self.folder / 'Skyrim.ini').read_text(encoding='utf8'), 'dev main')
        self.assertEqual((self.folder / 'SkyrimPrefs.ini').read_text(encoding='utf8'), 'dev prefs')
        self.assertTrue((self.folder / 'Skyrim.ini.user-backup').exists())
        ini.disable(self.folder)
        self.assertEqual((self.folder / 'Skyrim.ini').read_text(encoding='utf8'), 'user main')
        self.assertEqual((self.folder / 'SkyrimPrefs.ini').read_text(encoding='utf8'), 'user prefs')

    def test_enable_refuses_without_dev_file(self):
        with self.assertRaises(FileNotFoundError):
            ini.enable(self.folder)


if __name__ == '__main__':
    unittest.main()
