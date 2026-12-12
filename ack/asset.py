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


# --- plugin-aware model discovery ----------------------------------------

def _as_plugin(item):
    from .plugin.records import Plugin
    return item if isinstance(item, Plugin) else Plugin.load(Path(item))


def search_models(pattern: str, plugins, types=('STAT', 'MSTT'), unique: bool = True) -> list[dict]:
    """Model-bearing records in `plugins`, filtered by `pattern`.

    A record matches when the case-insensitive pattern is contained in its editor ID or its MODL
    path (an empty pattern matches all). Records without MODL are skipped, as are signatures outside
    `types` (STAT and MSTT by default: the static objects that place a mesh in a cell).

    `plugins` may hold loaded `ack.plugin.records.Plugin` objects or file paths; each is streamed one
    at a time. Records are identified across plugins by (owning file, object ID), so an override in a
    later plugin is the same object as the master's record. `winning` marks the last occurrence in
    load order; with `unique` only those winners are returned, otherwise every occurrence is, with
    its flag.
    """
    wanted = (pattern or '').lower()
    signatures = set(types)
    entries: list[tuple[tuple[str, int], dict]] = []
    for item in plugins:
        plugin = _as_plugin(item)
        for rec in plugin.records():
            if rec.sig not in signatures:
                continue
            modl = rec.get('MODL')
            if modl is None:
                continue
            model = modl.zstring
            edid = rec.edid
            if wanted and wanted not in edid.lower() and wanted not in model.lower():
                continue
            ident = (plugin.owner_of(rec.formid).lower(), rec.formid & 0xFFFFFF)
            entries.append((ident, {'editor_id': edid, 'form_id': rec.formid,
                                    'plugin': plugin.name, 'model': model, 'winning': False}))
    last: dict[tuple[str, int], int] = {}
    for index, (ident, _) in enumerate(entries):
        last[ident] = index
    for index, (ident, entry) in enumerate(entries):
        entry['winning'] = last[ident] == index
    return [entry for _, entry in entries if entry['winning'] or not unique]


_NIF_SPHERE_TYPES = {'BSTriShape', 'BSSubIndexTriShape', 'BSLODTriShape', 'BSDynamicTriShape'}


def _reason(reasons: list[str] | None, text: str) -> None:
    if reasons is not None:
        reasons.append(text)


def _objectnet_end(data: bytes, off: int, size: int) -> int:
    """Offset just past NiObjectNET (name index, extra-data refs, controller) for a block."""
    import struct as _struct
    pos = off
    pos += 4                                          # name: string-table index
    extras, = _struct.unpack_from('<I', data, pos)
    pos += 4 + 4 * extras
    pos += 4                                          # controller ref
    if pos > off + size:
        raise ValueError('NiObjectNET overruns the block')
    return pos


def _bstri_shape_bounds(data: bytes, off: int, size: int):
    """(center, radius) from a BSTriShape-family block's bounding sphere."""
    import struct as _struct
    pos = _objectnet_end(data, off, size)
    # NiAVObject: flags, translation, rotation (matrix33), scale, collision object ref
    pos += 4 + 12 + 36 + 4 + 4
    if pos + 16 > off + size:
        raise ValueError('block is too small for a bounding sphere')
    cx, cy, cz, radius = _struct.unpack_from('<4f', data, pos)
    values = (cx, cy, cz, radius)
    for value in values:
        if value != value or value in (float('inf'), float('-inf')):
            raise ValueError('non-finite bounding sphere')
    if radius < 0:
        raise ValueError('negative bounding sphere radius')
    return (cx, cy, cz), radius


def _nitrishape_data_points(data: bytes, off: int, size: int):
    """Vertex positions from an NiTriShapeData block, or None when it has no plain float vertices."""
    import struct as _struct
    if size < 9:
        return None
    count, = _struct.unpack_from('<H', data, off + 4)
    compress = data[off + 7]
    has_vertices = data[off + 8]
    if not count or not has_vertices or compress:
        return None
    start = off + 9
    if start + 12 * count > off + size:
        raise ValueError('vertex array overruns the block')
    return _struct.unpack_from(f'<{3 * count}f', data, start)


