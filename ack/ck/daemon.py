"""A live, event-driven bridge to a running Creation Kit.

One long-lived process watches the CK's windows with SetWinEventHook, keeps ``ck_state.json`` current, answers the
CK's own warning dialogs the moment they appear, and runs commands sent to a local TCP port (one JSON object per
line). It prints every change as a JSON line, so a supervisor can forward the ones that matter.

    python -m ack.ck.daemon [--launch]      # start; prints READY, then EVENT / ATTENTION lines
    python -m ack.ck.ctl status            # current state (also written to ck_state.json)
    python -m ack.ck.ctl warnings          # the CK's warnings, deduplicated and grouped
    python -m ack.ck.ctl '{"cmd": "cell", "editor_id": "WhiterunBanneredMare"}'

The daemon is the only process that acts on the CK. Commands that change it are serialised by one lock, but that
lock is never held while waiting: status/windows/wait/warnings queries and the dialog notifier keep reading the CK
and writing `ck_state.json` while a load or save runs. A warning dialog raised by the CK during a load is answered
by the notifier without touching the command lock, so a command waiting on that dialog cannot deadlock.

Nothing here waits with fixed sleeps: a command blocks on a condition that window events signal.
"""
from __future__ import annotations

import ctypes
import json
import socket
import sys
import threading
import time
import traceback
from ctypes import wintypes as W
from pathlib import Path

from .. import config, win32
from . import CKError, CreationKit, capture
from .warnings import WarningLog, category

user32 = win32.user32
kernel32 = win32.kernel32

WINEVENTPROC = ctypes.WINFUNCTYPE(None, W.HANDLE, W.DWORD, W.HWND, ctypes.c_long, ctypes.c_long, W.DWORD, W.DWORD)
user32.SetWinEventHook.argtypes = [W.DWORD, W.DWORD, W.HMODULE, WINEVENTPROC, W.DWORD, W.DWORD, W.UINT]
user32.SetWinEventHook.restype = W.HANDLE
user32.UnhookWinEvent.argtypes = [W.HANDLE]
user32.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(W.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]

WINEVENT_OUTOFCONTEXT, WINEVENT_SKIPOWNPROCESS = 0x0000, 0x0002
WATCHED = (0x8000, 0x8001, 0x8002, 0x8003, 0x800C, 0x0003)  # create, destroy, show, hide, name, foreground

# Tool windows and lists that are never answered, and never mean "busy".
KNOWN = {'Warnings', 'Scene Info', 'Navmesh', 'Select Triangle', 'Cell View', 'Object Window', 'Layers',
         'Reference', 'Data', 'Object Palette'}
BUSY = {'Loading...', 'Loading Cell', 'Loading Files…', 'Saving...'}

MAX_WARNING_EVENTS = 20  # one event per new text, bounded: a warning loop must not flood the event log


def _visible(hwnd: int) -> bool:
    return bool(user32.IsWindowVisible(hwnd))


