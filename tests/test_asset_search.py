"""Plugin-aware model discovery (search_models, nif_bounds, inspect_model) on synthetic plugins."""
import struct
import tempfile
import unittest
from pathlib import Path

from ack import asset, nif
from ack.plugin.records import Group, Plugin, Record, Subrecord


def _rec(sig, formid, subs, flags=0):
    raw = b''.join(Subrecord(s, d).to_bytes() for s, d in subs)
    return Record(sig, flags, formid, 0, 131, 0, raw)


def _plugin(masters, records, name='Test.esp'):
    subs = [Subrecord('HEDR', struct.pack('<fII', 1.0, len(records), 0x801))]
    for master in masters:
        subs += [Subrecord('MAST', master.encode() + b'\0'), Subrecord('DATA', bytes(8))]
    header = _rec('TES4', 0, [(s.sig, s.data) for s in subs])
    groups: dict[str, list] = {}
    for rec in records:
        groups.setdefault(rec.sig, []).append(rec)
    return Plugin(header, [Group(sig.encode('latin1'), 0, bytes(8), rs) for sig, rs in groups.items()], name)


def model_plugin(name='Models.esp'):
    stat = _rec('STAT', 0x01000801, [('EDID', b'TreePine01\0'),
                                     ('MODL', b'meshes\\landscape\\trees\\treepine.nif\0')])
    no_model = _rec('STAT', 0x01000802, [('EDID', b'NoMesh\0')])
    mover = _rec('MSTT', 0x01000803, [('EDID', b'BoatMover\0'), ('MODL', b'meshes\\boats\\boat.nif\0')])
    weapon = _rec('WEAP', 0x01000804, [('EDID', b'NotAStatic\0'), ('MODL', b'meshes\\w\\sword.nif\0')])
    return _plugin(['Skyrim.esm'], [stat, no_model, mover, weapon], name)


def override_plugin():
    # the same STAT as Models.esp, reached through that master (index 1 in this plugin)
    stat = _rec('STAT', 0x01000801, [('EDID', b'TreePine01\0'),
                                     ('MODL', b'meshes\\landscape\\trees\\treepine_big.nif\0')])
    return _plugin(['Skyrim.esm', 'Models.esp'], [stat], 'Override.esp')


def _export(text: bytes) -> bytes:
    return bytes([len(text)]) + text


def synthetic_nif(center=(10.0, 20.0, 30.0), radius=5.0) -> bytes:
    """A minimal NIF with one BSTriShape block whose bounding sphere is all the geometry needs."""
    body = struct.pack('<I', 0)                     # name: string-table index
    body += struct.pack('<I', 0)                    # extra data count
    body += struct.pack('<I', 0xFFFFFFFF)           # controller
    body += struct.pack('<I', 0)                    # flags
    body += struct.pack('<3f', 0, 0, 0)             # translation
    body += struct.pack('<9f', 1, 0, 0, 0, 1, 0, 0, 0, 1)   # rotation
    body += struct.pack('<f', 1.0)                  # scale
    body += struct.pack('<I', 0xFFFFFFFF)           # collision object
    body += struct.pack('<4f', *center, radius)     # bounding sphere
    body += struct.pack('<3I', 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)  # skin, shader, alpha

    head = nif.MAGIC + b', Version 20.2.0.7\n'
    head += struct.pack('<I', nif.VERSION)
    head += b'\x01'                                 # little endian
    head += struct.pack('<I', 0)                    # user version
    head += struct.pack('<I', 1)                    # block count
    head += struct.pack('<I', 100)                  # BS version
    head += _export(b'')                            # author
    head += _export(b'')                            # process script
    head += _export(b'')                            # export script
    head += struct.pack('<H', 1)                    # one block type
    head += struct.pack('<I', len(b'BSTriShape')) + b'BSTriShape'
    head += struct.pack('<H', 0)                    # block 0 type index
    head += struct.pack('<I', len(body))            # block 0 size
    head += struct.pack('<I', 0)                    # string count
    head += struct.pack('<I', 0)                    # max string length
    head += struct.pack('<I', 0)                    # group count
    return head + body