def nif_bounds(source, reason: list[str] | None = None) -> dict | None:
    """Bounding box and radius of a NIF's geometry, or None (with the reason appended to `reason`).

    Reads the NIF header and the bounds the file already stores: the bounding sphere of every
    BSTriShape-family block (Skyrim SE's native shapes) and the vertex positions of NiTriShapeData
    blocks (used by LE-era meshes). Node and block transforms are not composed, so bounds are in the
    file's local space; that is what a placement check needs and keeps the parse bounded.

    `source` is a path or the file's bytes. Malformed or unsupported files never raise: the function
    returns None and explains itself through the optional `reason` list.
    """
    import math as _math
    from . import nif as nif_mod

    try:
        data = bytes(source) if isinstance(source, (bytes, bytearray)) else Path(source).read_bytes()
    except OSError as exc:
        _reason(reason, f'cannot read the NIF: {exc}')
        return None
    try:
        header = nif_mod.Header(data)
    except Exception as exc:                          # noqa: BLE001 - any bad header is a report
        _reason(reason, f'not a readable NIF: {exc}')
        return None

    low = [float('inf')] * 3
    high = [float('-inf')] * 3
    found = False
    for block in range(header.num_blocks):
        off, size = header.block_offsets[block], header.sizes[block]
        if off + size > len(data):
            _reason(reason, f'block {block} overruns the file')
            return None
        try:
            kind = header.type_of(block)
            if kind in _NIF_SPHERE_TYPES:
                center, radius = _bstri_shape_bounds(data, off, size)
                for axis in range(3):
                    low[axis] = min(low[axis], center[axis] - radius)
                    high[axis] = max(high[axis], center[axis] + radius)
                found = True
            elif kind == 'NiTriShapeData':
                points = _nitrishape_data_points(data, off, size)
                if points is None:
                    continue
                for i in range(0, len(points), 3):
                    for axis in range(3):
                        low[axis] = min(low[axis], points[i + axis])
                        high[axis] = max(high[axis], points[i + axis])
                found = True
        except Exception as exc:                      # noqa: BLE001 - malformed meshes are a report
            _reason(reason, f'block {block}: {type(exc).__name__}: {exc}')
            return None

    if not found:
        _reason(reason, 'no readable geometry bounds (no BSTriShape sphere or NiTriShapeData vertices)')
        return None
    radius = 0.5 * _math.dist(low, high)
    return {'min': [float(v) for v in low], 'max': [float(v) for v in high], 'radius': float(radius)}


def _model_origin(model: str, data_dir, notes: list[str]):
    """(origin, extracted path or None, bounds or None) for a MODL path: loose file, BSA, or missing."""
    import tempfile
    from . import bsa

    rel = model.replace('/', '\\').lstrip('\\')
    data_dir = Path(data_dir)
    candidates = [rel]
    if not rel.lower().startswith('meshes\\'):
        # MODL paths are often relative to Data\Meshes even though the archive/file path includes it
        candidates.append('meshes\\' + rel)
    for candidate in candidates:
        loose = data_dir / Path(candidate.replace('\\', '/'))
        if loose.is_file():
            return {'type': 'loose', 'path': str(loose)}, loose, None

    for archive in sorted(data_dir.glob('*.bsa')) + sorted(data_dir.glob('*.ba2')):
        match = None
        for candidate in candidates:
            try:
                names = bsa.list_files(archive, contains=candidate)
            except Exception as exc:                  # noqa: BLE001 - no BSArch, a broken archive
                notes.append(f'{archive.name}: {exc}')
                names = []
            match = next((n for n in names if n.replace('/', '\\').lower() == candidate.lower()), None)
            if match is not None:
                break
        if match is None:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            try:
                written = bsa.extract(archive, tmp, names=[match])
            except Exception as exc:                  # noqa: BLE001
                notes.append(f'{archive.name}: {exc}')
                continue
            if not written:
                notes.append(f'{archive.name}: {match} listed but not extracted')
                continue
            reasons: list[str] = []
            bounds = nif_bounds(written[0], reasons)
            notes.extend(reasons)
            return {'type': 'bsa', 'archive': str(archive), 'member': match}, None, bounds
    return None, None, None


def inspect_model(editor_id: str, plugins, data_dir) -> dict:
    """Everything known about one model record: the winning record, where its mesh lives, and bounds.

    Looks the editor ID up through `search_models` (exact matches first), then resolves the MODL path
    against loose files in `data_dir` and its BSA/BA2 archives. `missing_mesh` is True when neither
    holds the file; `bounds` is None then or when the mesh has no readable geometry bounds, and
    `notes` says why.
    """
    matches = search_models(editor_id, plugins, unique=True)
    if not matches:
        return {'editor_id': editor_id, 'error': f'no STAT/MSTT model record named {editor_id!r}'}
    exact = [m for m in matches if m['editor_id'].lower() == editor_id.lower()]
    result = dict(exact[0] if exact else matches[0])
    notes: list[str] = []
    origin, path, bounds = _model_origin(result['model'], data_dir, notes)
    if path is not None:
        bounds = nif_bounds(path, notes)
    result['origin'] = origin
    result['missing_mesh'] = origin is None
    result['bounds'] = bounds
    result['notes'] = notes
    return result
