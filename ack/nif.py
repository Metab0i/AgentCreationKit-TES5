"""Read and edit Skyrim NIF texture slots.

Skyrim (and Skyrim SE) store texture paths inline in `BSShaderTextureSet` blocks: a count followed by
length-prefixed strings. Rewriting a path there changes that block's size; the header's per-block size array is
updated, every later block keeps its size and simply moves, so references (indices) stay valid.

    python -m ack asset nif-textures meshes/foo.nif
    python -m ack asset nif-retarget meshes/foo.nif --from textures\\old.dds --to textures\\new.dds --out out.nif
"""
from __future__ import annotations

import struct
from pathlib import Path

MAGIC = b'Gamebryo File Format'
VERSION = 0x14020007          # 20.2.0.7, Skyrim LE and SSE
SIZE_ARRAY_SINCE = 0x14020005  # block sizes were added in 20.2.0.5


class NifError(Exception):
    pass


def _u32(d: bytes, o: int) -> int:
    return struct.unpack_from('<I', d, o)[0]


def _sized(d: bytes, o: int) -> tuple[bytes, int]:
    n = _u32(d, o)
    return d[o + 4:o + 4 + n], o + 4 + n


def _export(d: bytes, o: int) -> tuple[bytes, int]:
    n = d[o]
    return d[o + 1:o + 1 + n].rstrip(b'\0'), o + 1 + n


class Header:
    """Parsed header: every offset needed to rewrite a texture block and the size array."""

    def __init__(self, data: bytes):
        if not data.startswith(MAGIC):
            raise NifError('not a NIF (missing Gamebryo header)')
        i = data.index(b'\n', 20) + 1
        self.version = _u32(data, i)
        if self.version != VERSION:
            raise NifError(f'unsupported NIF version {self.version:#010x} (only 20.2.0.7 is understood)')
        i += 4
        self.endian = data[i]
        if self.endian != 1:
            raise NifError('big-endian NIFs are not supported')
        i += 1
        self.user_version = _u32(data, i)
        i += 4
        self.num_blocks = _u32(data, i)
        i += 4
        self.bs_version = _u32(data, i)
        i += 4
        if self.bs_version >= 170:
            raise NifError('Starfield (BS version 170+) NIFs are not supported')
        self.author, i = _export(data, i)
        self.process_script, i = _export(data, i)
        self.export_script, i = _export(data, i)
        if 103 <= self.bs_version < 170:
            self.max_filepath, i = _export(data, i)
        else:
            self.max_filepath = b''
        if self.bs_version > 130:
            i += 4
        ntypes = struct.unpack_from('<H', data, i)[0]
        i += 2
        self.types = []
        for _ in range(ntypes):
            name, i = _sized(data, i)
            self.types.append(name.decode('cp1252', 'replace'))
        self.type_indices = list(struct.unpack_from(f'<{self.num_blocks}H', data, i))
        i += 2 * self.num_blocks
        if self.version < SIZE_ARRAY_SINCE:
            raise NifError('NIF predates block sizes; unsupported')
        self.sizes_offset = i
        self.sizes = list(struct.unpack_from(f'<{self.num_blocks}I', data, i))
        i += 4 * self.num_blocks
        nstrings = _u32(data, i)
        i += 4
        self.max_string_len = _u32(data, i)
        i += 4
        self.strings = []
        for _ in range(nstrings):
            s, i = _sized(data, i)
            self.strings.append(s)
        ngroups = _u32(data, i)
        i += 4 + 4 * ngroups
        self.blocks_offset = i
        self.block_offsets = []
        off = i
        for size in self.sizes:
            self.block_offsets.append(off)
            off += size
        self.footer_offset = off

    def type_of(self, block: int) -> str:
        return self.types[self.type_indices[block] & 0x7FFF]


def load(path: str | Path) -> tuple[bytes, Header]:
    data = Path(path).read_bytes()
    return data, Header(data)


def texture_sets(data: bytes, hdr: Header) -> list[tuple[int, list[bytes]]]:
    """(block index, texture paths) for every BSShaderTextureSet in the file."""
    out = []
    for block, off in enumerate(hdr.block_offsets):
        if hdr.type_of(block) != 'BSShaderTextureSet':
            continue
        count = _u32(data, off)
        p = off + 4
        textures = []
        for _ in range(count):
            s, p = _sized(data, p)
            textures.append(s)
        out.append((block, textures))
    return out


def texture_set_block(data: bytes, hdr: Header, block: int) -> tuple[int, list[bytes]]:
    off = hdr.block_offsets[block]
    count = _u32(data, off)
    p = off + 4
    textures = []
    for _ in range(count):
        s, p = _sized(data, p)
        textures.append(s)
    return off, textures


def _encode_set(textures: list[bytes]) -> bytes:
    return struct.pack('<I', len(textures)) + b''.join(struct.pack('<I', len(t)) + t for t in textures)


def _norm(path: bytes | str) -> str:
    if isinstance(path, bytes):
        path = path.decode('cp1252', 'replace')
    return path.replace('/', '\\').lower()


def retarget(path: str | Path, old: str, new: str) -> tuple[bytes, list[str]]:
    """Return file bytes with every texture slot equal to `old` (case/slash-insensitive) set to `new`.

    Raises NifError when nothing matched, so a typo never writes an unchanged file.
    """
    data, hdr = load(path)
    want, replacement = _norm(old), new.replace('/', '\\').encode('cp1252')
    changes = []
    blocks = {}
    for block, textures in texture_sets(data, hdr):
        if any(_norm(t) == want for t in textures):
            updated = [replacement if _norm(t) == want else t for t in textures]
            blocks[block] = _encode_set(updated)
            changes += [f'block {block}: {t.decode("cp1252", "replace")} -> {new}'
                        for t in textures if _norm(t) == want]
    if not blocks:
        raise NifError(f'no texture slot matches {old!r}; run `ack asset nif-textures` for the exact paths')
    sizes = list(hdr.sizes)
    for block, body in blocks.items():
        sizes[block] = len(body)
    out = bytearray(data[:hdr.sizes_offset])
    out += struct.pack(f'<{len(sizes)}I', *sizes)
    out += data[hdr.sizes_offset + 4 * len(sizes):hdr.blocks_offset]
    for block in range(hdr.num_blocks):
        body = blocks.get(block)
        if body is not None:
            out += body
        else:
            off = hdr.block_offsets[block]
            out += data[off:off + hdr.sizes[block]]
    out += data[hdr.footer_offset:]
    return bytes(out), changes


def write_retarget(path: str | Path, old: str, new: str, out: str | Path) -> list[str]:
    """Retarget and write `out`; never overwrites the input file."""
    src, dst = Path(path), Path(out)
    if src.resolve() == dst.resolve():
        raise NifError('refusing to overwrite the source NIF; pass a different --out')
    data, changes = retarget(src, old, new)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    return changes


def textures(path: str | Path) -> list[tuple[int, int, str]]:
    """(block, slot, path) for every texture slot."""
    data, hdr = load(path)
    out = []
    for block, items in texture_sets(data, hdr):
        for slot, name in enumerate(items):
            out.append((block, slot, name.decode('cp1252', 'replace')))
    return out
