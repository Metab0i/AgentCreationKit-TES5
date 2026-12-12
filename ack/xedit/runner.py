"""Run an xEdit script unattended.

1. Render a script template (target plugin + output folder) into xEdit's Edit Scripts folder.
2. Write a plugin list so xEdit loads exactly the target and its masters (-P:), never the user's plugins.txt.
3. Launch xEdit with -autoload -script -autoexit and watch its windows with an allowlist DialogWatcher.
4. When the script writes DONE.txt: save runs close xEdit normally, which makes it save changed plugins
   (in script mode it does so without asking, keeping a copy in Data/SSEEdit Backups); read-only runs
   terminate it, which can never write anything.
5. Return a report: outcome, dialogs acted on, unknown dialogs captured (with screenshots), output files.

A run never clicks anything that isn't in rules.json. If an unknown dialog blocks progress, the run times
out, xEdit is terminated (nothing saved), and the captured dialog is in the report for review.

With "mo2" in config.local.json, xEdit is started through Mod Organizer 2 so it sees the profile's mods (ack/mo2.py);
the run then follows xEdit's own process, not MO2's.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from .. import config as cfg_mod
from .. import win32
from .dialogs import DialogWatcher

SCRIPTS = Path(__file__).with_name('scripts')


class Refused(RuntimeError):
    """The run was not started because it could not be done safely."""


@dataclass
class RunReport:
    script: str
    target: str
    save: bool
    out_dir: str
    outcome: str = 'pending'        # done | script_error | save_error | error_dialog | timeout | crashed | not_started
    seconds: float = 0.0
    exit_code: int | None = None
    events: list = field(default_factory=list)
    unknown_dialogs: list = field(default_factory=list)
    outputs: list = field(default_factory=list)
    saved_to: str = ''              # save runs: where the target plugin is now (under MO2: which mod, or overwrite)
    failure: str = ''               # the error xEdit showed, when a known error dialog stopped the run
    unsaved: list = field(default_factory=list)  # <plugin>.save.<time> files a failed save left, moved here
    fragment_flags: int = 0          # quest fragments the post-save pass completed (flag + log entry)
    errors: list = field(default_factory=list)   # the script's ERROR lines, in order (first few reported)
    applied: int = 0                 # spec operations the script completed without an error
    expected: int = 0                # ref/refx/set/new operations the SPEC asked for

    def summary(self) -> str:
        lines = [f'{self.script} on {self.target}: {self.outcome} in {self.seconds:.0f}s (save={self.save})']
        for e in self.events:
            lines.append(f'  [{e["kind"]}] {e["title"]!r} ({e["cls"]}) {e["rule"] or ""} {e["detail"]}')
        if self.failure:
            lines.append(f'  xEdit showed: {self.failure}')
        for u in self.unsaved:
            lines.append(f'  the save did not replace the plugin: its result was left as {u["name"]}, moved to {u["moved_to"]} '
                         f'(the plugin itself is unchanged)')
        if self.unknown_dialogs:
            lines.append(f'  {len(self.unknown_dialogs)} unknown dialog(s) captured in {self.out_dir} - review and add rules')
        lines.append(f'  outputs: {", ".join(self.outputs) or "none"}')
        if self.saved_to:
            lines.append(f'  plugin: {self.saved_to}')
        if self.outcome == 'verify_error':
            lines.append(f'  VERIFY: the spec asked for {self.expected} operation(s), the script applied {self.applied}; '
                         f'the plugin is as xEdit saved it and was not touched further')
            for e in self.errors[:5]:
                lines.append(f'    {e}')
            if len(self.errors) > 5:
                lines.append(f'    ... and {len(self.errors) - 5} more error(s)')
        elif self.expected and self.errors:
            lines.append(f'  {len(self.errors)} script error(s) (not a save run, nothing was written):')
            for e in self.errors[:3]:
                lines.append(f'    {e}')
        if self.outcome == 'not_started':
            lines.append('  xEdit did not start: through MO2, check that MO2 opens this instance and profile '
                         '(python -m ack doctor), and look for a message from MO2 on screen')
        if self.outcome in ('script_error', 'save_error'):
            log = Path(self.out_dir) / 'xedit_log.txt'
            lines += ['  xEdit log (end):'] + ['    ' + l for l in log.read_text(encoding='utf8').splitlines()[-4:]]
        return '\n'.join(lines)


def messages_text(main_hwnd: int) -> str:
    """Text of xEdit's Messages pane (a TMemo on the main window)."""
    memos = [c for c in win32.child_controls(main_hwnd) if c.cls == 'TMemo']
    return max((win32.control_text(m.hwnd) for m in memos), key=len, default='')


