"""Line up candidate models in a test cell and capture each one in the Creation Kit.

The point is to answer "which of these looks do I want?" without touching the real mod or the user's world: the
candidates go into a scratch plugin in a test cell, the CK shows them under bright light, and every one is framed
from its measured bounds and saved as a PNG next to a manifest.

    python -m ack preview lineup NorTowerRuins01 ImpExtTower02 --out runs/towers

Requires the CK daemon (`python -m ack.ck.daemon`) and xEdit. The CK may be closed; this starts it. If a CK is
already open on another plugin it is left alone (it may hold unsaved work) and the command stops with that reason.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import asset, config, framing, world
from .ck import ctl
from .plugin import Plugin
from .plugin.edit import new_plugin
from .plugin.records import Group, Record
from .xedit.runner import run as xedit_run
from .xedit.runner import SCRIPTS  # noqa: F401 - imported so a missing script fails here, not mid-run

DEFAULT_CELL = 'QASmoke'
DEFAULT_PLUGIN = 'ACKPreview.esp'


class PreviewError(Exception):
    pass


def _cell_record(plugin: Plugin, editor_id: str) -> Record:
    for rec in plugin.records('CELL'):
        if (rec.edid or '').lower() == editor_id.lower():
            return rec
    raise PreviewError(f'cell {editor_id!r} not in {plugin.name}')


def _ref_token(candidate: dict) -> str:
    """FILE:FORMID for the base record; the build script resolves that without ambiguous editor-ID lookups."""
    plugin = candidate['plugin']
    fid = candidate['form_id'] & 0xFFFFFF
    return f'{plugin}:{fid:X}'


def _candidate_bounds(candidate: dict) -> framing.Bounds | None:
    b = candidate.get('bounds')
    if not b or 'min' not in b or 'max' not in b:
        return None
    return framing.Bounds(tuple(b['min']), tuple(b['max']))


def _cell_grid(cell: Record) -> tuple[int, int] | None:
    xclc = cell.get('XCLC')
    if xclc is None or len(xclc.data) < 8:
        return None
    import struct
    return struct.unpack_from('<ii', xclc.data, 0)


def _z_for(cell: Record, data_dir: Path, worldspace: str | None, x: float, y: float) -> float:
    """Ground height for an exterior cell (LAND heights), 0 for an interior one (or without a worldspace)."""
    grid = _cell_grid(cell)
    if grid is None or not worldspace:
        return 0.0
    skyrim = Plugin.load(data_dir / 'Skyrim.esm')
    grid_x, grid_y = grid
    heights = world.land_heights(skyrim, worldspace, grid_x, grid_y)
    if not heights:
        return 0.0
    z = world.height_at(heights, x - grid_x * 4096, y - grid_y * 4096)
    return 0.0 if z is None else float(z)


def lineup(bases: list[str], out_dir: str | Path | None = None, cell: str = DEFAULT_CELL,
           plugin: str = DEFAULT_PLUGIN, spacing: float | None = None, plugins: list[str] | None = None,
           yaw: float = 205.0, pitch: float = 10.0, replace: bool = False,
           worldspace: str | None = None) -> dict:
    """Place `bases` in `cell` via a scratch plugin, open the cell in the CK and capture each candidate."""
    if not bases:
        raise PreviewError('no candidates given')
    cfg = config.load()
    data_dir = cfg.data_dir
    out = Path(out_dir) if out_dir else cfg.work_dir / f'preview-{time.strftime("%Y%m%d-%H%M%S")}'
    out.mkdir(parents=True, exist_ok=True)
    plugin_path = data_dir / plugin
    if plugin_path.exists():
        if not replace:
            raise PreviewError(f'{plugin_path} exists: pass replace=True (or use another --plugin name)')
        plugin_path.unlink()

    sources = [data_dir / p for p in (plugins or ['Skyrim.esm'])]
    if not sources[0].exists():
        raise PreviewError(f'{sources[0]} not found')

    # 1. Resolve the records and their sizes without loading the CK.
    candidates = []
    for base in bases:
        info = asset.inspect_model(base, sources, data_dir)
        if info.get('error'):
            raise PreviewError(info['error'])
        candidates.append(info)

    if spacing is None:
        widest = 0.0
        for c in candidates:
            b = c.get('bounds')
            if b:
                widest = max(widest, b['max'][0] - b['min'][0], b['max'][1] - b['min'][1])
        spacing = max(1500.0, widest * 1.3)
    start_x = -(len(candidates) - 1) * spacing / 2

    # 2. A scratch plugin with one reference per candidate, in one row, on the cell's ground.
    cell_plugin = Plugin.load(data_dir / 'Skyrim.esm')
    cell_record = _cell_record(cell_plugin, cell)
    new_plugin(plugin_path, ['Skyrim.esm'], data_dir, esl=False)
    spec = out / 'lineup.spec'
    lines, refs = [], []
    for i, candidate in enumerate(candidates):
        ref = f'Candidate{i:02d}'
        x = start_x + i * spacing
        z = _z_for(cell_record, data_dir, worldspace, x, 0.0)
        lines.append(f'ref | {ref} | {cell} | {_ref_token(candidate)} | {x:.1f} 0 {z:.1f} | 0 0 0 | -')
        refs.append(ref)
    spec.write_text('\n'.join(lines) + '\n', encoding='utf8')

    report = xedit_run('build', plugin, save=True, timeout=900, params={'SPEC': str(spec)})
    if report.outcome != 'done':
        raise PreviewError(f'plugin build failed ({report.outcome})\n{report.summary()}')
    placed = [r.edid for r in Plugin.load(plugin_path).records('REFR')]
    if sorted(placed) != sorted(refs):
        raise PreviewError(f'plugin has {placed}, expected {refs}')

    # 3. Show it in the CK, framed from measured bounds.
    before = ctl.send({'cmd': 'status'})
    state = before.get('state', {})
    if state.get('pid'):
        active = state.get('active_file')
        if active and active.lower() != plugin.lower():
            raise PreviewError(f'the CK is open on {active}; close it (ctl close) before previewing')
    else:
        ctl.send({'cmd': 'launch'})
    ctl.send({'cmd': 'load', 'plugins': ['Skyrim.esm', plugin], 'active': plugin})
    ctl.send({'cmd': 'cell', 'editor_id': cell, 'timeout': 300})
    ctl.send({'cmd': 'arrange'})
    lit = ctl.send({'cmd': 'bright', 'on': True})
    if not lit.get('bright'):
        raise PreviewError(f'the CK did not switch to bright light: {lit}')

    images = []
    for i, (candidate, ref) in enumerate(zip(candidates, refs)):
        bounds = _candidate_bounds(candidate)
        distance = framing.fit_distance(bounds) if bounds else 6000.0
        image = out / f'{i}_{ref}.png'
        capture_candidate(ref, image, yaw, pitch, distance)
        images.append(str(image))

    warnings = ctl.send({'cmd': 'warnings'}).get('warnings', {})
    manifest = {'cell': cell, 'plugin': str(plugin_path), 'spacing': spacing, 'spec': str(spec),
                'candidates': [{'ref': ref, **{k: c.get(k) for k in ('editor_id', 'form_id', 'plugin', 'model',
                                                                     'origin', 'missing_mesh', 'bounds', 'notes')},
                                'image': image}
                               for c, ref, image in zip(candidates, refs, images)],
                'warnings': warnings}
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf8')
    return manifest


def capture_candidate(ref, image, yaw, pitch, distance):
    from .quality import inspect_shot
    def command(cmd, **args):
        reply = ctl.send({'cmd': cmd, **args})
        if not reply.get('ok'):
            raise PreviewError(f'{ref}: {cmd} failed: {reply}')
    command('select', ref=ref)
    for scale in (1, 1.5):
        command('look', yaw=yaw, pitch=pitch, distance=distance * scale)
        command('shot', path=str(image))
        problem = inspect_shot(image)
        if not problem:
            return
        if problem != 'cropped':
            break
    raise PreviewError(f'{ref}: {problem} capture: {image}')
