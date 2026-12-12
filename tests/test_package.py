import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ack.package import _copy_include


class PackageTest(unittest.TestCase):
    def test_include_folder_keeps_data_relative_path(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / 'Data'
            (data / 'Scripts' / 'Mod').mkdir(parents=True)
            (data / 'Scripts' / 'Mod' / 'A.pex').write_bytes(b'pex')
            staging = Path(tmp) / 'staging'
            copied = _copy_include(data / 'Scripts', data, staging)
            self.assertEqual(copied, ['Scripts/Mod/A.pex'])
            self.assertEqual((staging / 'Scripts' / 'Mod' / 'A.pex').read_bytes(), b'pex')

    def test_include_file(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / 'Data'
            data.mkdir()
            (data / 'Readme.txt').write_text('x', encoding='utf8')
            staging = Path(tmp) / 'staging'
            copied = _copy_include(data / 'Readme.txt', data, staging)
            self.assertEqual(copied, ['Readme.txt'])


if __name__ == '__main__':
    unittest.main()
