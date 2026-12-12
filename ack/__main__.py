"""AgentCreationKit command line.

    python -m ack doctor                  check the setup (start here)
    python -m ack where <file> ...        where a Data file really is (the MO2 mod it comes from)
    python -m ack xedit run <script> <plugin> [--save] [--timeout S]
    python -m ack xedit scripts
    python -m ack plugin info <path>
    python -m ack plugin check <path> [--masters M ...] [--overrides] [--itm]
    python -m ack plugin override <path> <record> ... --from <master>
    python -m ack papyrus compile <source> --out DIR [script ...]
    python -m ack package <plugin> [--assets DIR] [--include PATH ...]
    python -m ack test <scenario.toml|.json>
    python -m ack ck <command> ...        drive a running Creation Kit (python -m ack ck -h)
    python -m ack ck run <steps.txt>      several ck commands in one session that always ends closed
    python -m ack.ck.daemon               live bridge: state file, warnings answered, commands from ack.ck.ctl
    python -m ack.ck.ctl <command>        send one command to the daemon (status, wait, load, cell, ref, save...)
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
import time
from collections import Counter
from pathlib import Path


def cmd_xedit_run(a):
    from .xedit.runner import Refused, run
    params = dict(kv.split('=', 1) for kv in a.param)
    try:
        report = run(a.script, a.plugin, save=a.save, timeout=a.timeout, params=params, also_load=a.also_load)
    except Refused as e:
        print(f'refused: {e}')
        return 2
    print(report.summary())
    return 0 if report.outcome == 'done' and not report.unknown_dialogs else 1


def cmd_navmesh(a):
    from .xedit import navmesh
    from .xedit.runner import run
    report = run('navmesh_dump', a.plugin, timeout=a.timeout)
    if report.outcome != 'done':
        print(report.summary())
        return 1
    meshes = navmesh.parse(Path(report.out_dir) / 'navmesh.tsv')
    print(navmesh.summary(meshes))
    code = 0
    for spec in a.island or []:
        axis, value = spec[0], float(spec[1:])
        crossing = [m.formid for m in meshes if m.spans(axis, value)]
        print(f'navmesh crossing {axis} = {value:g}: {", ".join(crossing) or "none"}')
        code |= bool(crossing)
    for rect in a.covered or []:
        x0, y0, x1, y1 = map(float, rect.split(','))
        hits = {m.formid: m.covers(x0, y0, x1, y1) for m in meshes}
        hits = {k: v for k, v in hits.items() if v}
        print(f'covering x {x0:g}..{x1:g} y {y0:g}..{y1:g}: ' +
              (', '.join(f'{k} ({v} verts)' for k, v in hits.items()) or 'NOTHING'))
        code |= not hits
    return code


def cmd_xedit_scripts(a):
    from .xedit.runner import SCRIPTS
    for p in sorted(SCRIPTS.glob('*.pas')):
        first = p.read_text(encoding='utf8').split('}', 1)[0].strip('{ \n').splitlines()
        print(f'{p.stem:18} {" ".join(s.strip() for s in first)}')
    return 0


def cmd_plugin_info(a):
    from .plugin import Plugin
    p = Plugin.load(_data_path(a.path))
    counts = Counter(r.sig for r in p.records())
    own = sum(1 for r in p.records() if p.is_own(r.formid))
    total = sum(counts.values())
    print(f'{p.name}: {total} records ({own} new, {total - own} overrides), localized={p.is_localized}')
    print('masters:', ', '.join(p.masters) or 'none')
    for sig, n in counts.most_common():
        print(f'  {sig} {n}')
    return 0


def cmd_plugin_dump(a):
    from .plugin import Plugin
    from .plugin.dump import dump, find
    p = Plugin.load(_data_path(a.path))
    code = 0
    for what in a.records:
        try:
            print(dump(p, find(p, what)))
        except KeyError as e:
            print(f'error: {e.args[0]}')
            code = 1
    return code


def cmd_plugin_new(a):
    from . import config
    from .plugin.edit import EditError, new_plugin
    cfg = config.load()
    try:
        p = new_plugin(_data_path(a.path), a.master or [cfg.game.masters[0]], cfg.data_dir, a.esl)
    except EditError as e:
        print(f'error: {e}')
        return 1
    print(f'{p.name}: created' + (' (ESL)' if a.esl else '') + f'; masters: {", ".join(p.masters)}')
    return 0


def cmd_plugin_override(a):
    import shutil
    from . import config
    from .plugin import Plugin
    from .plugin.edit import EditError, override
    cfg = config.load()
    path = _data_path(a.path)
    if path.name.lower() in (m.lower() for m in cfg.game.masters):
        print(f'refused: {path.name} is an official master; ack only writes your own mod')
        return 2
    p, master = Plugin.load(path), Plugin.load(_data_path(a.source))
    try:
        made = [override(p, master, what, replace=a.replace) for what in a.records]
    except EditError as e:
        print(f'error: {e}')
        return 1
    backup = cfg.work_dir / 'backups' / f'{time.strftime("%Y%m%d-%H%M%S")} {path.name}'
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    p.save(path)
    for r in made:
        print(f'override {r.sig} {r.edid or "(no editor ID)"} {r.formid:08X}')
    print(f'{path} written (the previous version: {backup})')
    return 0


def cmd_recorder(a):
    from . import config, recorder
    print(recorder.new(a.master, a.namespace, Path(a.source), Path(a.out), config.load().game, a.log))
    return 0


def cmd_game(a):
    from . import config
    from .game import driver
    cfg = config.load()
    try:
        if a.cmd == 'launch':
            st = driver.launch(cfg, timeout=a.timeout)
            print('ready:', st.summary())
            if a.coc:
                driver.key(cfg, 'space')   # past the title screen's "press any key" (harmless in the menu)
                time.sleep(3)
                driver.console(cfg, [f'coc {a.coc}'])
                print(f'loading {a.coc}')
        elif a.cmd == 'status':
            print(driver.status(cfg).summary())
        elif a.cmd == 'focus':
            driver.focus(cfg)
            print('in front')
        elif a.cmd == 'console':
            driver.console(cfg, a.commands, shot=a.shot, pause=a.pause)
            print('ran', len(a.commands), 'command(s)' + (f'; console captured to {a.shot}' if a.shot else ''))
        elif a.cmd == 'key':
            driver.focus(cfg)
            for k in a.keys:
                driver.key(cfg, k, a.hold)
        elif a.cmd == 'shot':
            print(driver.screenshot(cfg, a.out))
        elif a.cmd == 'wait':
            time.sleep(a.seconds)
            st = driver.status(cfg)
            print(st.summary())
            return 1 if not st.running or st.hung else 0
        elif a.cmd == 'quit':
            gone = driver.quit_game(cfg, force=a.force)
            print('the game has quit' if gone else 'the game is still running')
            return 0 if gone else 1
    except driver.GameError as e:
        print(f'error: {e}')
        return 1
    return 0


def _data_path(name: str) -> Path:
    """A plugin path, or a bare file name in the game's Data folder (through MO2's mods when "mo2" is set)."""
    if Path(name).exists():
        return Path(name)
    from . import config
    return config.load().data_path(name)


def cmd_doctor(a):
    from . import doctor
    return doctor.main()


def cmd_where(a):
    from . import config
    cfg = config.load()
    code = 0
    for name in a.files:
        if cfg.mo2:
            found = cfg.mo2.origin(name)
            print(f'{name}: ' + (f'{found[1]} ({found[0]})' if found else 'not found'))
        else:
            path = cfg.data_path(name)
            print(f'{name}: ' + (str(path) if path.exists() else 'not found'))
            found = path.exists()
        code |= not found
    return code


def cmd_ini(a):
    from . import config, ini, win32
    cfg = config.load()
    if a.action != 'status' and win32.pids_of(cfg.game.exe):
        print(f'error: {cfg.game.name} is running: quit it first, it reads the INIs only at start')
        return 1
    folder = cfg.my_games_dir
    try:
        if a.action == 'on':
            for name in ini.enable(folder):
                print(f'dev INI active: {name}')
        elif a.action == 'off':
            for name in ini.disable(folder):
                print(f'user INI restored: {name}')
        else:
            for name, dev, backup in ini.status(folder):
                print(f'{name}: ' + ('dev set' if dev else 'user file') + (', user backup kept' if backup else ''))
    except FileNotFoundError as e:
        print(f'error: {e}')
        return 1
    return 0


def cmd_papyrus_compile(a):
    from .papyrus import compile_scripts
    results = compile_scripts(Path(a.source), Path(a.out), a.scripts or None, a.imports, a.debug)
    for c in results:
        print(f'compiled {c.script} -> {c.pex}' if c.pex else f'FAILED {c.script}:\n{c.output}')
    failed = sum(1 for c in results if not c.pex)
    print(f'{len(results) - failed} compiled, {failed} failed')
    return 1 if failed else 0


def cmd_plugin_check(a):
    from . import games
    from .plugin.check import check
    itm = None
    if a.itm:
        from . import config
        itm = config.load().data_dir
    report = check(_data_path(a.path), games.get(a.game) if a.game else None, a.masters,
                   list_overrides=a.overrides, itm_data=itm)
    print(report.summary())
    return 0 if report.ok else 1


def cmd_bsa(a):
    from . import bsa
    try:
        exe = Path(a.bsarch) if a.bsarch else None
        if a.action == 'list':
            for name in bsa.list_files(a.archive, a.filter or '', exe):
                print(name)
        else:
            written = bsa.extract(a.archive, a.out, a.file or None, exe)
            print(f'{len(written)} file(s) -> {a.out}')
    except BrokenPipeError:
        return 0
    except (OSError, bsa.ArchiveError) as e:
        print(f'error: {e}')
        return 1
    return 0


def cmd_asset(a):
    from . import asset, nif
    try:
        p = Path(a.file)
        if a.action == 'textures':
            for name in asset.nif_textures(p):
                print(name)
        elif a.action == 'nif-textures':
            slots = nif.textures(p)
            if not slots:
                print(f'{p.name}: no BSShaderTextureSet blocks')
            for block, slot, name in slots:
                print(f'{block:3d} {slot} {name}')
        elif a.action == 'nif-retarget':
            changes = nif.write_retarget(p, a.old, a.new, a.out)
            print(f'{a.out}: ' + '\n  '.join(changes))
        elif a.action == 'dds-mips':
            result = asset.strip_mips(p, a.out, a.keep)
            print(f'{a.out}: {result.summary()}')
        elif a.action == 'dds':
            result = asset.convert_dds(p, a.out, a.format, a.mips, a.srgb, a.texconv)
            print(f'{a.out}: {result.summary()}')
        else:
            print(asset.info(p))
    except (OSError, ValueError, IndexError, nif.NifError) as e:
        print(f'error: {e}')
        return 1
    return 0


def cmd_package(a):
    from . import config
    from .package import package
    cfg = config.load()
    result = package(a.plugin, cfg=cfg, out=a.out, includes=a.include, assets=a.assets,
                     bsa_name=a.bsa_name, compress=a.compress, keep=a.keep,
                     bsarch_exe=Path(a.bsarch) if a.bsarch else None)
    print(result.summary())
    return 0 if result.ok else 1


def cmd_test(a):
    from . import scenario
    return scenario.run(Path(a.scenario), json_out=a.json)


def _axes(values):
    """['10', '_', '0'] -> (10.0, None, 0.0); '_' keeps that axis."""
    return None if values is None else tuple(None if v == '_' else float(v) for v in values)


def _print_save(result) -> int:
    for title, texts in result.events:
        print(f'dialog {title!r}: {" | ".join(texts)}')
    if result.report is None:
        print('written, NOT checked: ack cannot tell the active file (pass --plugin NAME)')
        return 1
    print(result.report.summary())
    return 0 if result.ok else 1


def cmd_ck(a, ck=None):
    from .ck import CreationKit
    c = a.cmd
    if c == 'launch':
        ck = CreationKit.launch()
        print(ck.title)
        return 0
    if c == 'run':
        return cmd_ck_run(a)
    if c == 'close':
        from .ck import lifecycle
        if not lifecycle.running():
            lifecycle.clear_state()
            print('the Creation Kit is not running')
            return 0
        result = (ck or CreationKit()).close(force=a.force)
        for title, texts, done in result.events:
            print(f'dialog {title!r}: {" | ".join(texts)} -> {done}')
        print(f'{result.outcome} without saving')
        return 0
    ck = ck or CreationKit()
    if c == 'status':
        st = ck.status()
        print(f'title:     {ck.title}\nselection: {st.selection}\ncamera:    {st.camera} in {st.cell}')
    elif c == 'arrange':
        ck.focus()
        ck.arrange(a.region)
    elif c == 'shot':
        print(ck.screenshot(a.out, 'main' if a.main else 'render'))
    elif c == 'load':
        for title, texts in ck.load(a.plugins, a.active):
            print(f'dialog {title!r}: {" | ".join(texts)}')
        print(ck.title)
    elif c == 'cell':
        ck.open_cell(a.editor_id)
        print(ck.status().cell)
    elif c == 'worldspaces':
        print('\n'.join(ck.worldspaces()))
    elif c == 'exterior':
        ck.open_exterior(a.worldspace, a.x, a.y)
        print(ck.status().cell)
    elif c == 'refs':
        for edid, fid, typ in ck.references():
            print(f'{fid}  {typ:14} {edid}')
    elif c == 'select':
        ck.focus()
        ck.select(a.editor_id)
        print(ck.status().selection)
    elif c == 'ref':
        if a.pos is None and a.rot is None and a.scale is None:
            d = ck.read_reference(a.editor_id)
        else:
            d = ck.edit_reference(a.editor_id, _axes(a.pos), _axes(a.rot), a.scale)
        print(f'{d.editor_id}: position {d.position} rotation {d.rotation} scale {d.scale}')
    elif c == 'menu':
        ck.menu(a.path)
        if a.list:
            print('\n'.join(ck.menu_items()))
    elif c == 'camera':
        ck.focus()
        if a.action == 'top':
            ck.top_view()
        elif a.action == 'bright':
            ck.bright_light()
        elif a.action == 'zoom':
            ck.zoom(int(a.values[0]))
        elif a.action == 'orbit':
            ck.orbit(float(a.values[0]), float(a.values[1]))
        elif a.action == 'pan':
            ck.pan(float(a.values[0]), float(a.values[1]))
        elif a.action == 'look':
            pivot = ck.look(*map(float, a.values[:3]))
            print('pivot', tuple(round(v) for v in pivot))
        print(ck.camera())
    elif c == 'save':
        return _print_save(ck.save(a.plugin, a.masters))
    elif c == 'place':
        d = ck.place(a.base, a.editor_id, _axes(a.pos), _axes(a.rot), a.scale)
        print(f'{d.editor_id or "(no editor ID)"}: position {d.position} rotation {d.rotation} scale {d.scale}')
    elif c == 'delete':
        ck.delete(a.editor_id)
        print('deleted', a.editor_id)
    elif c == 'compact':
        result = ck.compact_form_ids(a.plugin, a.masters)
        print(result.message)
        return _print_save(result)
    elif c == 'navmesh-check':
        ck.menu('NavMesh/Check NavMeshes')
    elif c == 'navmesh-remove':
        ck.menu('NavMesh/Remove Cell NavMeshes')
    elif c == 'navmesh-draw':
        ck.menu('NavMesh/Navmesh Draw Mode')
    elif c == 'navmesh':
        for title, texts in ck.generate_navmesh():
            print(f'dialog {title!r}: {" | ".join(texts)}')
    return 0


def cmd_preview_lineup(a):
    from .preview import PreviewError, lineup
    try:
        manifest = lineup(a.bases, out_dir=a.out, cell=a.cell, plugin=a.plugin, spacing=a.spacing,
                          yaw=a.yaw, pitch=a.pitch, replace=a.replace, worldspace=a.worldspace)
    except PreviewError as e:
        print(f'error: {e}')
        return 1
    print(f'showroom: {manifest["cell"]} via {manifest["plugin"]}')
    for c in manifest['candidates']:
        size = c.get('bounds')
        size = (f'{size["max"][0] - size["min"][0]:.0f}x{size["max"][1] - size["min"][1]:.0f}'
                if size else 'no bounds')
        print(f'  {c["ref"]}: {c["editor_id"]} ({size}) -> {c["image"]}')
    w = manifest.get('warnings') or {}
    print(f'warnings: {w.get("total", 0)} occurrences, {w.get("unique", 0)} unique')
    return 0


def cmd_asset_search(a):
    from . import asset, config
    cfg = config.load()
    sources = [cfg.data_dir / p for p in a.plugin] if a.plugin else [cfg.data_dir / 'Skyrim.esm']
    rows = asset.search_models(a.pattern, sources, types=tuple(a.type), unique=not a.all)
    for r in rows:
        print(f'{r["editor_id"]:40s} {r["plugin"]}:{r["form_id"] & 0xFFFFFF:06X}  {r["model"]}')
    print(f'{len(rows)} record(s)')
    return 0


def cmd_asset_inspect(a):
    from . import asset, config
    cfg = config.load()
    sources = [cfg.data_dir / p for p in a.plugin] if a.plugin else [cfg.data_dir / 'Skyrim.esm']
    info = asset.inspect_model(a.editor_id, sources, cfg.data_dir)
    if info.get('error'):
        print(f'error: {info["error"]}')
        return 1
    print(json.dumps(info, indent=1, ensure_ascii=False) if a.json else (
        f'{info["editor_id"]}  {info["plugin"]}:{info["form_id"] & 0xFFFFFF:06X}\n'
        f'  model: {info["model"]}\n  origin: {info.get("origin")}\n  bounds: {info.get("bounds")}\n'
        f'  missing: {info.get("missing_mesh")}  notes: {"; ".join(info.get("notes") or [])}'))
    return 0


def cmd_world(a):
    from . import config, world
    cfg = config.load()
    from .plugin import Plugin
    skyrim = Plugin.load(cfg.data_dir / 'Skyrim.esm')
    if a.action == 'cell':
        hit = world.cell_at(skyrim, a.worldspace, a.x, a.y)
        if not hit:
            print('no cell at that position')
            return 1
        print(json.dumps(hit, indent=1, ensure_ascii=False))
        return 0
    if a.action == 'height':
        hit = world.cell_at(skyrim, a.worldspace, a.x, a.y)
        if not hit:
            print('no cell at that position')
            return 1
        heights = world.land_heights(skyrim, a.worldspace, hit['grid_x'], hit['grid_y'])
        if not heights:
            print(f'{hit["grid_x"]},{hit["grid_y"]}: no LAND')
            return 1
        z = world.height_at(heights, a.x - hit['grid_x'] * 4096, a.y - hit['grid_y'] * 4096)
        print(f'{hit["grid_x"]},{hit["grid_y"]}: {z:.1f}')
        return 0
    paths = [cfg.data_dir / p for p in a.plugin] if a.plugin else [
        p for p in (cfg.data_dir / n for n in _active_plugins(cfg)) if p.exists()]
    result = world.conflicts(paths, a.worldspace, a.grid[0], a.grid[1], a.x, a.y, a.radius)
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return 0


def _active_plugins(cfg):
    """Plugin names in the game's plugins.txt, or just the official masters when that file is missing."""
    import struct
    path = cfg.my_games_dir / 'plugins.txt'
    names = []
    if path.exists():
        for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
            line = line.strip().lstrip('*')
            if line and not line.startswith('#'):
                names.append(line)
    return names or list(cfg.game.masters)


