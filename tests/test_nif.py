import struct
import tempfile
import unittest
from pathlib import Path

from ack import asset, nif

MAGIC = b'Gamebryo File Format, Version 20.2.0.7\n'


def make_nif(textures, block0=b'\x00' * 8):
    """A minimal SSE header with one NiNode block and one BSShaderTextureSet block."""
    def sized(name):
        return struct.pack('<I', len(name)) + name

    def export(text):
        return bytes([len(text) + 1]) + text + b'\x00'

    tex = struct.pack('<I', len(textures)) + b''.join(sized(t) for t in textures)
    head = MAGIC + struct.pack('<I', nif.VERSION) + b'\x01' + struct.pack('<I', 12)
    head += struct.pack('<I', 2) + struct.pack('<I', 100)
    head += export(b'a') + export(b'') + export(b'')
    types = [b'NiNode', b'BSShaderTextureSet']
    head += struct.pack('<H', len(types)) + b''.join(sized(t) for t in types)
    head += struct.pack('<HH', 0, 1)
    head += struct.pack('<II', len(block0), len(tex))
    head += struct.pack('<II', 0, 0)        # num strings, max string length
    head += struct.pack('<I', 0)            # num groups
    return head + block0 + tex


class NifTest(unittest.TestCase):
    def test_retarget_changes_length_and_reads_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'a.nif'
            src.write_bytes(make_nif([b'textures\\old.dds', b'textures\\keep_n.dds']))
            self.assertEqual([t for _, _, t in nif.textures(src)],
                             ['textures\\old.dds', 'textures\\keep_n.dds'])
            out = Path(tmp) / 'b.nif'
            changes = nif.write_retarget(src, 'textures\\old.dds', 'textures\\a_much_longer_name.dds', out)
            self.assertEqual(len(changes), 1)
            self.assertEqual([t for _, _, t in nif.textures(out)],
                             ['textures\\a_much_longer_name.dds', 'textures\\keep_n.dds'])
            self.assertNotEqual(src.read_bytes(), out.read_bytes())

    def test_retarget_matches_slashes_and_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'a.nif'
            src.write_bytes(make_nif([b'textures\\old.dds']))
            out = Path(tmp) / 'b.nif'
            nif.write_retarget(src, 'Textures/Old.DDS', 'textures\\new.dds', out)
            self.assertEqual(nif.textures(out)[0][2], 'textures\\new.dds')

    def test_retarget_unknown_path_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'a.nif'
            src.write_bytes(make_nif([b'textures\\old.dds']))
            out = Path(tmp) / 'b.nif'
            with self.assertRaises(nif.NifError):
                nif.write_retarget(src, 'textures\\missing.dds', 'textures\\new.dds', out)
            self.assertFalse(out.exists())

    def test_refuses_to_overwrite_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'a.nif'
            src.write_bytes(make_nif([b'textures\\old.dds']))
            with self.assertRaises(nif.NifError):
                nif.write_retarget(src, 'textures\\old.dds', 'textures\\new.dds', src)


def make_dds(mips=2, fmt=b'DXT1'):
    header = bytearray(128)
    header[0:4] = b'DDS '
    struct.pack_into('<I', header, 4, 124)
    struct.pack_into('<II', header, 12, 8, 8)   # height, width
    struct.pack_into('<I', header, 28, mips)
    struct.pack_into('<I', header, 76, 32)
    header[84:88] = fmt
    sizes = [32, 8][:mips] if fmt == b'DXT1' else []
    return bytes(header) + b'\x11' * sum(sizes)


class DdsTest(unittest.TestCase):
    def test_strip_mips_truncates_payload_and_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'a.dds'
            src.write_bytes(make_dds())
            self.assertEqual(asset.dds(src).mipmaps, 2)
            out = Path(tmp) / 'b.dds'
            result = asset.strip_mips(src, out, 1)
            self.assertEqual((result.width, result.height, result.mipmaps), (8, 8, 1))
            self.assertEqual(len(out.read_bytes()), 128 + 32)

    def test_strip_mips_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'a.dds'
            src.write_bytes(make_dds())
            with self.assertRaises(ValueError):
                asset.strip_mips(src, src, 1)


if __name__ == '__main__':
    unittest.main()


def make_png(w=8, h=8, color=(200, 20, 20)):
    import zlib
    raw = b''.join(b'\x00' + bytes(color) * w for _ in range(h))

    def chunk(t, d):
        c = t + d
        return struct.pack('>I', len(d)) + c + struct.pack('>I', zlib.crc32(c) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


class TexconvTest(unittest.TestCase):
    def test_convert_png_to_bc1(self):
        try:
            asset.texconv()
        except ValueError:
            self.skipTest('Texconv not installed')
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'red.png'
            src.write_bytes(make_png())
            out = Path(tmp) / 'red.dds'
            result = asset.convert_dds(src, out, 'BC1_UNORM', mips=1)
            self.assertEqual((result.width, result.height, result.mipmaps), (8, 8, 1))
            self.assertEqual(out.read_bytes()[:4], b'DDS ')
