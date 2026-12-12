"""Read a worldspace's exterior cells, terrain heights and placement conflicts.

Everything here is a pure function over an already loaded `ack.plugin.records.Plugin` (or, for
`conflicts`, over plugin files it loads one at a time). No state is kept between calls.

Coordinates: an exterior cell is 4096 game units square and its grid coordinates name it, so world
``(x, y)`` belongs to grid ``(floor(x / 4096), floor(y / 4096))`` and the local position inside the
cell is ``(x % 4096, y % 4096)``. That also holds for negative coordinates (cell ``-1, -2`` covers
``x`` in ``[-4096, 0)`` and ``y`` in ``[-8192, -4096)``).

Terrain: the LAND record's VHGT is a 33x33 vertex height map (128 units between vertices). The
decode used here is the one that agrees with placed references in the installed game:

    base = float offset stored first, times 8
    for each row y:
        running += 8 * delta[y][0]        # first column keeps accumulating down the rows
        height[y][0] = running
        row = running
        for each x in 1..32:
            row += 8 * delta[y][x]
            height[y][x] = row

Each row therefore starts from the running "base" height of its first vertex (the previous row's
first height), and the rest of the row accumulates from it. A global accumulate, or resetting every
row to the stored offset, does not match the game: comparing against 3,005 placed references sampled
across Skyrim.esm (references whose cell has a LAND and whose XCLC cell matches their position), this
decode has a median error of 26 units, while global accumulation is off by a median of about 610,000
units and a per-row reset by about 25,700. The stored float is a height in units of 8 as well
(offset -742 in cell 0x99A2 means -5,936, matching the references at about -6,000).

"""
from __future__ import annotations

import math
import struct
from pathlib import Path

from .plugin.records import Group, Plugin, Record

CELL_SIZE = 4096.0
CELL_VERTICES = 33
VERTEX_SPACING = CELL_SIZE / (CELL_VERTICES - 1)     # 128 units
_REFS = ('REFR', 'ACHR')


# --- traversal ------------------------------------------------------------

def _iter_records(node):
    """Every record under `node`, depth first, without building a list."""
    for child in node.children:
        if isinstance(child, Group):
            yield from _iter_records(child)
        else:
            yield child


def _iter_exterior_cells(node):
    """CELL records that sit inside an exterior cell block (gtype 4) and its sub-block (gtype 5).

    The worldspace group also holds one CELL record directly (the worldspace's own cell, which can
    carry an XCLC of 0,0 without being grid 0,0). Only cells under a block group are real cells.
    """
    def walk(current, in_block):
        for child in current.children:
            if isinstance(child, Group):
                yield from walk(child, in_block or child.gtype == 4)
            elif child.sig == 'CELL' and in_block:
                yield child
    yield from walk(node, False)


def _iter_groups(node):
    """Every Group under `node`, depth first."""
    for child in node.children:
        if isinstance(child, Group):
            yield child
            yield from _iter_groups(child)


def _grid_of(cell: Record):
    xclc = cell.get('XCLC')
    if xclc is None or len(xclc.data) < 8:
        return None
    return struct.unpack_from('<ii', xclc.data, 0)


def resolve_worldspace(plugin: Plugin, worldspace) -> int | None:
    """FormID of a WRLD record by editor ID (case-insensitive) or by FormID.

    A string that looks like a hex FormID is accepted too; a numeric editor ID is still looked up
    first, because editor IDs may be numeric.
    """
    if isinstance(worldspace, int):
        return worldspace
    wanted = str(worldspace)
    for rec in plugin.records('WRLD'):
        if rec.edid.lower() == wanted.lower():
            return rec.formid
    try:
        return int(wanted, 16)
    except ValueError:
        return None


def _worldspace_group(plugin: Plugin, formid: int) -> Group | None:
    root = plugin.top_group('WRLD')
    if root is None:
        return None
    for child in root.children:
        if isinstance(child, Group) and child.gtype == 1 and \
                int.from_bytes(child.label, 'little') == formid:
            return child
    return None