def _plugin_list(masters: list[str], target: str, after: list[str] | None = None) -> str:
    lines = ['# Generated by AgentCreationKit for one xEdit run']
    lines += ['*' + m for m in masters] + ['*' + target] + ['*' + a for a in (after or [])]
    return '\n'.join(lines) + '\n'


_RESULT_SUMMARY = re.compile(r'^(\d+) operations, (\d+) errors(?:, (\d+) applied)?$')
_ERROR_PREFIX = 'ERROR  '
_VERIFIED_OPS = ('ref', 'refx', 'set', 'new')
_VMAD_OPS = ('fragment', 'ifragment', 'qstage')


def _script_counts(out: Path) -> tuple[int, list[str]]:
    """Operations the script completed and its ERROR lines, from the run's result.txt.

    build.pas reports "N operations, M errors, K applied", where K counts operations that finished without an
    error (an operation already matching the spec still counts: re-runs are idempotent). A script that does not
    report the third number falls back to its operation count, which is what older bundles wrote."""
    applied, errors = 0, []
    path = out / 'result.txt'
    if not path.exists():
        return applied, errors
    for line in path.read_text(encoding='utf8', errors='replace').splitlines():
        m = _RESULT_SUMMARY.match(line)
        if m:
            applied = int(m.group(3)) if m.group(3) is not None else int(m.group(1))
        elif line.startswith(_ERROR_PREFIX):
            errors.append(line[len(_ERROR_PREFIX):].strip())
    return applied, errors


def _spec_plan(spec: str) -> tuple[int, bool, list[tuple[str, int, str]]]:
    """What the SPEC asks for: its ref/refx/set/new count, whether it has quest VMAD operations, and its qstage
    log entries. Read-only: nothing in the plugin is changed to work out whether the run succeeded."""
    expected, vmad, entries = 0, False, []
    if not spec:
        return expected, vmad, entries
    path = Path(spec)
    if not path.exists():
        return expected, vmad, entries
    for line in path.read_text(encoding='utf8').splitlines():
        text = line.strip()
        if not text or text.startswith('#'):
            continue
        parts = [x.strip() for x in text.split('|')]
        op = parts[0]
        if op in _VERIFIED_OPS:
            expected += 1
        elif op in _VMAD_OPS:
            vmad = True
        if op == 'qstage' and len(parts) >= 4 and parts[3]:
            try:
                entries.append((parts[1], int(parts[2]), parts[3]))
            except ValueError:
                pass  # the script reports the bad stage index itself
    return expected, vmad, entries


class _Process:
    """xEdit's process: the one ack started, or (through MO2) one found by its exe name."""

    def __init__(self, popen: subprocess.Popen | None = None, pid: int | None = None):
        self.popen, self.pid = popen, popen.pid if popen else pid

    def poll(self):
        if self.popen:
            return self.popen.poll()
        return None if win32.process_alive(self.pid) else -1

    def kill(self):
        if self.popen:
            self.popen.kill()
            self.popen.wait(10)
        else:
            win32.kill(self.pid)

    @property
    def returncode(self):
        return self.popen.returncode if self.popen else None


def _started_by_mo2(exe_name: str, before: set[int], timeout: float) -> _Process | None:
    """The xEdit MO2 starts: a new process with xEdit's exe name. MO2 may hand the command to an MO2 that is
    already open and exit at once, so its own process says nothing."""
    end = time.time() + timeout
    while time.time() < end:
        new = [p for p in win32.pids_of(exe_name) if p not in before]
        if new:
            return _Process(pid=new[0])
        time.sleep(0.5)
    return None


