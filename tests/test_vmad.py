import struct
import tempfile
import unittest
from pathlib import Path

from ack.plugin import Plugin
from ack.plugin.records import Group, Record
from ack.plugin.vmad import add_quest_log_entries, fix_quest_fragments


def _lstr(text: str) -> bytes:
    raw = text.encode('cp1252')
    return struct.pack('<H', len(raw)) + raw


def _vmad(flag: int = 0) -> bytes:
    vm = struct.pack('<hh', 5, 2)
    vm += struct.pack('<H', 1) + _lstr('QF_X') + b'\x00' + struct.pack('<H', 0)
    vm += b'\x02' + struct.pack('<H', 1) + _lstr('QF_X')
    vm += struct.pack('<II', 10, 0) + bytes([flag]) + _lstr('QF_X') + _lstr('Fragment_0')
    return vm


def _plugin(path: Path, vmad_flag: int) -> None:
    header = Record('TES4', 0, 0, 0, 44, 0, b'')
    header.set('HEDR', struct.pack('<fII', 1.7, 0, 0x800))
    header.set('CNAM', b'artest\x00')
    q = Record('QUST', 0, 0x800, 0, 44, 0, b'')
    q.set('EDID', b'Q\x00')
    q.set('VMAD', _vmad(vmad_flag))
    q.set('INDX', struct.pack('<H', 10) + b'\x00\x00')
    q.set('ANAM', struct.pack('<I', 0))
    Plugin(header, [Group(b'QUST', 0, b'', [q])], path.name).save(path)


class VmadTest(unittest.TestCase):
    def test_fragment_flag_is_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.esp'
            _plugin(path, 0)
            self.assertEqual(fix_quest_fragments(path), 1)
            data = Plugin.load(path).by_edid('Q').get('VMAD').data
            self.assertIn(b'\x00\x00\x00\x00\x01\x04\x00QF_X', data)
            self.assertEqual(fix_quest_fragments(path), 0)  # idempotent

    def test_log_entry_inserted_after_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.esp'
            _plugin(path, 1)
            self.assertEqual(add_quest_log_entries(path, [('Q', 10, 'Start')]), 1)
            sigs = [s.sig for s in Plugin.load(path).by_edid('Q').subrecords]
            self.assertEqual(sigs[:5], ['EDID', 'VMAD', 'INDX', 'QSDT', 'CNAM'])
            self.assertEqual(add_quest_log_entries(path, [('Q', 10, 'Start')]), 0)  # idempotent


if __name__ == '__main__':
    unittest.main()