def _cell(plugin: Plugin, worldspace, grid_x: int, grid_y: int):
    """(worldspace FormID, CELL record) for a grid, or (formid, None)."""
    fid = resolve_worldspace(plugin, worldspace)
    if fid is None:
        return None, None
    group = _worldspace_group(plugin, fid)
    if group is None:
        return fid, None
    for rec in _iter_exterior_cells(group):
        if _grid_of(rec) == (grid_x, grid_y):
            return fid, rec
    return fid, None


def _land(plugin: Plugin, worldspace_fid: int, cell: Record) -> Record | None:
    """LAND record of a cell: the group whose label is the cell FormID holds it (gtype 9 in
    Skyrim.esm; accept any group with that label so reordered/scripted plugins still read)."""
    group = _worldspace_group(plugin, worldspace_fid)
    if group is None:
        return None
    for sub in _iter_groups(group):
        if int.from_bytes(sub.label, 'little') != cell.formid:
            continue
        for rec in _iter_records(sub):
            if rec.sig == 'LAND':
                return rec
    return None


# --- terrain --------------------------------------------------------------

def decode_vhgt(data: bytes):
    """33x33 heights from a LAND VHGT payload, or None if the payload is not VHGT-shaped.

    See the module docstring for the decode and the evidence for it.
    """
    need = 4 + CELL_VERTICES * CELL_VERTICES
    if len(data) < need:
        return None
    base = struct.unpack_from('<f', data, 0)[0] * 8.0
    if not math.isfinite(base):
        return None
    deltas = struct.unpack_from('<1089b', data, 4)
    heights = [[0.0] * CELL_VERTICES for _ in range(CELL_VERTICES)]
    running = base
    for y in range(CELL_VERTICES):
        running += 8.0 * deltas[y * CELL_VERTICES]
        heights[y][0] = running
        row = running
        for x in range(1, CELL_VERTICES):
            row += 8.0 * deltas[y * CELL_VERTICES + x]
            heights[y][x] = row
    return heights


def land_heights(plugin: Plugin, worldspace, grid_x: int, grid_y: int):
    """33x33 matrix of terrain heights (game units) for one exterior cell, or None without a LAND."""
    fid, cell = _cell(plugin, worldspace, grid_x, grid_y)
    if cell is None:
        return None
    land = _land(plugin, fid, cell)
    if land is None:
        return None
    vhgt = land.get('VHGT')
    return decode_vhgt(vhgt.data) if vhgt is not None else None


def height_at(matrix, local_x: float, local_y: float) -> float | None:
    """Bilinear height at a local cell position (0..4096), clamped to the cell edges."""
    if not matrix or len(matrix) < CELL_VERTICES or len(matrix[0]) < CELL_VERTICES:
        return None
    u = min(float(CELL_VERTICES - 1), max(0.0, float(local_x) / VERTEX_SPACING))
    v = min(float(CELL_VERTICES - 1), max(0.0, float(local_y) / VERTEX_SPACING))
    x0, y0 = int(u), int(v)
    x1, y1 = min(CELL_VERTICES - 1, x0 + 1), min(CELL_VERTICES - 1, y0 + 1)
    fx, fy = u - x0, v - y0
    top = matrix[y0][x0] * (1.0 - fx) + matrix[y0][x1] * fx
    bottom = matrix[y1][x0] * (1.0 - fx) + matrix[y1][x1] * fx
    return top * (1.0 - fy) + bottom * fy


def cell_at(plugin: Plugin, worldspace, x: float, y: float) -> dict | None:
    """The cell containing world position (x, y): its grid and the CELL record's FormID/editor ID."""
    grid_x, grid_y = math.floor(x / CELL_SIZE), math.floor(y / CELL_SIZE)
    fid, cell = _cell(plugin, worldspace, grid_x, grid_y)
    if cell is None:
        return None
    return {'grid_x': grid_x, 'grid_y': grid_y, 'formid': cell.formid, 'editor_id': cell.edid,
            'worldspace': fid}


# --- conflicts ------------------------------------------------------------

def _load(path_or_plugin):
    return path_or_plugin if isinstance(path_or_plugin, Plugin) else Plugin.load(Path(path_or_plugin))


def _worldspace_record(plugin: Plugin, worldspace):
    if isinstance(worldspace, int):
        for rec in plugin.records('WRLD'):
            if rec.formid == worldspace:
                return rec
        return None
    wanted = str(worldspace)
    try:
        fid = int(wanted, 16)
    except ValueError:
        fid = None
    for rec in plugin.records('WRLD'):
        if rec.edid.lower() == wanted.lower() or (fid is not None and rec.formid == fid):
            return rec
    return None


