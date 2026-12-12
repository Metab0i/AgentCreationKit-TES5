"""Inspect models and textures: DDS header fields, texture paths referenced by a NIF.

    python -m ack asset info meshes/MyMod/thing.nif
    python -m ack asset textures meshes/MyMod/thing.nif

Only reads the files; texture extraction from BSAs is `ack bsa extract`.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path

DDS_MAGIC = b'DDS '
TEXTURE = re.compile(rb'[A-Za-z0-9_\\/.\-]+\.dds', re.IGNORECASE)


@dataclass
class DDS:
    width: int
    height: int
    mipmaps: int
    fourcc: str
    depth: int = 0

    def summary(self) -> str:
        return (f'{self.width}x{self.height}, {self.mipmaps or 1} mip(s), '
                f'{self.fourcc or "uncompressed"}, depth {self.depth}')


def dds(path: str | Path) -> DDS:
    data = Path(path).read_bytes()
    if data[:4] != DDS_MAGIC or len(data) < 128:
        raise ValueError(f'{path}: not a DDS file')
    height, width = struct.unpack_from('<II', data, 12)
    depth, mipmaps = struct.unpack_from('<II', data, 24)
    fourcc = data[84:88].decode('latin1').rstrip('\x00') if data[84:88] != b'\x00\x00\x00\x00' else ''
    return DDS(width, height, mipmaps, fourcc, depth)


def nif_textures(path: str | Path) -> list[str]:
    data = Path(path).read_bytes()
    seen, out = set(), []
    for m in TEXTURE.finditer(data):
        name = m.group(0).decode('cp1252', 'replace').replace('/', '\\')
        if name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


def info(path: str | Path) -> str:
    p = Path(path)
    if p.suffix.lower() == '.dds':
        return f'{p.name}: {dds(p).summary()}'
    if p.suffix.lower() == '.nif':
        textures = nif_textures(p)
        return f'{p.name}: {len(textures)} texture reference(s)' + (
            '\n  ' + '\n  '.join(textures) if textures else '')
    raise ValueError(f'{p.name}: only .dds and .nif are understood')