class Daemon:
    def __init__(self, cfg: config.Config):
        self.cfg = cfg
        self.ck: CreationKit | None = None
        self.lock = threading.RLock()          # snapshot, seen windows and condition; held only briefly
        self.cond = threading.Condition(self.lock)
        self.cmd_lock = threading.Lock()       # one mutating command at a time; never taken by the notifier
        self.dialog_lock = threading.Lock()    # one thread answers/dismisses dialogs at a time
        self.refresh_lock = threading.Lock()   # one reader of the CK's windows at a time (never the command lock)
        self.attach_lock = threading.Lock()    # one CreationKit handle, however many threads ask for it
        self.emit_lock = threading.Lock()      # event lines stay whole without holding the state lock
        self.wake = threading.Event()
        self.state_path = cfg.work_dir / 'ck_state.json'
        self.info_path = cfg.work_dir / 'ckd.json'
        self.events_path = cfg.work_dir / 'ck_events.jsonl'
        self.warnings = WarningLog()
        self.list_windows = None               # test seam: callable returning win32.Window-like objects
        self.is_visible = _visible             # test seam: window visibility check
        self.snapshot: dict = {}
        self._wins: dict[int, tuple] = {}
        self._answered: set[int] = set()
        self._attention: set[int] = set()
        self._warn_rows: dict[int, tuple] = {}  # last rows read from each Warnings window (read before Clear)
        self._watching = False
        self._stop = False

    # ------------------------------------------------------------------ output
    def emit(self, kind: str, **data) -> None:
        line = json.dumps({'type': kind, 't': round(time.time(), 3), **data}, ensure_ascii=False)
        with self.emit_lock:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with self.events_path.open('a', encoding='utf8') as f:
                f.write(line + '\n')
        print(('ATTENTION ' if kind == 'attention' else 'EVENT ') + line, flush=True)

    # ------------------------------------------------------------------ attach and observe
    def attach(self) -> CreationKit:
        with self.attach_lock:  # queries and a command may both find no handle; only one may build it
            if self.ck is None or not win32.process_alive(self.ck.pid):
                self.ck = CreationKit(self.cfg)
                with self.lock:
                    self._wins.clear()
                    with self.dialog_lock:
                        self._answered.clear()
                        self._attention.clear()
                        self._warn_rows.clear()
                print(f'EVENT {json.dumps({"type": "attach", "pid": self.ck.pid, "title": self.ck.title})}',
                      flush=True)
        with self.lock:
            if not self._watching:
                self._watching = True
                threading.Thread(target=self._pump, daemon=True).start()
        return self.ck

    def _on_event(self, hook, event, hwnd, obj, child, thread, when) -> None:
        if not hwnd:
            return
        try:
            if win32.window_pid(hwnd) == (self.ck.pid if self.ck else -1):
                self.wake.set()
        except OSError:
            pass

    def _pump(self) -> None:
        """The thread that owns the WinEventHook hooks; it must pump messages for them to fire."""
        self._proc = WINEVENTPROC(self._on_event)
        hooks = [user32.SetWinEventHook(e, e, None, self._proc, 0, 0,
                                        WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS) for e in WATCHED]
        msg = W.MSG()
        while not self._stop and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        for h in hooks:
            if h:
                user32.UnhookWinEvent(h)

    def _notifier(self) -> None:
        while not self._stop:
            self.wake.wait(0.5)
            self.wake.clear()
            # Never take cmd_lock here: a warning the running command is waiting on would otherwise deadlock the
            # daemon until the command timed out. Dialog answering uses dialog_lock only.
            try:
                if self.ck is not None:
                    self._handle_dialogs()
            except Exception:
                traceback.print_exc()
            try:
                self.refresh()
            except Exception:
                traceback.print_exc()

    # ------------------------------------------------------------------ state
    def _window_list(self) -> list:
        """Every top-level window of the CK (the test seam replaces this with a fake list)."""
        if self.list_windows is not None:
            return self.list_windows()
        if self.ck is None:
            return []
        return win32.process_windows(self.ck.pid, visible_only=False)

    def dialogs(self) -> list[dict]:
        out = []
        for w in self._window_list():
            if w.cls != '#32770' or not self.is_visible(w.hwnd):
                continue
            out.append({'hwnd': w.hwnd, 'title': w.title,
                        'texts': [t for t in w.texts if t.strip()],
                        'buttons': [b.text.replace('&', '') for b in w.buttons],
                        'enabled': bool(user32.IsWindowEnabled(w.hwnd))})
        return out

    def refresh(self) -> dict:
        """Read the CK and publish a snapshot. The state lock is only held to publish, so this keeps working
        while a command holds the command lock (and the notifier's refresh never waits for such a command)."""
        with self.refresh_lock:
            ck = self.ck
            if ck is None:
                try:
                    ck = self.attach()
                except CKError:
                    snap = {'running': False, 'dialogs': [], 'windows': [],
                            'warnings': self.warnings.summary(), 'updated': round(time.time(), 3)}
                    with self.lock:
                        self.snapshot = snap
                        self._write_state()
                    return snap
            if not win32.process_alive(ck.pid):
                self.emit('exited', pid=ck.pid)
                with self.lock:
                    if self.ck is ck:  # a command may have closed or replaced it while we read
                        self.ck = None
                        self.snapshot = {}
                        self._write_state()
                return {}
            self._handle_dialogs()
            st = ck.status()
            active = ck.active_file()
            plugin = {}
            if active:
                path = self.cfg.data_path(active)
                try:
                    s = path.stat()
                    plugin = {'name': active, 'mtime': s.st_mtime_ns, 'size': s.st_size}
                except OSError:
                    plugin = {'name': active}
            windows = []
            for w in self._window_list():
                if self.is_visible(w.hwnd):
                    windows.append({'hwnd': w.hwnd, 'cls': w.cls, 'title': w.title})
            snap = {
                'pid': ck.pid,
                'title': ck.title,
                'active_file': active,
                'plugin': plugin,
                'render': win32._text(ck.render),
                'cell': st.cell,
                'selection': st.selection,
                'camera': st.camera,
                'status': st.raw,
                'dialogs': self.dialogs(),
                'windows': windows,
                'idle': self._is_idle(),
                'warnings': self.warnings.summary(),
                'updated': round(time.time(), 3),
            }
            with self.lock:
                if self.ck is not ck:
                    return self.snapshot  # closed or replaced while we were reading it
                self._emit_changes(snap)
                self.snapshot = snap
                self._write_state()
            return snap

    def _emit_changes(self, snap: dict) -> None:
        old = self.snapshot
        dialogs = {d['hwnd']: d for d in snap['dialogs']}
        before = {d['hwnd']: d for d in old.get('dialogs', [])}
        for h, d in dialogs.items():
            if h not in before:
                self.emit('dialog', **{k: v for k, v in d.items() if k != 'enabled'})
            elif before[h]['texts'] != d['texts']:
                self.emit('dialog_text', **{k: v for k, v in d.items() if k != 'enabled'})
        for h, d in before.items():
            if h not in dialogs:
                self.emit('dialog_closed', title=d['title'])
        for key in ('title', 'render', 'cell', 'selection', 'active_file'):
            if snap[key] != old.get(key) and not (key == 'title' and not old):
                self.emit(key, value=snap[key])
        ws = {w['hwnd']: w for w in snap['windows']}
        for h, w in ws.items():
            if h not in self._wins:
                self.emit('window', **{k: v for k, v in w.items() if k != 'hwnd'})
        self._wins = {h: (w['cls'], w['title']) for h, w in ws.items()}
        self.cond.notify_all()

    def _write_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.snapshot, indent=1, ensure_ascii=False), encoding='utf8')
        tmp.replace(self.state_path)

    def _is_idle(self) -> bool:
        for w in self._window_list():
            if w.cls == '#32770' and self.is_visible(w.hwnd) and w.title and w.title not in KNOWN \
                    and w.title not in BUSY:
                return False
        return not self.ck or bool(user32.IsWindowEnabled(self.ck.main))

    @staticmethod
    def _flat(hwnd: int) -> bool:
        """Whether the middle of a window is one flat colour (a dialog covering it, or nothing drawn)."""
        rect = W.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)) or rect.right < 64 or rect.bottom < 64:
            return True
        pt = W.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        w, h = rect.right, rect.bottom
        _, _, px = capture.grab_screen(pt.x, pt.y, w, h)
        values = []
        for gy in range(h * 2 // 5, h * 3 // 5, max(1, h // 40)):
            for gx in range(w * 2 // 5, w * 3 // 5, max(1, w // 40)):
                o = 4 * (gy * w + gx)
                values.append((px[o] + px[o + 1] + px[o + 2]) / 3)
        if not values:
            return True
        mean = sum(values) / len(values)
        variance = sum((v - mean) ** 2 for v in values) / len(values)
        return variance < 64  # std below 8 levels: no subject texture in the middle of the view

    @staticmethod
    def _lit(hwnd: int) -> bool:
        """Whether a window shows anything but black right now (the CK must be in front, as after a capture)."""
        rect = W.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)) or rect.right < 8 or rect.bottom < 8:
            return False
        pt = W.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        _, _, px = capture.grab_screen(pt.x, pt.y, rect.right, rect.bottom)
        lit = 0
        for gy in range(1, 16):
            for gx in range(1, 16):
                o = 4 * ((rect.bottom * gy // 16) * rect.right + (rect.right * gx // 16))
                if max(px[o], px[o + 1], px[o + 2]) > 24:
                    lit += 1
        return lit >= 3

    def _handle_dialogs(self) -> None:
        """Answer what only needs dismissing, at once: the CK's warnings and its first-run source prompt. Anything
        else that blocks is reported as ATTENTION and left for a person (or an explicit answer command).

        This is the notifier's path, so it takes dialog_lock only: never cmd_lock, or a warning raised while a
        command waits inside the CK would deadlock the daemon.
        """
        if self.ck is None:
            return
        with self.dialog_lock:
            ck = self.ck
            if ck is None:
                return
            present = set()
            for w in self._window_list():
                present.add(w.hwnd)
                hidden_warnings = w.cls == '#32770' and w.title == 'Warnings' and not self.is_visible(w.hwnd)
                if w.cls != '#32770' or w.hwnd in self._answered:
                    continue
                if not self.is_visible(w.hwnd) and not hidden_warnings:
                    continue
                if hidden_warnings:
                    # We hid it after reading its rows; keep reading new rows it collects, then hide it again.
                    self._answered.discard(w.hwnd)
                title, texts = w.title, [t for t in w.texts if t.strip()]
                if title == 'Warning':
                    # The modal box repeats the same message once per cell/save; the log deduplicates.
                    self._note_warnings(texts)
                    for button in ('Yes to all', 'Yes', 'OK'):
                        if button in [b.text.replace('&', '') for b in w.buttons]:
                            self._answered.add(w.hwnd)
                            try:
                                ck.press(w.hwnd, button)
                            except CKError:
                                self._answered.discard(w.hwnd)
                                continue
                            self.emit('answered', title=title, texts=texts, button=button)
                            break
                elif title == 'Warnings':
                    self._collect_warnings_window(ck, w, texts)
                elif title == 'Script Source Extraction':
                    self._answered.add(w.hwnd)
                    ck.press(w.hwnd, 'No')
                    self.emit('answered', title=title, texts=texts, button='No')
                elif title not in KNOWN and title not in BUSY and title and w.hwnd not in self._attention:
                    self._attention.add(w.hwnd)
                    self.emit('attention', title=title, texts=texts,
                              buttons=[b.text.replace('&', '') for b in w.buttons],
                              hint='unknown dialog left open: inspect it (shot --main) and answer explicitly')
            for hwnd in list(self._warn_rows):
                if hwnd not in present:  # the window closed; a reused hwnd starts clean
                    self._warn_rows.pop(hwnd, None)

    @staticmethod
    def _listview_texts(ck, w) -> list[str]:
        """Rows of a window's SysListView32, read from the CK's process; [] when that cannot be done."""
        for c in w.controls:
            if c.cls != 'SysListView32':
                continue
            try:
                remote = ck.remote
                return [text for text in (remote.lv_text(c.hwnd, i) for i in range(remote.lv_count(c.hwnd)))
                        if text.strip()]
            except Exception:
                # The cross-process list helpers are best effort: an unreadable list must not stop the daemon.
                return []
        return []

    def _collect_warnings_window(self, ck, w, texts: list[str]) -> None:
        """Read the docked Warnings window's rows, then press Clear - in that order, because the dialog's static
        text is usually just '...' and the rows are the only copy of what the CK reported."""
        rows = self._listview_texts(ck, w)
        if rows:
            self._note_warnings(rows)
        else:
            # Nothing readable: fall back to whatever the window itself shows (degraded but never lost silently).
            self._note_warnings([t for t in texts if t.strip() and t.strip() != '...'])
        seen = self._warn_rows.get(w.hwnd)
        if not rows and seen is not None:
            return  # cleared already and nothing new; do not click Clear in a loop
        self._warn_rows[w.hwnd] = tuple(rows)
        if 'Clear' not in [b.text.replace('&', '') for b in w.buttons]:
            return
        try:
            ck.press(w.hwnd, 'Clear')
        except CKError:
            return
        # Clear empties the list but leaves this modeless window on screen, where it covers the render window and
        # every capture copies it. Its rows were read above, so hiding it loses nothing.
        user32.ShowWindow(w.hwnd, 0)  # SW_HIDE
        self.emit('answered', title=w.title, texts=rows, button='Clear')

    def _note_warnings(self, lines) -> list[str]:
        """Record new warning texts and emit one event per new unique text, bounded per call."""
        new = self.warnings.ingest_many(lines)
        for text in new[:MAX_WARNING_EVENTS]:
            self.emit('warning', text=text, group=category(text))
        if len(new) > MAX_WARNING_EVENTS:
            self.emit('warnings_more', count=len(new) - MAX_WARNING_EVENTS)
        return new

    # ------------------------------------------------------------------ commands
    def command(self, cmd: dict) -> dict:
        name = str(cmd.get('cmd', '')).lower()
        if name == 'shutdown':
            self._stop = True
            return {'ok': True, 'shutdown': True}
        if name in ('status', 'state', ''):
            return {'ok': True, 'state': self.refresh()}
        if name == 'windows':
            snap = self.refresh()
            return {'ok': True, 'windows': snap.get('windows', []), 'dialogs': snap.get('dialogs', [])}
        if name == 'wait':
            return self._wait(cmd)
        if name == 'answer':
            return self._answer(cmd)
        if name == 'warnings':
            return self._warnings_cmd(cmd)
        # Everything below changes the CK. Serialised by cmd_lock, which the notifier never takes: a warning
        # raised while this waits inside the CK is still answered, and status/wait keep seeing the state.
        with self.cmd_lock:
            self.warnings.mark()
            try:
                return self._run(name, cmd)
            finally:
                self._emit_warning_report(name)

    def _run(self, name: str, cmd: dict) -> dict:
        if name == 'launch':
            if not win32.pids_of(self.cfg.game.ck_exe):
                self.ck = CreationKit.launch(cfg=self.cfg)
            self.attach()
            return {'ok': True, 'state': self.refresh()}
        ck = self.attach()
        if name == 'close':
            result = ck.close(force=bool(cmd.get('force')))
            with self.lock:
                self.ck = None
                self.snapshot = {}
                self._write_state()
            return {'ok': True, 'outcome': result.outcome, 'events': result.events}
        elif name == 'load':
            events = ck.load(list(cmd['plugins']), cmd.get('active'))
            return {'ok': True, 'title': ck.title, 'events': events}
        elif name == 'cell':
            ck.open_cell(cmd['editor_id'], float(cmd.get('timeout', 300)))
        elif name == 'worldspaces':
            return {'ok': True, 'worldspaces': ck.worldspaces()}
        elif name == 'exterior':
            ck.open_exterior(cmd['worldspace'], int(cmd.get('x', 0)), int(cmd.get('y', 0)),
                             float(cmd.get('timeout', 300)))
            return {'ok': True, 'cell': ck.status().cell}
        elif name == 'arrange':
            ck.arrange(tuple(cmd['region']) if cmd.get('region') else None)
        elif name == 'menu':
            ck.menu(cmd['path'])
        elif name == 'refs':
            return {'ok': True, 'refs': ck.references()}
        elif name == 'select':
            ck.focus()
            ck.select(cmd['ref'])
            return {'ok': True, 'selection': ck.status().selection}
        elif name == 'ref':
            d = ck.read_reference(cmd['ref']) if not any(k in cmd for k in ('position', 'rotation', 'scale')) \
                else ck.edit_reference(cmd['ref'], cmd.get('position'), cmd.get('rotation'), cmd.get('scale'))
            return {'ok': True, 'ref': {'editor_id': d.editor_id, 'position': d.position,
                                        'rotation': d.rotation, 'scale': d.scale}}
        elif name == 'place':
            d = ck.place(cmd['base'], cmd.get('editor_id'), cmd.get('position'), cmd.get('rotation'),
                         cmd.get('scale'))
            return {'ok': True, 'ref': {'editor_id': d.editor_id, 'position': d.position,
                                        'rotation': d.rotation, 'scale': d.scale}}
        elif name == 'delete':
            ck.delete(cmd['ref'])
        elif name == 'save':
            r = ck.save(cmd.get('plugin'), cmd.get('masters'))
            return {'ok': bool(r.ok), 'written': r.written, 'plugin': r.plugin,
                    'report': r.report.summary() if r.report else None, 'events': r.events}
        elif name == 'shot':
            p = ck.screenshot(cmd.get('path', str(self.cfg.work_dir / 'ck.png')),
                              'main' if cmd.get('main') else 'render')
            target = ck.main if cmd.get('main') else ck.render
            return {'ok': True, 'path': str(p), 'black': not self._lit(target), 'flat': self._flat(target)}
        elif name == 'camera':
            return {'ok': True, 'camera': ck.camera()}
        elif name == 'bright':
            return {'ok': True, 'bright': ck.set_bright(bool(cmd.get('on', True)))}
        elif name == 'look':
            ck.focus()
            pivot = ck.look(float(cmd['yaw']), float(cmd['pitch']), cmd.get('distance'))
            return {'ok': True, 'pivot': pivot, 'camera': ck.camera()}
        elif name == 'zoom':
            ck.focus()
            ck.zoom(int(cmd['clicks']))
        elif name == 'pan':
            ck.focus()
            ck.pan(float(cmd['dx']), float(cmd['dy']))
        elif name == 'orbit':
            ck.focus()
            ck.orbit(float(cmd['dx']), float(cmd['dy']))
        elif name == 'navmesh':
            return {'ok': True, 'events': ck.generate_navmesh(float(cmd.get('timeout', 2400)))}
        else:
            raise CKError(f'unknown command {name!r}')
        return {'ok': True, 'state': self.refresh()}

    def _emit_warning_report(self, name: str) -> None:
        """One event per finished command, carrying what the CK warned about during it (since the mark)."""
        self.emit('warning_report', cmd=name, **self.warnings.summary())

    def _warnings_cmd(self, cmd: dict) -> dict:
        if cmd.get('full'):
            path = Path(cmd.get('path') or (self.cfg.work_dir / 'ck_warnings.json'))
            self.warnings.write(path)
            return {'ok': True, 'path': str(path), 'warnings': self.warnings.summary()}
        return {'ok': True, 'warnings': self.warnings.summary()}

    def _wait(self, cmd: dict) -> dict:
        until = cmd.get('until', 'idle')
        timeout = float(cmd.get('timeout', 120))
        end = time.time() + timeout
        while True:
            snap = self.refresh()
            if until == 'idle' and snap.get('idle'):
                return {'ok': True, 'state': snap}
            if until == 'cell' and snap.get('cell', '').replace('_', '') == cmd.get('value', '').replace('_', ''):
                return {'ok': True, 'state': snap}
            if until == 'dialog' and any(d['title'] == cmd.get('value') for d in snap.get('dialogs', [])):
                return {'ok': True, 'state': snap}
            if until == 'gone' and not any(d['title'] == cmd.get('value') for d in snap.get('dialogs', [])):
                return {'ok': True, 'state': snap}
            left = end - time.time()
            if left <= 0:
                raise CKError(f'wait {until} {cmd.get("value", "")}: still not true after {timeout}s; '
                              f'dialogs: {[d["title"] for d in snap.get("dialogs", [])]}')
            with self.cond:
                self.cond.wait(min(left, 1.0))

    def _answer(self, cmd: dict) -> dict:
        """Answer an unknown dialog the user named. Never waits for cmd_lock: this is how a dialog that blocks a
        running command gets resolved."""
        ck = self.attach()
        hwnd = int(cmd['hwnd'])
        with self.dialog_lock:
            ck.press(hwnd, cmd['button'])
            self._answered.add(hwnd)
        return {'ok': True, 'answered': {'hwnd': hwnd, 'button': cmd['button']}}


def _serve_connection(daemon: Daemon, conn: socket.socket) -> None:
    """One request per connection. Each runs on its own thread, so a long command cannot queue the next status
    query; mutating commands still serialise on Daemon.cmd_lock."""
    with conn:
        buf = b''
        while not buf.endswith(b'\n'):
            chunk = conn.recv(65536)
            if not chunk:
                break
            buf += chunk
        try:
            cmd = json.loads(buf.decode('utf8') or '{}')
            reply = daemon.command(cmd)
        except Exception as e:
            reply = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
            traceback.print_exc()
        try:
            conn.sendall((json.dumps(reply, ensure_ascii=False) + '\n').encode('utf8'))
        except OSError:
            pass


def serve(cfg: config.Config, launch: bool = False) -> None:
    daemon = Daemon(cfg)
    if launch and not win32.pids_of(cfg.game.ck_exe):
        daemon.ck = CreationKit.launch(cfg=cfg)
    try:
        daemon.attach()
    except CKError as e:
        print(f'EVENT {json.dumps({"type": "waiting", "message": str(e)})}', flush=True)
    daemon.refresh()
    threading.Thread(target=daemon._notifier, daemon=True).start()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(('127.0.0.1', 0))
    sock.listen(4)
    port = sock.getsockname()[1]
    pid = daemon.ck.pid if daemon.ck else None
    daemon.info_path.parent.mkdir(parents=True, exist_ok=True)
    daemon.info_path.write_text(json.dumps({'pid': pid, 'port': port}), encoding='utf8')
    print(f'READY {json.dumps({"port": port, "pid": pid, "state": str(daemon.state_path)})}', flush=True)
    sock.settimeout(0.5)  # so a shutdown command is noticed while accept() waits for the next caller
    try:
        while not daemon._stop:
            try:
                conn, _addr = sock.accept()
            except socket.timeout:
                continue
            threading.Thread(target=_serve_connection, args=(daemon, conn), daemon=True).start()
    finally:
        sock.close()
        daemon.info_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    cfg = config.load()
    try:
        serve(cfg, launch='--launch' in argv)
    except (CKError, OSError) as e:
        print(f'ERROR {e}', flush=True)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