def _identity(plugin: Plugin, formid: int) -> tuple[str, int]:
    """A FormID as (owning file name, object ID), so plugins with different master tables agree."""
    return plugin.owner_of(formid).lower(), formid & 0xFFFFFF


def _select_group(plugin: Plugin, identity, raw: int | None, worldspace) -> Group | None:
    """The plugin's group for the queried worldspace, matched by owning file + object ID."""
    if isinstance(worldspace, str):
        rec = _worldspace_record(plugin, worldspace)
        if rec is not None:
            group = _worldspace_group(plugin, rec.formid)
            if group is not None:
                return group
    root = plugin.top_group('WRLD')
    if root is None:
        return None
    for child in root.children:
        if not isinstance(child, Group) or child.gtype != 1:
            continue
        fid = int.from_bytes(child.label, 'little')
        if identity is not None and _identity(plugin, fid) == identity:
            return child
        if identity is None and raw is not None and fid == raw:
            return child
    return None


def _label(item) -> str:
    return Path(item).name if isinstance(item, (str, Path)) else str(getattr(item, 'name', item))


def conflicts(plugin_paths, worldspace, grid_x: int, grid_y: int, x: float, y: float,
              radius: float) -> dict:
    """Plugins that touch one exterior cell or the area around (x, y).

    Two passes over the files, one loaded plugin at a time: the first finds the worldspace's identity
    (owning file + object ID) so plugins with different master tables are compared correctly, the
    second lists CELL records for exactly (grid_x, grid_y) and REFR/ACHR positions within `radius`
    (horizontal distance, game units). Hits are kept apart as 'cell_override' and 'reference'.

    'complete' is False when any plugin could not be read; 'errors' names each one and why. A
    plugin that defines the worldspace itself and one that references a master's worldspace share an
    identity, so both are scanned.
    """
    paths = list(plugin_paths)
    identity = None
    raw = worldspace if isinstance(worldspace, int) else None
    errors: list[dict] = []

    for item in paths:
        try:
            plugin = _load(item)
        except Exception as exc:                      # noqa: BLE001 - a broken file is a report, not a crash
            errors.append({'plugin': _label(item), 'error': str(exc)})
            continue
        rec = _worldspace_record(plugin, worldspace)
        if rec is not None and identity is None:
            identity = _identity(plugin, rec.formid)

    cells: list[dict] = []
    refs: list[dict] = []
    for item in paths:
        try:
            plugin = _load(item)
        except Exception as exc:                      # noqa: BLE001
            if not any(e['plugin'] == _label(item) for e in errors):
                errors.append({'plugin': _label(item), 'error': str(exc)})
            continue
        try:
            group = _select_group(plugin, identity, raw, worldspace)
            if group is None:
                continue
            for rec in _iter_exterior_cells(group):
                grid = _grid_of(rec)
                if grid == (grid_x, grid_y):
                    cells.append({'plugin': plugin.name, 'formid': rec.formid,
                                  'editor_id': rec.edid, 'grid_x': grid[0], 'grid_y': grid[1]})
            for rec in _iter_records(group):
                if rec.sig not in _REFS:
                    continue
                data = rec.get('DATA')
                if data is None or len(data.data) < 12:
                    continue
                px, py, pz = struct.unpack_from('<3f', data.data, 0)
                distance = math.hypot(px - x, py - y)
                if distance <= radius:
                    name = rec.get('NAME')
                    base = struct.unpack_from('<I', name.data, 0)[0] if name and len(name.data) >= 4 else None
                    refs.append({'plugin': plugin.name, 'formid': rec.formid,
                                 'editor_id': rec.edid, 'base': base,
                                 'position': [px, py, pz], 'distance': distance})
        except Exception as exc:                      # noqa: BLE001 - report, keep the other plugins
            errors.append({'plugin': plugin.name, 'error': str(exc)})

    return {'worldspace': worldspace, 'grid_x': grid_x, 'grid_y': grid_y,
            'cell_override': cells, 'reference': refs,
            'complete': not errors, 'errors': errors}