def _where(cfg: cfg_mod.Config, target: str) -> str:
    if not cfg.mo2:
        return str(cfg.data_path(target))
    found = cfg.mo2.origin(target)
    if not found:
        return 'not found'
    where, path = found
    note = ' - MO2 overwrite: move it into its mod folder' if where == 'overwrite' else ''
    return f'{path} ({where}){note}'


def _move_unsaved(plugins: list[str], cfg: cfg_mod.Config, since: float, out: Path) -> list[dict]:
    """xEdit saves a plugin as <plugin>.save.<time> and then renames it over the plugin. When the rename fails (the
    game holds the plugin open) the .save file stays in Data, where it does nothing but confuse. Move the ones this
    run made into its folder (unsaved/): the edit is kept, Data is as it was."""
    moved = []
    for name in plugins:
        for target in cfg.write_targets(name):
            for f in target.parent.glob(target.name + '.save.*') if target.parent.exists() else []:
                if f.stat().st_mtime < since - 5:
                    continue  # not this run's
                dest = out / 'unsaved' / f.name
                dest.parent.mkdir(exist_ok=True)
                shutil.move(str(f), dest)
                moved.append({'name': f.name, 'from': str(f.parent), 'moved_to': str(dest)})
    return moved


def run(script: str, target: str, *, save: bool = False, masters: list[str] | None = None,
        timeout: float = 900, params: dict[str, str] | None = None, also_load: list[str] | None = None,
        cfg: cfg_mod.Config | None = None) -> RunReport:
    """also_load: extra plugins loaded after the target (e.g. add-ons that use the target as a master).
    masters: plugins loaded before the target (default: the game's official masters)."""
    cfg = cfg or cfg_mod.load()
    if save:
        from ..ck.lifecycle import save_blocker
        blocker = save_blocker([target] + list(also_load or []), cfg)
        if blocker:
            raise Refused(blocker)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    # A bundled script name, or a path to a project's own .pas template (e.g. kept in the mod's repo).
    script_path = Path(script) if script.lower().endswith('.pas') else SCRIPTS / f'{script}.pas'
    script = script_path.stem
    out = (cfg.work_dir / f'{stamp}-{script}').resolve()
    out.mkdir(parents=True, exist_ok=True)
    out_str = str(out) + '\\'

    # 1. script
    template = script_path.read_text(encoding='utf8')
    if "'" in target or "'" in out_str:
        raise ValueError('Paths containing quotes are not supported in Pascal string constants')
    rendered = template.replace('{{TARGET}}', target).replace('{{OUT}}', out_str)
    for key, value in (params or {}).items():
        if "'" in value:
            raise ValueError(f'parameter {key} contains a quote')
        rendered = rendered.replace('{{' + key + '}}', value)
    missing = sorted(set(re.findall(r'\{\{(\w+)\}\}', rendered)))
    if missing:
        raise ValueError(f'script {script_path.name} needs --param for: {", ".join(missing)}')
    script_name = f'ACK_{script}.pas'
    (cfg.xedit_scripts_dir / script_name).write_text(rendered, encoding='utf8')

    # 2. plugin list
    plugins = out / 'plugins.txt'
    plugins.write_text(_plugin_list(masters or list(cfg.game.masters), target, also_load), encoding='utf8')

    report = RunReport(script, target, save, str(out))
    args = ['-IKnowWhatImDoing', f'-P:{plugins}', '-autoload', f'-script:{script_name}', '-autoexit']
    if cfg.xedit_exe.name.lower() != cfg.game.xedit_exe.lower():
        args.insert(0, cfg.game.xedit_mode)  # a generic xEdit.exe picks the game from its name otherwise
    command = cfg.command(cfg.xedit_exe, args, cfg.xedit_exe.parent)
    (out / 'command.txt').write_text(subprocess.list2cmdline(command), encoding='utf8')

    # 3. launch + watch
    t0 = time.time()
    before = set(win32.pids_of(cfg.xedit_exe.name)) if cfg.mo2 else set()
    launcher = subprocess.Popen(command, cwd=str(cfg.xedit_exe.parent))
    proc = _Process(launcher) if not cfg.mo2 else _started_by_mo2(cfg.xedit_exe.name, before, timeout=120)
    if proc is None:
        report.outcome, report.seconds = 'not_started', time.time() - t0
        (out / 'report.json').write_text(json.dumps(asdict(report), indent=1), encoding='utf8')
        return report
    watcher = DialogWatcher(proc.pid, out, save)
    done_file = out / 'DONE.txt'
    close_sent = False
    next_log_check = 0.0
    try:
        while proc.poll() is None:
            watcher.poll()
            # A script error only shows up in xEdit's Messages pane: read it so the run fails at once
            # instead of waiting for the timeout.
            # A plugin that cannot be written shows up there too, after the close, and xEdit then just sits.
            if watcher.main_hwnd and (not done_file.exists() or close_sent) and time.time() > next_log_check:
                next_log_check = time.time() + 2.0
                log = messages_text(watcher.main_hwnd)
                failure = ('script_error' if 'Aborted: Applying script' in log
                           else 'save_error' if 'Error saving' in log else None)
                if failure:
                    report.outcome = failure
                    (out / 'xedit_log.txt').write_text('\n'.join(log.splitlines()[-40:]), encoding='utf8')
                    break
            if watcher.failure:
                # a known error dialog (rules.json, 'fail:'): left untouched; stop xEdit instead of waiting for
                # someone to close it (a failed save used to sit there until the timeout, then read as done)
                report.outcome, report.failure = watcher.failure, watcher.failure_text
                break
            if done_file.exists() and not close_sent:
                time.sleep(1.0)  # let xEdit finish writing / return from the script
                if not save:
                    # xEdit in script mode saves changed plugins automatically on a normal close, with no
                    # prompt. Terminating is the only way to guarantee a read-only run writes nothing.
                    proc.kill()
                elif watcher.main_hwnd:
                    win32.close(watcher.main_hwnd)  # normal close: xEdit saves the changed plugins
                close_sent = True
            if time.time() - t0 > timeout:
                report.outcome = 'timeout'
                # Script errors appear only in xEdit's Messages pane, not as dialogs: keep a picture of it.
                if watcher.main_hwnd:
                    shot = win32.screenshot_bmp(watcher.main_hwnd)
                    if shot:
                        (out / 'timeout_main_window.bmp').write_bytes(shot)
                break
            time.sleep(0.4)
    finally:
        if proc.poll() is None:
            proc.kill()
    report.seconds = time.time() - t0
    report.exit_code = proc.returncode
    if report.outcome == 'pending':
        report.outcome = 'done' if done_file.exists() else 'crashed'
    report.events = [asdict(e) for e in watcher.events]
    report.unknown_dialogs = [asdict(e) for e in watcher.unknown]

    # The script only writes its result.txt; the counts decide whether the run did what the spec asked. A save
    # that wrote some of it is still a failure: the plugin stays exactly as xEdit saved it (nothing here edits it)
    # and the run exits 1, so a broken layout is never reported as success.
    spec = (params or {}).get('SPEC', '')
    report.expected, wants_vmad, entries = _spec_plan(spec)
    report.applied, report.errors = _script_counts(out)
    if save and report.outcome == 'done' and (report.errors or report.applied < report.expected):
        report.outcome = 'verify_error'
        report.exit_code = 1

    # The VMAD post-save pass is only for specs that author quest VMAD (xEdit's fragment array + the one flag byte
    # it cannot address). A plain ref build must not touch VMAD at all.
    if save and report.outcome == 'done' and wants_vmad:
        try:
            from ..plugin.vmad import add_quest_log_entries, fix_quest_fragments
            if entries:
                report.fragment_flags = add_quest_log_entries(cfg.data_path(target), entries) or report.fragment_flags
            report.fragment_flags = fix_quest_fragments(cfg.data_path(target)) or report.fragment_flags
        except Exception as e:  # a fragment-less plugin is fine; only report a real failure
            report.failure = f'fragment flag fix failed: {e}'
    if save:
        report.unsaved = _move_unsaved([target] + list(also_load or []), cfg, t0, out)
        if report.unsaved and report.outcome == 'done':
            report.outcome = 'save_error'
        report.saved_to = _where(cfg, target)
    report.outputs = sorted(p.name for p in out.iterdir() if p.suffix in ('.txt',) and p.name not in ('plugins.txt', 'command.txt'))
    (out / 'report.json').write_text(json.dumps(asdict(report), indent=1), encoding='utf8')
    return report
