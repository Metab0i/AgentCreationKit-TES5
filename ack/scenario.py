"""Run a mod test scenario: xEdit build, Creation Kit navmesh/save, live game assertions via SkyLink.

    python -m ack test scenarios/smoke.toml [--json]

Steps are declarative (JSON or TOML):
    {"type": "xedit.build", "plugin": "MyMod.esp", "spec": "room.spec", "save": true}
    {"type": "ck.open", "plugin": "MyMod.esp", "cell": "MyRoom"}
    {"type": "ck.navmesh"}
    {"type": "ck.save"}
    {"type": "ck.close"}
    {"type": "game.start", "cell": "MyRoom"}
    {"type": "assert", "tool": "get_cell_info", "equals": {"name": "My Room"}}
    {"type": "game.quit"}

`game.launch` starts the game through the configured loader (ack.game.driver), not Vortex: deploy first if the
profile changed.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config as config_mod
from .mcp import MCPError, SkyLink


@dataclass
class StepResult:
    kind: str
    ok: bool
    detail: str = ''
    seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)


@dataclass
class Context:
    cfg: config_mod.Config
    mcp: SkyLink | None = None
    ck: object | None = None
    results: list[StepResult] = field(default_factory=list)

    def skylink(self) -> SkyLink:
        if not self.mcp:
            self.mcp = SkyLink.launch(self.cfg)
        return self.mcp

    def close(self):
        if self.mcp:
            self.mcp.close()
        if self.ck:
            self.ck.close()


def load(path: Path) -> list[dict]:
    text = path.read_text(encoding='utf8')
    if path.suffix.lower() == '.json':
        data = json.loads(text)
    else:
        try:
            import tomllib
        except ModuleNotFoundError:
            raise SystemExit('TOML scenarios need Python 3.11+; use a .json scenario with this interpreter')
        data = tomllib.loads(text)
    steps = data if isinstance(data, list) else (data.get('step') or data.get('steps'))
    if not isinstance(steps, list):
        raise SystemExit(f'{path}: expected [[step]] entries')
    return steps


def _approx(actual, expected, tol: float) -> bool:
    try:
        return abs(float(actual) - float(expected)) <= tol
    except (TypeError, ValueError):
        return actual == expected


def _assert(step: dict, values: dict) -> tuple[bool, str]:
    tol = float(step.get('tolerance', 1.0))
    detail = []
    if 'equals' in step:
        for key, want in step['equals'].items():
            got = values.get(key)
            ok = got == want
            detail.append(f'{key}={got!r}' + ('' if ok else f' (want {want!r})'))
            if not ok:
                return False, ', '.join(detail)
    if 'approx' in step:
        for key, want in step['approx'].items():
            got = values.get(key)
            ok = _approx(got, want, tol)
            detail.append(f'{key}={got!r}' + ('' if ok else f' (want ~{want})'))
            if not ok:
                return False, ', '.join(detail)
    if 'exists' in step:
        for key in step['exists']:
            if key not in values:
                return False, f'missing {key}'
            detail.append(f'{key}={values[key]!r}')
    return True, ', '.join(detail)


def _start_game(mcp: SkyLink, cell: str) -> str:
    try:
        mcp.call('start_new_game', {'cell': cell}, timeout=300)
    except MCPError:
        pass  # it reports a timeout while the load succeeds; confirm below
    end = time.time() + 60
    last = {}
    while time.time() < end:
        try:
            last = mcp.call('get_cell_info')
        except MCPError:
            time.sleep(1)
            continue
        if str(last.get('name', '')).replace(' ', '') == cell.replace(' ', ''):
            return f'{last.get("name")} z={last.get("posZ")}'
        time.sleep(1)
    raise MCPError(f'cell {cell} did not load (last: {last.get("name")})')


def execute(step: dict, ctx: Context, base: Path, timeout: float = 900) -> StepResult:
    kind = step.get('type', '')
    started = time.time()
    try:
        if kind == 'xedit.build':
            from .xedit import runner
            report = runner.run(step.get('script', 'build'), step['plugin'], save=bool(step.get('save', False)),
                                params={'SPEC': str((base / step['spec']).resolve())} if step.get('spec') else None,
                                timeout=timeout, cfg=ctx.cfg)
            ok = report.outcome == 'done'
            return StepResult(kind, ok, report.summary().splitlines()[0], time.time() - started)
        if kind == 'plugin.check':
            from .plugin import check
            report = check.check(ctx.cfg.data_path(step['plugin']), ctx.cfg.game)
            return StepResult(kind, report.ok, report.summary().splitlines()[0], time.time() - started)
        if kind == 'ck.open':
            from .ck import CreationKit
            ctx.ck = CreationKit.launch()
            ctx.ck.load([step['plugin']], active=step['plugin'])
            ctx.ck.open_cell(step['cell'])
            return StepResult(kind, True, f'{step["plugin"]}: {step["cell"]}', time.time() - started)
        if kind == 'ck.exterior':
            if not ctx.ck:
                return StepResult(kind, False, 'ck.exterior without ck.open')
            ctx.ck.open_exterior(step['worldspace'], int(step.get('x', 0)), int(step.get('y', 0)))
            return StepResult(kind, True, f'{step["worldspace"]} {step.get("x", 0)},{step.get("y", 0)}', time.time() - started)
        if kind == 'ck.navmesh':
            if not ctx.ck:
                return StepResult(kind, False, 'ck.navmesh without ck.open')
            ctx.ck.generate_navmesh()
            return StepResult(kind, True, 'Recast + Finalize', time.time() - started)
        if kind == 'ck.compact':
            if not ctx.ck:
                return StepResult(kind, False, 'ck.compact without ck.open')
            compacted = ctx.ck.compact_form_ids()
            first = compacted.report.summary().splitlines()[0] if compacted.report else ''
            return StepResult(kind, compacted.ok, first, time.time() - started)
        if kind == 'ck.save':
            if not ctx.ck:
                return StepResult(kind, False, 'ck.save without ck.open')
            saved = ctx.ck.save()
            return StepResult(kind, saved.ok, (saved.report.summary().splitlines()[0] if saved.report else ''), time.time() - started)
        if kind == 'ck.close':
            if ctx.ck:
                ctx.ck.close()
                ctx.ck = None
            return StepResult(kind, True, 'closed without saving', time.time() - started)
        if kind == 'game.launch':
            from .game import driver
            driver.launch(ctx.cfg, timeout=step.get('timeout', 300))
            ctx.skylink().call('wait_for_skyrim', {}, timeout=step.get('timeout', 300))
            return StepResult(kind, True, 'launched and connected', time.time() - started)
        if kind == 'game.start':
            detail = _start_game(ctx.skylink(), step['cell'])
            return StepResult(kind, True, detail, time.time() - started)
        if kind == 'game.console':
            ctx.skylink().call('execute_console_command', {'command': step['command']})
            return StepResult(kind, True, step['command'], time.time() - started)
        if kind == 'game.screenshot':
            out = str((base / step['out']).resolve()) if step.get('out') else ''
            reply = ctx.skylink().call('take_screenshot')
            return StepResult(kind, bool(reply.get('success')), reply.get('file', ''), time.time() - started)
        if kind == 'game.quit':
            try:
                ctx.skylink().call('execute_console_command', {'command': 'qqq'}, timeout=30)
            except MCPError:
                pass
            return StepResult(kind, True, 'quit', time.time() - started)
        if kind == 'assert':
            tool = step['tool'].split('.', 1)[-1]
            values = ctx.skylink().call(tool, step.get('args') or {}, timeout=step.get('timeout', 240))
            ok, detail = _assert(step, values)
            return StepResult(kind, ok, f'{tool}: {detail}', time.time() - started)
        return StepResult(kind, False, f'unknown step type {kind!r}', time.time() - started)
    except (KeyError, OSError, RuntimeError, MCPError) as e:
        return StepResult(kind, False, f'{type(e).__name__}: {e}', time.time() - started)


def run(path: Path, *, cfg: config_mod.Config | None = None, json_out: bool = False) -> int:
    cfg = cfg or config_mod.load()
    steps = load(path)
    ctx = Context(cfg)
    failed = False
    try:
        seen = 0
        for step in steps:
            result = execute(step, ctx, path.parent)
            if ctx.ck:
                result.warnings = ctx.ck.warning_log[seen:]
                seen = len(ctx.ck.warning_log)
            ctx.results.append(result)
            if not json_out:
                print(f"{'OK  ' if result.ok else 'FAIL'} {result.seconds:5.1f}s {result.kind}: {result.detail}")
            if not result.ok:
                failed = True
                break
    finally:
        ctx.close()
    if json_out:
        print(json.dumps({'ok': not failed, 'steps': [r.__dict__ for r in ctx.results]}, indent=2))
    return 0 if not failed else 1
