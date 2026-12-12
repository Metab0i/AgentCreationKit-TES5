import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ack import asset


class AssetTest(unittest.TestCase):
    def test_dds_header(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / 'x.dds'
            data = bytearray(128)
            data[:4] = b'DDS '
            struct.pack_into('<II', data, 12, 64, 128)   # height, width
            struct.pack_into('<II', data, 24, 1, 9)      # depth, mipmaps
            data[84:88] = b'DXT5'
            p.write_bytes(data)
            d = asset.dds(p)
            self.assertEqual((d.width, d.height, d.mipmaps, d.fourcc, d.depth), (128, 64, 9, 'DXT5', 1))

    def test_nif_texture_scan(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / 'x.nif'
            p.write_bytes(b'junk textures\\actors\\dog\\dog.dds\x00 more textures\\a\\a_n.dds\x00')
            self.assertEqual(asset.nif_textures(p), ['textures\\actors\\dog\\dog.dds', 'textures\\a\\a_n.dds'])


if __name__ == '__main__':
    unittest.main()