def cmd_ck_run(a):
    """Run the steps file's ck commands in one session: launch if needed, then always close without saving at the
    end, even when a step fails. Save with a `save` step; a failed save check stops the run."""
    from .ck import CKError, CreationKit, lifecycle
    if lifecycle.running() and not lifecycle.read_state():
        print('refused: a Creation Kit that ack did not start is open (it may hold unsaved work): close it first')
        return 2
    lines = [l.strip() for l in Path(a.steps).read_text(encoding='utf8').splitlines()]
    steps = [l for l in lines if l and not l.startswith('#')]
    parser = build_parser()
    parsed = []
    for step in steps:  # parse everything first: a typo should fail before the CK is touched
        args = parser.parse_args(['ck'] + shlex.split(step))
        if args.cmd in ('run', 'launch', 'close'):
            raise SystemExit(f'step {step!r}: run/launch/close are handled by ck run itself')
        parsed.append((step, args))
    code = 0
    ck = CreationKit.launch()
    try:
        for step, args in parsed:
            print(f'> {step}')
            if cmd_ck(args, ck) != 0:
                print(f'step failed: {step}')
                code = 1
                break
    except (CKError, OSError) as e:
        print(f'step failed: {e}')
        code = 1
    finally:
        result = ck.close()
        print(f'Creation Kit {result.outcome} without saving')
    return code


