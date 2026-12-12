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


BLOCK_BYTES = {'DXT1': 8, 'BC1': 8, 'DXT3': 16, 'DXT5': 16, 'BC3': 16, 'ATI2': 16, 'BC5': 16, 'BC5U': 16,
               'BC4': 8, 'BC7': 16, 'BC6H': 16}
DXGI_BLOCK = {70: 8, 71: 8, 72: 8, 73: 16, 74: 16, 75: 16, 76: 16, 77: 16, 78: 16, 79: 16, 80: 8, 81: 8,
              82: 8, 83: 16, 84: 16, 94: 16, 95: 16, 96: 16, 97: 16, 98: 16, 99: 16}


def _dds_layout(data: bytes) -> tuple[int, int, int, int, int]:
    """(width, height, mipmaps, bits_per_pixel_or_0, block_bytes_or_0) from a DDS header."""
    height, width = struct.unpack_from('<II', data, 12)
    mipmaps = struct.unpack_from('<I', data, 28)[0] or 1
    fourcc = data[84:88].decode('latin1').rstrip('\x00')
    bpp = struct.unpack_from('<H', data, 88)[0]
    if fourcc == 'DX10':
        fmt = struct.unpack_from('<I', data, 128)[0]
        block = DXGI_BLOCK.get(fmt, 16)
        return width, height, mipmaps, 0, block
    block = BLOCK_BYTES.get(fourcc.upper(), 0)
    return width, height, mipmaps, 0 if block else bpp, block


def _mip_sizes(width: int, height: int, count: int, bpp: int, block: int) -> list[int]:
    sizes = []
    for level in range(count):
        w, h = max(1, width >> level), max(1, height >> level)
        if block:
            sizes.append(max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block)
        else:
            sizes.append(w * h * max(1, bpp) // 8)
    return sizes


def strip_mips(path: str | Path, out: str | Path, keep: int) -> DDS:
    """Write `out` with the top `keep` mip levels only (uncompressed or BC1/2/3/4/5/6/7)."""
    src, dst = Path(path), Path(out)
    if src.resolve() == dst.resolve():
        raise ValueError('refusing to overwrite the source DDS; pass a different --out')
    data = src.read_bytes()
    parsed = dds(src)
    width, height, mips, bpp, block = _dds_layout(data)
    if not block and not bpp:
        raise ValueError(f'{src.name}: unsupported DDS pixel format')
    keep = max(1, min(keep, mips))
    sizes = _mip_sizes(width, height, mips, bpp, block)
    need = sum(sizes[:keep])
    if len(data) < 128 + need:
        raise ValueError(f'{src.name}: truncated DDS (needs {need} mip bytes, has {len(data) - 128})')
    payload = data[128:128 + need]
    header = bytearray(data[:128])
    struct.pack_into('<I', header, 28, keep if mips > 1 else 0)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(bytes(header) + payload)
    return DDS(parsed.width, parsed.height, keep, parsed.fourcc, parsed.depth)


TEXCONV = ('Texconv.exe', 'Texconvx64.exe', 'texconv.exe')


def texconv(explicit: str | Path | None = None, near: str | Path | None = None) -> Path:
    """Texconv ships with xEdit's Edit Scripts folder; accept any copy next to it or beside the source file."""
    from . import config
    cfg = config.load()
    candidates = [Path(explicit)] if explicit else []
    for base, sub in ((cfg.xedit_exe.parent, 'Edit Scripts'), (cfg.xedit_exe.parent, '')):
        candidates += [base / sub / name for name in TEXCONV]
    if near:
        candidates += [Path(near) / name for name in TEXCONV]
    for p in candidates:
        if p.exists():
            return p
    raise ValueError('Texconv.exe not found next to the xEdit exe (pass --texconv)')


def convert_dds(src: str | Path, out: str | Path, fmt: str = 'BC7_UNORM', mips: int | None = None,
                srgb: bool = False, exe: str | Path | None = None) -> DDS:
    """Encode PNG/TGA/DDS to a DDS with Texconv. `mips` = levels to generate (None keeps Texconv's default)."""
    import shutil
    import subprocess
    src, out = Path(src), Path(out)
    if src.resolve() == out.resolve():
        raise ValueError('refusing to overwrite the source image; pass a different --out')
    tool = texconv(exe, src.parent)
    out.parent.mkdir(parents=True, exist_ok=True)
    args = [str(tool), '-f', fmt, '-y', '-o', str(out.parent)]
    if mips is not None:
        args += ['-m', str(mips)]
    if srgb:
        args.append('-srgb')
    args.append(str(src))
    r = subprocess.run(args, capture_output=True, text=True, errors='replace')
    if r.returncode != 0:
        raise ValueError((r.stdout + r.stderr).strip()[-500:])
    produced = out.parent / (src.stem + '.dds')
    if produced.exists() and produced.resolve() != out.resolve():
        shutil.move(str(produced), str(out))
    if not out.exists():
        raise ValueError(f'Texconv produced no {out.name}')
    return dds(out)
