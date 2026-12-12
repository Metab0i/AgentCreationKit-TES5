"""Exterior world reading (ack.world): VHGT decoding, interpolation, cell lookup, conflicts.

The synthetic plugins mimic the real group nesting: a top-level WRLD group holds one gtype-1 group
per worldspace; a cell's CELL record sits in a cell-children group whose label is its FormID, and its
LAND plus placed references sit in a gtype-9 group with the same label.
"""
import math
import os
import struct
import tempfile
import unittest
from pathlib import Path

from ack import world
from ack.plugin.records import Group, Plugin, Record, Subrecord

DATA = Path(os.environ.get('ACK_GAME_DATA', 'D:/Steam/steamapps/common/Skyrim Special Edition/Data'))
TAMRIEL = 0x0000003C


def _rec(sig, formid, subs, flags=0):
    raw = b''.join(Subrecord(s, d).to_bytes() for s, d in subs)
    return Record(sig, flags, formid, 0, 131, 0, raw)


def _cell(formid, edid, gx, gy):
    return _rec('CELL', formid, [('EDID', edid.encode() + b'\0'),
                                 ('XCLC', struct.pack('<iiI', gx, gy, 0))])


def _refr(formid, edid, x, y, z, base=0x0000003B):
    return _rec('REFR', formid, [('EDID', edid.encode() + b'\0'),
                                 ('NAME', struct.pack('<I', base)),
                                 ('DATA', struct.pack('<6f', x, y, z, 0, 0, 0))])


def _vhgt(base=2.0, deltas=None):
    """VHGT payload: a float base plus 33x33 signed byte deltas."""
    values = [0] * (33 * 33)
    for (y, x), delta in (deltas or {}).items():
        values[y * 33 + x] = delta
    return struct.pack('<f', base) + struct.pack('<1089b', *values)


def _land(formid, vhgt):
    return _rec('LAND', formid, [('DATA', struct.pack('<I', 0)), ('VHGT', vhgt)])


def _plugin(cells, masters=('Skyrim.esm',), name='World.esp', ws_edid='Tamriel'):
    """cells: (CELL record, LAND record or None, [REFR records]) for one worldspace."""
    subs = [Subrecord('HEDR', struct.pack('<fII', 1.0, 1, 0x801))]
    for master in masters:
        subs += [Subrecord('MAST', master.encode() + b'\0'), Subrecord('DATA', bytes(8))]
    header = _rec('TES4', 0, [(s.sig, s.data) for s in subs])
    children = []
    for cell, land, refs in cells:
        # a real exterior cell lives in a gtype-4 block and a gtype-5 sub-block
        cell_group = Group(struct.pack('<I', cell.formid), 5, bytes(8), [cell])
        children.append(Group(struct.pack('<I', 0), 4, bytes(8), [cell_group]))
        if land is not None or refs:
            contents = ([land] if land is not None else []) + list(refs)
            children.append(Group(struct.pack('<I', cell.formid), 9, bytes(8), contents))
    ws_record = _rec('WRLD', TAMRIEL, [('EDID', ws_edid.encode() + b'\0')])
    ws_group = Group(struct.pack('<I', TAMRIEL), 1, bytes(8), [ws_record, *children])
    return Plugin(header, [Group(b'WRLD', 0, bytes(8), [ws_group])], name)


class Terrain(unittest.TestCase):
    def test_vhgt_decode_accumulates_first_column_across_rows(self):
        plugin = _plugin([(_cell(0x01000000, 'TestCell', 0, 0),
                           _land(0x01000001, _vhgt(2.0, {(0, 0): 1, (0, 1): 2, (1, 0): 3})), [])])
        matrix = world.land_heights(plugin, 'Tamriel', 0, 0)
        self.assertEqual((len(matrix), len(matrix[0])), (33, 33))
        # base 2.0 * 8 = 16; row 0: +8 then +16; row 1's first column keeps accumulating from the
        # base (16 + 8 + 24 = 48), and the row extends from there.
        self.assertEqual((matrix[0][0], matrix[0][1], matrix[0][32]), (24.0, 40.0, 40.0))
        self.assertEqual((matrix[1][0], matrix[1][1], matrix[32][32]), (48.0, 48.0, 48.0))

    def test_bilinear_height_at_and_clamping(self):
        matrix = [[float(10 + y + x) for x in range(33)] for y in range(33)]
        self.assertAlmostEqual(world.height_at(matrix, 0, 0), 10.0)
        self.assertAlmostEqual(world.height_at(matrix, 128, 0), 11.0)
        self.assertAlmostEqual(world.height_at(matrix, 64, 0), 10.5)     # halfway between vertices
        self.assertAlmostEqual(world.height_at(matrix, 64, 64), 11.0)    # both axes halfway
        self.assertAlmostEqual(world.height_at(matrix, 99999, -5), 42.0)  # x clamped to vertex 32, y to 0
        self.assertIsNone(world.height_at(None, 0, 0))

    def test_negative_grid_cell_and_land(self):
        plugin = _plugin([
            (_cell(0x01000000, 'Origin', 0, 0), _land(0x01000001, _vhgt(1.0, {(0, 0): 1})), []),
            (_cell(0x01000002, 'SouthWest', -1, -2), _land(0x01000003, _vhgt(4.0, {(0, 0): 1})), []),
        ])
        cell = world.cell_at(plugin, 'Tamriel', -1000.0, -5000.0)
        self.assertEqual((cell['grid_x'], cell['grid_y']), (-1, -2))
        self.assertEqual(cell['formid'], 0x01000002)
        self.assertEqual(cell['editor_id'], 'SouthWest')
        matrix = world.land_heights(plugin, 'Tamriel', -1, -2)
        # base 4.0 * 8 = 32, one +8 delta
        self.assertEqual(matrix[0][0], 40.0)
        self.assertIsNone(world.land_heights(plugin, 'Tamriel', 99, 99))

    def test_unknown_worldspace_is_none(self):
        plugin = _plugin([(_cell(0x01000000, 'X', 0, 0), None, [])])
        self.assertIsNone(world.cell_at(plugin, 'Nowhere', 0, 0))
        self.assertIsNone(world.land_heights(plugin, 'Nowhere', 0, 0))