def cmd_papyrus_log(a):
    from ack.game import papyrus_log
    if a.state:
        papyrus_log.set_logging(a.state == 'on')
    print(f'Papyrus logging is {"on" if papyrus_log.is_on() else "off"} ({papyrus_log.ini_path()})')
    print(f'logs: {papyrus_log.logs_dir()}')
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog='ack', description='AgentCreationKit: tools for AI agents working on Bethesda mods')
    sub = ap.add_subparsers(dest='area', required=True)

    sub.add_parser('doctor', help='check the setup: config, game, xEdit, Creation Kit, MO2 (start here)'
                   ).set_defaults(func=cmd_doctor)
    w = sub.add_parser('where', help='where a Data file really is (with MO2: the mod it comes from, or overwrite)')
    w.add_argument('files', nargs='+', help='Data-relative paths, e.g. MyMod.esp or Scripts/MyMod/X.pex')
    w.set_defaults(func=cmd_where)
    i = sub.add_parser('ini', help="switch the game's INIs between yours and the *.moddev.ini set")
    i.add_argument('action', choices=('on', 'off', 'status'))
    i.set_defaults(func=cmd_ini)

    x = sub.add_parser('xedit', help='run xEdit scripts unattended').add_subparsers(dest='cmd', required=True)
    r = x.add_parser('run', help='run a script from ack/xedit/scripts against a plugin')
    r.add_argument('script', help='bundled script name, or path to a .pas template using {{TARGET}} and {{OUT}}')
    r.add_argument('plugin', help='plugin file name as it appears in the Data folder')
    r.add_argument('--save', action='store_true', help='let xEdit save changed plugins when it closes (without this flag nothing is ever written)')
    r.add_argument('--timeout', type=float, default=900)
    r.add_argument('--param', action='append', default=[], metavar='KEY=VALUE',
                   help='fill a {{KEY}} placeholder in the script, e.g. EDITS=path/to/edits.txt')
    r.add_argument('--also-load', action='append', default=[], metavar='PLUGIN',
                   help='also load this plugin after the target (e.g. an add-on that uses it as a master)')
    r.set_defaults(func=cmd_xedit_run)
    x.add_parser('scripts', help='list available scripts').set_defaults(func=cmd_xedit_scripts)

    n = sub.add_parser('navmesh', help="summarise a plugin's navmeshes (bounds, links) through xEdit, read-only")
    n.add_argument('plugin')
    n.add_argument('--island', action='append', metavar='AXISVALUE',
                   help='fail if a navmesh crosses this line, e.g. y-1536 (an area that must stay cut off)')
    n.add_argument('--covered', action='append', metavar='X0,Y0,X1,Y1',
                   help='fail if no navmesh has vertices in this rectangle (a room that must be walkable)')
    n.add_argument('--timeout', type=float, default=600)
    n.set_defaults(func=cmd_navmesh)

    p = sub.add_parser('plugin', help='inspect plugin files').add_subparsers(dest='cmd', required=True)
    i = p.add_parser('info')
    i.add_argument('path')
    i.set_defaults(func=cmd_plugin_info)
    du = p.add_parser('dump', help='one record, its subrecords decoded (positions, scale, faction relations, '
                                   'scripts, keywords, links); the rest as hex')
    du.add_argument('path', help='plugin path, or a file name in the Data folder')
    du.add_argument('records', nargs='+', help='editor IDs, or form IDs in hex as stored in the file')
    du.set_defaults(func=cmd_plugin_dump)
    ov = p.add_parser('override', help="copy a master's records into your plugin as overrides (no xEdit): "
                                       "then change them in Python, or with xEdit's build `set`")
    ov.add_argument('path', help='your plugin: a path, or a file name in the Data folder')
    ov.add_argument('records', nargs='+', help='editor IDs, or form IDs in hex as stored in the master')
    ov.add_argument('--from', dest='source', required=True, help='the file the records come from, e.g. Skyrim.esm')
    ov.add_argument('--replace', action='store_true', help='replace an override the plugin already has with a '
                                                           'fresh copy')
    ov.set_defaults(func=cmd_plugin_override)
    pn = p.add_parser('new', help='create an empty plugin for your own mod')
    pn.add_argument('path', help='plugin path, or a file name in the Data folder')
    pn.add_argument('--master', action='append', default=[], metavar='MASTER',
                    help='a master file (default: Skyrim.esm); repeat for more')
    pn.add_argument('--esl', action='store_true', help='flag the plugin as light (ESL)')
    pn.set_defaults(func=cmd_plugin_new)
    ch = p.add_parser('check', help='masters, navmesh index, light-plugin ID range (the things a CK save breaks), '
                                    'and the base-game records the plugin changes')
    ch.add_argument('path', help='plugin path, or a file name in the Data folder')
    ch.add_argument('--masters', nargs='+', metavar='MASTER', help='the exact master list it must have')
    ch.add_argument('--game', help='game profile (default: config.local.json)')
    ch.add_argument('--overrides', action='store_true', help='list every base-game record it changes (default: '
                                                             'a count per type and the first 10)')
    ch.add_argument('--itm', action='store_true', help="also load its masters from the game's Data folder and "
                                                       'warn about overrides identical to the master (slower)')
    ch.set_defaults(func=cmd_plugin_check)

    pk = sub.add_parser('package', help='zip a plugin with scripts/assets; optionally pack assets into a BSA')
    pk.add_argument('plugin', help='plugin file name in the Data folder')
    pk.add_argument('--out', type=Path, help='output folder (default: runs/packages/<stamp>-<name>)')
    pk.add_argument('--include', action='append', default=[], metavar='PATH',
                    help='Data-relative file, folder or glob to copy into the zip (repeatable)')
    pk.add_argument('--assets', type=Path, help='folder whose Data-relative contents go into the BSA')
    pk.add_argument('--bsa-name', help='archive name (default: the plugin stem)')
    pk.add_argument('--bsarch', help='path to BSArch64.exe (default: next to the xEdit exe)')
    pk.add_argument('--compress', action='store_true', help='compress the BSA (never for sounds/voices)')
    pk.add_argument('--keep', action='store_true', help='keep the staging folder')
    pk.set_defaults(func=cmd_package)

    b = sub.add_parser('bsa', help='list or extract a BSA archive through BSArch64').add_subparsers(
        dest='action', required=True)
    bl = b.add_parser('list', help='list files (paths as stored)')
    bl.add_argument('archive')
    bl.add_argument('--filter', help='only paths containing this text')
    bl.add_argument('--bsarch', help='path to BSArch64.exe')
    bl.set_defaults(func=cmd_bsa)
    bx = b.add_parser('extract', help='unpack the archive')
    bx.add_argument('archive')
    bx.add_argument('out')
    bx.add_argument('--file', action='append', default=[], metavar='PATH', help='keep only this stored path')
    bx.add_argument('--bsarch', help='path to BSArch64.exe')
    bx.set_defaults(func=cmd_bsa)

    ast = sub.add_parser('asset', help='inspect DDS/NIF files').add_subparsers(dest='action', required=True)
    ai = ast.add_parser('info', help='size/format of a DDS, texture references of a NIF')
    ai.add_argument('file')
    ai.set_defaults(func=cmd_asset)
    at = ast.add_parser('textures', help='texture paths referenced by a NIF')
    at.add_argument('file')
    at.set_defaults(func=cmd_asset)
    nt = ast.add_parser('nif-textures', help='texture slots of a NIF, with block and slot numbers')
    nt.add_argument('file')
    nt.set_defaults(func=cmd_asset)
    nr = ast.add_parser('nif-retarget', help='rewrite texture paths inside a NIF (writes a new file)')
    nr.add_argument('file')
    nr.add_argument('--from', dest='old', required=True, metavar='PATH', help='texture path to replace')
    nr.add_argument('--to', dest='new', required=True, metavar='PATH', help='replacement texture path')
    nr.add_argument('--out', required=True, metavar='FILE', help='output NIF (the source is never overwritten)')
    nr.set_defaults(func=cmd_asset)
    dm = ast.add_parser('dds-mips', help='write a DDS with only the top N mip levels')
    dm.add_argument('file')
    dm.add_argument('--keep', type=int, required=True, metavar='N', help='mip levels to keep (1 = base only)')
    dm.add_argument('--out', required=True, metavar='FILE', help='output DDS (the source is never overwritten)')
    dm.set_defaults(func=cmd_asset)
    dc = ast.add_parser('dds', help='encode PNG/TGA/DDS to DDS with Texconv')
    dc.add_argument('file')
    dc.add_argument('--out', required=True, metavar='FILE', help='output DDS')
    dc.add_argument('--format', default='BC7_UNORM', help='Texconv format (BC1_UNORM, BC3_UNORM, BC5_UNORM, ...)')
    dc.add_argument('--mips', type=int, help='mip levels to generate (default: Texconv decides)')
    dc.add_argument('--srgb', action='store_true', help='treat input as sRGB (colour maps)')
    dc.add_argument('--texconv', help='path to Texconv.exe')
    dc.set_defaults(func=cmd_asset)

    t = sub.add_parser('test', help='run a scenario: xEdit build, CK navmesh/save, live game assertions via SkyLink')
    t.add_argument('scenario', help='.toml (Python 3.11+) or .json scenario')
    t.add_argument('--json', action='store_true', help='machine-readable result')
    t.set_defaults(func=cmd_test)

    gm = sub.add_parser('game', help='run the game to test a mod: launch, console, keys, screenshots, hang check '
                                     '(input goes to the game only when it is in front)'
                        ).add_subparsers(dest='cmd', required=True)
    gl = gm.add_parser('launch', help='start the game (config game_launch, else MO2 or the loader) and wait until '
                                      'it draws; a running game is used as it is')
    gl.add_argument('--coc', metavar='CELL', help='then load into this cell from the main menu')
    gl.add_argument('--timeout', type=float, default=240)
    gm.add_parser('status', help='running, in front, drawing or black, hung')
    gm.add_parser('focus', help='bring the game to the front')
    gc = gm.add_parser('console', help='open the console, run these commands, close it')
    gc.add_argument('commands', nargs='+')
    gc.add_argument('--shot', metavar='PNG', help='capture the console before closing it (to read the replies)')
    gc.add_argument('--pause', type=float, default=0.8, help='seconds after each command')
    gk = gm.add_parser('key', help='press keys (DirectInput scan codes): e, space, tab, esc, w, up, f5 ...')
    gk.add_argument('keys', nargs='+')
    gk.add_argument('--hold', type=float, default=0.08, help='seconds to hold each (e.g. 1.5 to walk)')
    gs = gm.add_parser('shot', help='save the game window as a PNG (refuses a black capture)')
    gs.add_argument('out')
    gw = gm.add_parser('wait', help='wait, then report status (exit 1 if the game hung or exited)')
    gw.add_argument('seconds', type=float)
    gq = gm.add_parser('quit', help='quit through the console (qqq), killing it if it hangs')
    gq.add_argument('--force', action='store_true', help='kill it straight away')
    for p_ in gm.choices.values():
        p_.set_defaults(func=cmd_game)

    pa = sub.add_parser('papyrus', help="compile Papyrus scripts with the Creation Kit's compiler"
                        ).add_subparsers(dest='cmd', required=True)
    pc = pa.add_parser('compile', help='compile scripts against the vanilla sources')
    pc.add_argument('source', help='the source root whose subfolders are namespaces (e.g. source/User)')
    pc.add_argument('scripts', nargs='*', help='script names with ":" namespaces, e.g. MyMod:MyScript '
                                               '(default: every .psc under source)')
    pc.add_argument('--out', required=True, help='where the .pex files go, e.g. data/Scripts')
    pc.add_argument('--import', dest='imports', action='append', default=[], metavar='DIR',
                    help='more source folders to compile against (before the vanilla ones)')
    pc.add_argument('--debug', action='store_true', help='compile without -optimize (a release build)')
    pc.set_defaults(func=cmd_papyrus_compile)

    k = sub.add_parser('ck', help='drive a running Creation Kit').add_subparsers(dest='cmd', required=True)
    k.add_parser('launch', help='start the Creation Kit (if needed) and wait until it is ready')
    cl = k.add_parser('close', help='close the Creation Kit WITHOUT saving (only one ack launched, unless --force)')
    cl.add_argument('--force', action='store_true', help="also close a CK ack did not start (loses its unsaved work)")
    rn = k.add_parser('run', help='run a file of ck commands (one per line) in one session, then always close it '
                                  'without saving, even if a step fails')
    rn.add_argument('steps')
    k.add_parser('status', help='active file, selection, camera position')
    ar = k.add_parser('arrange', help='bring to front; big render window, Cell View and Object Window on the left')
    ar.add_argument('--region', nargs=4, type=int, metavar=('X', 'Y', 'W', 'H'),
                    help='lay out in this screen rectangle (default: config ck_region, else maximised)')
    s_ = k.add_parser('shot', help='screenshot the render window (brings the CK to the front)')
    s_.add_argument('out')
    s_.add_argument('--main', action='store_true', help='the whole CK window instead')
    l_ = k.add_parser('load', help='File > Data: load exactly these plugins')
    l_.add_argument('plugins', nargs='+')
    l_.add_argument('--active')
    k.add_parser('worldspaces', help='list the worldspaces in the Cell View selector')
    ex = k.add_parser('exterior', help='open an exterior cell by worldspace and grid coordinates')
    ex.add_argument('worldspace')
    ex.add_argument('--x', type=int, default=0)
    ex.add_argument('--y', type=int, default=0)
    c_ = k.add_parser('cell', help='open an interior cell in the render window')
    c_.add_argument('editor_id')
    k.add_parser('refs', help='references in the loaded cell')
    se = k.add_parser('select', help='select a reference and move the camera to it')
    se.add_argument('editor_id')
    rf = k.add_parser('ref', help="read a reference, or set its position/rotation/scale ('_' keeps an axis)")
    rf.add_argument('editor_id')
    rf.add_argument('--pos', nargs=3, metavar=('X', 'Y', 'Z'))
    rf.add_argument('--rot', nargs=3, metavar=('X', 'Y', 'Z'))
    rf.add_argument('--scale', type=float)
    pl = k.add_parser('place', help='drag a base object from the Object Window into the cell, then set it up')
    pl.add_argument('base', help='base object editor ID')
    pl.add_argument('--editor-id')
    pl.add_argument('--pos', nargs=3, metavar=('X', 'Y', 'Z'))
    pl.add_argument('--rot', nargs=3, metavar=('X', 'Y', 'Z'))
    pl.add_argument('--scale', type=float)
    de = k.add_parser('delete', help='delete a reference from the loaded cell')
    de.add_argument('editor_id')
    m_ = k.add_parser('menu', help="run a menu command, e.g. 'View/Top' or 'Finalize Cell NavMeshes'")
    m_.add_argument('path')
    m_.add_argument('--list', action='store_true', help='also print every menu path')
    ca = k.add_parser('camera', help='top | bright | zoom N (positive = in) | pan DX DY | orbit DX DY (pixels; Shift+mouse around the selection) | look YAW PITCH [DISTANCE] (degrees: bearing from the selection, 0 = north; elevation, 90 = overhead)')
    ca.add_argument('action', choices=['top', 'bright', 'zoom', 'pan', 'orbit', 'look'])
    ca.add_argument('values', nargs='*')
    sv = k.add_parser('save', help='File > Save, then check the saved plugin (masters, navmesh index, light IDs)')
    k.add_parser('navmesh', help='Recast navmesh for the loaded cell, then finalize')
    k.add_parser('navmesh-check', help='run NavMesh > Check NavMeshes on the loaded cell')
    k.add_parser('navmesh-remove', help='remove the loaded cell navmeshes (destructive; saves later)')
    k.add_parser('navmesh-draw', help='toggle NavMesh > Navmesh Draw Mode')
    co = k.add_parser('compact', help='Compact Active File Form IDs (renumbers a CK-edited ESL into its ID range). '
                                      'It writes the file itself, so it is checked like save')
    for p_ in (sv, co):
        p_.add_argument('--plugin', help='the active file, if ack cannot tell')
        p_.add_argument('--masters', nargs='+', metavar='MASTER', help='the exact master list it must have')
    for p_ in k.choices.values():
        p_.set_defaults(func=cmd_ck)

    pv = sub.add_parser('preview', help='show candidate models in a test cell and screenshot them').add_subparsers(dest='action', required=True)
    pvl = pv.add_parser('lineup', help='place candidates in a row, open the cell in the CK and capture each')
    pvl.add_argument('bases', nargs='+', metavar='EDID', help='STAT/MSTT editor IDs to compare')
    pvl.add_argument('--out', metavar='DIR', help='screenshots and manifest (default: runs/preview-<time>)')
    pvl.add_argument('--cell', default='QASmoke', help='test cell editor ID (default QASmoke)')
    pvl.add_argument('--plugin', default='ACKPreview.esp', help='scratch plugin name in Data')
    pvl.add_argument('--spacing', type=float, help='distance between candidates (default: widest bounds * 1.3)')
    pvl.add_argument('--yaw', type=float, default=205.0, help='camera bearing (0 = north)')
    pvl.add_argument('--pitch', type=float, default=10.0, help='camera elevation in degrees')
    pvl.add_argument('--worldspace', help='worldspace for an exterior cell (its LAND gives the ground height)')
    pvl.add_argument('--replace', action='store_true', help='overwrite the scratch plugin if it exists')
    pvl.set_defaults(func=cmd_preview_lineup)
    ase = ast.add_parser('search', help='records whose editor ID or model path contains a pattern')
    ase.add_argument('pattern', help='case-insensitive substring (empty = all)')
    ase.add_argument('--plugin', action='append', help='plugin file name to search (default Skyrim.esm)')
    ase.add_argument('--type', action='append', default=['STAT', 'MSTT'], help='record signature (repeatable)')
    ase.add_argument('--all', action='store_true', help='include overridden records, not just winners')
    ase.set_defaults(func=cmd_asset_search)
    asi = ast.add_parser('inspect', help='one record: model origin, bounds and missing assets')
    asi.add_argument('editor_id')
    asi.add_argument('--plugin', action='append', help='plugin file name to search (default Skyrim.esm)')
    asi.add_argument('--json', action='store_true')
    asi.set_defaults(func=cmd_asset_inspect)
    wd = sub.add_parser('world', help='exterior cell, terrain height and plugin conflicts')
    wdc = wd.add_subparsers(dest='action', required=True)
    wcell = wdc.add_parser('cell', help='which exterior cell holds this position')
    wcell.add_argument('worldspace'); wcell.add_argument('x', type=float); wcell.add_argument('y', type=float)
    wcell.set_defaults(func=cmd_world)
    wh = wdc.add_parser('height', help='LAND height at a world position')
    wh.add_argument('worldspace'); wh.add_argument('x', type=float); wh.add_argument('y', type=float)
    wh.set_defaults(func=cmd_world)
    wc = wdc.add_parser('conflicts', help='plugins touching a cell or the area around a position')
    wc.add_argument('worldspace'); wc.add_argument('--grid', type=int, nargs=2, required=True, metavar=('X', 'Y'))
    wc.add_argument('--x', type=float, required=True); wc.add_argument('--y', type=float, required=True)
    wc.add_argument('--radius', type=float, default=2048.0)
    wc.add_argument('--plugin', action='append', help='plugin to check (default: active plugins)')
    wc.set_defaults(func=cmd_world)
    rc = sub.add_parser('recorder', help='debug recorder: a test-only plugin whose quest script logs what happens in '
                                         'game').add_subparsers(dest='cmd', required=True)
    rn_ = rc.add_parser('new', help='write the recorder script (from the template) and its build spec, and print '
                                    'the steps to build it')
    rn_.add_argument('master', help="the mod's plugin, e.g. \"My Mod.esp\" (the recorder's master)")
    rn_.add_argument('--namespace', required=True, help='script namespace for the recorder, e.g. MyModDebug')
    rn_.add_argument('--source', required=True, help="the mod's Papyrus source root (e.g. source/User)")
    rn_.add_argument('--out', required=True, help='where the build spec goes (e.g. work)')
    rn_.add_argument('--log', help='user log name (default: the namespace)')
    rn_.set_defaults(func=cmd_recorder)

    pl = sub.add_parser('papyrus-log', help="switch the game's Papyrus script log on/off (its custom ini, e.g. SkyrimCustom.ini)")
    pl.add_argument('state', nargs='?', choices=['on', 'off'], help='omit to show the current state')
    pl.set_defaults(func=cmd_papyrus_log)
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    if a.area != 'ck':
        return a.func(a)
    from .ck import CKError
    try:
        return a.func(a)
    except CKError as e:
        print(f'error: {e}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
