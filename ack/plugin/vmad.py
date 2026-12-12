"""Fix the one VMAD fragment byte xEdit cannot address.

Skyrim's Script Fragments entries end with a one-byte flag that the CK writes as 1 for a bound fragment; with 0 the
entry is inert. xEdit exposes that byte as an unnamed `Unknown` element and writing it through the script API
corrupts the neighbouring stage index, so it is patched here, in place, after xEdit saves.
"""
from __future__ import annotations

import struct
from pathlib import Path

from .records import Plugin


def _lstr(b: bytes, i: int) -> tuple[bytes, int]:
    n = struct.unpack_from('<H', b, i)[0]
    return b[i + 2:i + 2 + n], i + 2 + n


def _skip_prop(b: bytes, i: int, obj: int) -> int:
    t = b[i]
    i += 1
    if t == 0:
        return i
    if t == 1:
        return i + (8 if obj == 2 else 4)
    if t == 2:
        return _lstr(b, i)[1]
    if t in (3, 4):
        return i + 4
    if t == 5:
        return i + 1
    if t == 11:
        n = struct.unpack_from('<I', b, i)[0]
        return i + 4 + n * (8 if obj == 2 else 4)
    if t == 12:
        n = struct.unpack_from('<I', b, i)[0]
        i += 4
        for _ in range(n):
            i = _lstr(b, i)[1]
        return i
    if t in (13, 14):
        n = struct.unpack_from('<I', b, i)[0]
        return i + 4 + n * 4
    if t == 15:
        n = struct.unpack_from('<I', b, i)[0]
        return i + 4 + n
    raise ValueError(f'VMAD script property type {t} at {i}')


def _skip_scripts(b: bytes, i: int) -> int:
    count = struct.unpack_from('<H', b, i)[0]
    i += 2
    for _ in range(count):
        _, i = _lstr(b, i)
        i += 1  # status
        props = struct.unpack_from('<H', b, i)[0]
        i += 2
        for _ in range(props):
            _, i = _lstr(b, i)
            i = _skip_prop(b, i, struct.unpack_from('<h', b, 2)[0])
    return i


def fix_quest_fragments(path: str | Path) -> int:
    """Set the bound-fragment flag on every QUST VMAD fragment; returns the number of records changed."""
    plugin = Plugin.load(path)
    changed = 0
    for rec in plugin.records('QUST'):
        sub = rec.get('VMAD')
        if not sub:
            continue
        b = bytearray(sub.data)
        i = _skip_scripts(bytes(b), 4)
        i += 1  # extra bind data version
        count = struct.unpack_from('<H', b, i)[0]
        i += 2
        _, i = _lstr(bytes(b), i)
        touched = False
        for _ in range(count):
            i += 8  # quest stage, log entry
            if b[i] != 1:
                b[i] = 1
                touched = True
            i += 1
            _, i = _lstr(bytes(b), i)
            _, i = _lstr(bytes(b), i)
        if touched:
            rec.set('VMAD', bytes(b))
            changed += 1
    if changed:
        plugin.save(path)
    return changed


def _sub(sig: str, data: bytes):
    from .records import Subrecord
    return Subrecord(sig, data)


def add_quest_log_entries(path: str | Path, entries: list[tuple[str, int, str]]) -> int:
    """Insert a stage log entry (QSDT flags + CNAM text) after the stage's INDX. xEdit cannot add these arrays,
    and a stage fragment binds to its log entry, so this is what makes a CK-style stage fragment complete."""
    if not entries:
        return 0
    plugin = Plugin.load(path)
    changed = 0
    for edid, index, text in entries:
        rec = plugin.by_edid(edid)
        if rec is None or rec.sig != 'QUST':
            continue
        subs = rec.subrecords
        for i, sub in enumerate(subs):
            if sub.sig != 'INDX' or len(sub.data) < 2 or struct.unpack_from('<H', sub.data, 0)[0] != index:
                continue
            if i + 1 < len(subs) and subs[i + 1].sig == 'QSDT':
                break  # already has a log entry
            subs.insert(i + 1, _sub('QSDT', b'\x00'))
            subs.insert(i + 2, _sub('CNAM', text.encode('cp1252', 'replace') + b'\x00'))
            rec.mark_dirty()
            changed += 1
            break
    if changed:
        plugin.save(path)
    return changed