class Conflicts(unittest.TestCase):
    def build(self):
        a = _plugin([(_cell(0x01000000, 'AreaCell', 0, 0), None,
                      [_refr(0x01000001, 'RefInside', 100, 100, -5),
                       _refr(0x01000002, 'RefFar', 3000, 3000, -5)])],
                    name='Area.esp')
        b = _plugin([(_cell(0x01000000, 'AreaCell', 0, 0), None,
                      [_refr(0x02000001, 'RefOverrideArea', 200, 200, -6)])],
                    masters=('Skyrim.esm', 'Area.esp'), name='Patch.esp')
        return a, b

    def test_separates_cell_overrides_from_references(self):
        a, b = self.build()
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for plugin in (a, b):
                path = Path(tmp) / plugin.name
                plugin.save(path)
                paths.append(path)
            result = world.conflicts(paths, 'Tamriel', 0, 0, 100, 100, 500)
        self.assertTrue(result['complete'])
        self.assertEqual(result['errors'], [])
        self.assertEqual(sorted(h['plugin'] for h in result['cell_override']), ['Area.esp', 'Patch.esp'])
        refs = {h['editor_id']: h for h in result['reference']}
        self.assertEqual(set(refs), {'RefInside', 'RefOverrideArea'})
        self.assertAlmostEqual(refs['RefInside']['distance'], 0.0)
        self.assertAlmostEqual(refs['RefOverrideArea']['distance'], math.hypot(100, 100))
        self.assertEqual(refs['RefInside']['position'], [100.0, 100.0, -5.0])
        self.assertEqual(refs['RefInside']['base'], 0x0000003B)

    def test_unreadable_plugin_marks_the_report_incomplete(self):
        a, _ = self.build()
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / 'Area.esp'
            a.save(good)
            bad = Path(tmp) / 'Broken.esp'
            bad.write_bytes(b'this is not a plugin')
            result = world.conflicts([good, bad], 'Tamriel', 0, 0, 100, 100, 500)
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'][0]['plugin'], bad.name)
        self.assertEqual(len(result['cell_override']), 1)
        self.assertEqual(len(result['reference']), 1)


class InstalledGame(unittest.TestCase):
    def test_decoded_height_at_a_known_cell_is_plausible(self):
        path = DATA / 'Skyrim.esm'
        if not path.exists():
            self.skipTest(f'no Skyrim.esm in {DATA} (set ACK_GAME_DATA)')
        plugin = Plugin.load(path)
        cell = world.cell_at(plugin, 'Tamriel', 2048.0, 2048.0)
        self.assertIsNotNone(cell)
        self.assertEqual((cell['grid_x'], cell['grid_y']), (0, 0))
        matrix = world.land_heights(plugin, 'Tamriel', 0, 0)
        self.assertIsNotNone(matrix)
        height = world.height_at(matrix, 2048.0, 2048.0)
        print(f'\nTamriel 0,0 = {cell["editor_id"]} ({cell["formid"]:08X}): '
              f'decoded centre height {height:.1f} (min {min(map(min, matrix)):.1f}, '
              f'max {max(map(max, matrix)):.1f})')

        # Plausible: this is the Bleakwind Basin, in the Whiterun tundra. The references placed in
        # that cell (read from the same plugin) stand between about -6,100 and -5,600, so the ground
        # they stand on must be near that band; the decoded cell stays inside -7,000..-5,000 with a
        # few hundred units of relief. (It also lies inside Skyrim's world Z span, roughly
        # -20,000..20,000, which any exterior terrain must satisfy.)
        self.assertGreaterEqual(min(map(min, matrix)), -7000.0)
        self.assertLessEqual(max(map(max, matrix)), -5000.0)
        self.assertGreaterEqual(height, -7000.0)
        self.assertLessEqual(height, -5000.0)


if __name__ == '__main__':
    unittest.main()