class SearchModels(unittest.TestCase):
    def test_filters_by_type_and_requires_modl(self):
        found = asset.search_models('', [model_plugin()])
        self.assertEqual([f['editor_id'] for f in found], ['TreePine01', 'BoatMover'])
        self.assertTrue(all(f['winning'] for f in found))

    def test_pattern_matches_editor_id_or_model(self):
        plugin = model_plugin()
        self.assertEqual([f['editor_id'] for f in asset.search_models('treepine', [plugin])], ['TreePine01'])
        self.assertEqual([f['editor_id'] for f in asset.search_models('BOATS', [plugin])], ['BoatMover'])
        self.assertEqual(asset.search_models('nothing-here', [plugin]), [])

    def test_override_wins_and_other_occurrences_are_kept_when_asked(self):
        plugins = [model_plugin(), override_plugin()]
        winners = asset.search_models('treepine', plugins)
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0]['plugin'], 'Override.esp')
        self.assertTrue(winners[0]['winning'])
        self.assertTrue(winners[0]['model'].endswith('treepine_big.nif'))

        every = asset.search_models('treepine', plugins, unique=False)
        self.assertEqual([(e['plugin'], e['winning']) for e in every],
                         [('Models.esp', False), ('Override.esp', True)])

    def test_accepts_paths_as_well_as_plugins(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'Models.esp'
            model_plugin().save(path)
            found = asset.search_models('boat', [path])
            self.assertEqual(found[0]['form_id'], 0x01000803)


class NifBounds(unittest.TestCase):
    def test_bstri_shape_sphere_gives_box_and_radius(self):
        bounds = asset.nif_bounds(synthetic_nif())
        self.assertIsNotNone(bounds)
        for got, want in zip(bounds['min'], [5, 15, 25]):
            self.assertAlmostEqual(got, want)
        for got, want in zip(bounds['max'], [15, 25, 35]):
            self.assertAlmostEqual(got, want)
        self.assertAlmostEqual(bounds['radius'], 5 * 3 ** 0.5)

    def test_malformed_data_returns_none_with_a_reason(self):
        reasons: list[str] = []
        self.assertIsNone(asset.nif_bounds(b'not a nif at all', reasons))
        self.assertTrue(reasons and 'NIF' in reasons[0])
        self.assertIsNone(asset.nif_bounds(b'Gamebryo File Format\n', reasons))
        self.assertGreaterEqual(len(reasons), 2)

    def test_bytes_and_path_agree(self):
        data = synthetic_nif()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'thing.nif'
            path.write_bytes(data)
            self.assertEqual(asset.nif_bounds(path), asset.nif_bounds(data))


class InspectModel(unittest.TestCase):
    def test_loose_mesh_origin_and_bounds(self):
        plugin = model_plugin()
        with tempfile.TemporaryDirectory() as tmp:
            mesh = Path(tmp) / 'meshes' / 'landscape' / 'trees' / 'treepine.nif'
            mesh.parent.mkdir(parents=True)
            mesh.write_bytes(synthetic_nif((1, 2, 3), 2))
            result = asset.inspect_model('TreePine01', [plugin], tmp)
        self.assertFalse(result['missing_mesh'])
        self.assertEqual(result['origin'], {'type': 'loose', 'path': str(mesh)})
        self.assertEqual(result['form_id'], 0x01000801)
        self.assertAlmostEqual(result['bounds']['radius'], 2 * 3 ** 0.5)

    def test_missing_mesh_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = asset.inspect_model('BoatMover', [model_plugin()], tmp)
        self.assertTrue(result['missing_mesh'])
        self.assertIsNone(result['origin'])
        self.assertIsNone(result['bounds'])

    def test_unknown_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = asset.inspect_model('NoSuchThing', [model_plugin()], tmp)
        self.assertIn('error', result)


if __name__ == '__main__':
    unittest.main()
