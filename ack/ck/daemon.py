"""A live, event-driven bridge to a running Creation Kit.

One long-lived process watches the CK's windows with SetWinEventHook, keeps ``ck_state.json`` current, answers the
CK's own warning dialogs the moment they appear, and runs commands sent to a local TCP port (one JSON object per
line). It prints every change as a JSON line, so a supervisor can forward the ones that matter.

    python -m ack.ck.daemon [--launch]      # start; prints READY, then EVENT / ATTENTION lines
    python -m ack.ck.ctl status            # current state (also written to ck_state.json)
    python -m ack.ck.ctl '{"cmd": "cell", "editor_id": "WhiterunBanneredMare"}'

The daemon is the only process that acts on the CK: commands run in order, and dialog answers never race them.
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
from . import CKError, CreationKit
from .session import _top_windows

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


def _visible(hwnd: int) -> bool:
    return bool(user32.IsWindowVisible(hwnd))


class Daemon:
    def __init__(self, cfg: config.Config):
        self.cfg = cfg
        self.ck: CreationKit | None = None
        self.lock = threading.RLock()          # commands act on the CK; the observer only reads under it
        self.cond = threading.Condition(self.lock)
        self.wake = threading.Event()
        self.state_path = cfg.work_dir / 'ck_state.json'
        self.info_path = cfg.work_dir / 'ckd.json'
        self.events_path = cfg.work_dir / 'ck_events.jsonl'
        self.snapshot: dict = {}
        self._wins: dict[int, tuple] = {}
        self._answered: set[int] = set()
        self._attention: set[int] = set()
        self._watching = False
        self._stop = False

    # ------------------------------------------------------------------ output
    def emit(self, kind: str, **data) -> None:
        line = json.dumps({'type': kind, 't': round(time.time(), 3), **data}, ensure_ascii=False)
        with self.lock:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with self.events_path.open('a', encoding='utf8') as f:
                f.write(line + '\n')
        print(('ATTENTION ' if kind == 'attention' else 'EVENT ') + line, flush=True)

    # ------------------------------------------------------------------ attach and observe
    def attach(self) -> CreationKit:
        if self.ck is None or not win32.process_alive(self.ck.pid):
            self.ck = CreationKit(self.cfg)
            self._wins.clear()
            self._answered.clear()
            self._attention.clear()
            print(f'EVENT {json.dumps({"type": "attach", "pid": self.ck.pid, "title": self.ck.title})}',
                  flush=True)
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
            # Answer dialogs even while a blocking command holds the lock: a warning the command is waiting on
            # otherwise deadlocks the daemon until the command times out.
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
    def dialogs(self) -> list[dict]:
        out = []
        for w in win32.process_windows(self.ck.pid, visible_only=False):
            if w.cls != '#32770' or not _visible(w.hwnd):
                continue
            out.append({'hwnd': w.hwnd, 'title': w.title,
                        'texts': [t for t in w.texts if t.strip()],
                        'buttons': [b.text.replace('&', '') for b in w.buttons],
                        'enabled': bool(user32.IsWindowEnabled(w.hwnd))})
        return out

    def refresh(self) -> dict:
        with self.lock:
            if self.ck is None:
                try:
                    self.attach()
                except CKError:
                    self.snapshot = {'running': False, 'dialogs': [], 'windows': [],
                                     'updated': round(time.time(), 3)}
                    self._write_state()
                    return self.snapshot
            if not win32.process_alive(self.ck.pid):
                self.emit('exited', pid=self.ck.pid)
                self.ck = None
                self.snapshot = {}
                self._write_state()
                return self.snapshot
            self._handle_dialogs()
            st = self.ck.status()
            active = self.ck.active_file()
            plugin = {}
            if active:
                path = self.cfg.data_path(active)
                try:
                    s = path.stat()
                    plugin = {'name': active, 'mtime': s.st_mtime_ns, 'size': s.st_size}
                except OSError:
                    plugin = {'name': active}
            windows = []
            for w in win32.process_windows(self.ck.pid, visible_only=True):
                windows.append({'hwnd': w.hwnd, 'cls': w.cls, 'title': w.title})
            snap = {
                'pid': self.ck.pid,
                'title': self.ck.title,
                'active_file': active,
                'plugin': plugin,
                'render': win32._text(self.ck.render),
                'cell': st.cell,
                'selection': st.selection,
                'camera': st.camera,
                'status': st.raw,
                'dialogs': self.dialogs(),
                'windows': windows,
                'idle': self._is_idle(),
                'updated': round(time.time(), 3),
            }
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
        for w in win32.process_windows(self.ck.pid, visible_only=True):
            if w.cls == '#32770' and w.title and w.title not in KNOWN and w.title not in BUSY:
                return False
        return bool(user32.IsWindowEnabled(self.ck.main))

    def _handle_dialogs(self) -> None:
        """Answer what only needs dismissing, at once: the CK's warnings and its first-run source prompt. Anything
        else that blocks is reported as ATTENTION and left for a person (or an explicit answer command)."""
        for w in win32.process_windows(self.ck.pid, visible_only=False):
            if w.cls != '#32770' or not _visible(w.hwnd) or w.hwnd in self._answered:
                continue
            title, texts = w.title, [t for t in w.texts if t.strip()]
            if title == 'Warning':
                for button in ('Yes to all', 'Yes', 'OK'):
                    if button in [b.text.replace('&', '') for b in w.buttons]:
                        self._answered.add(w.hwnd)
                        try:
                            self.ck.press(w.hwnd, button)
                        except CKError:
                            self._answered.discard(w.hwnd)
                            continue
                        self.emit('answered', title=title, texts=texts, button=button)
                        break
            elif title == 'Warnings':
                self._answered.add(w.hwnd)
                try:
                    self.ck.press(w.hwnd, 'Clear')
                except CKError:
                    self._answered.discard(w.hwnd)
                self.emit('answered', title=title, texts=texts, button='Clear')
            elif title == 'Script Source Extraction':
                self._answered.add(w.hwnd)
                self.ck.press(w.hwnd, 'No')
                self.emit('answered', title=title, texts=texts, button='No')
            elif title not in KNOWN and title not in BUSY and title and w.hwnd not in self._attention:
                self._attention.add(w.hwnd)
                self.emit('attention', title=title, texts=texts,
                          buttons=[b.text.replace('&', '') for b in w.buttons],
                          hint='unknown dialog left open: inspect it (shot --main) and answer explicitly')

    # ------------------------------------------------------------------ commands
    def command(self, cmd: dict) -> dict:
        name = str(cmd.get('cmd', '')).lower()
        if name == 'shutdown':
            self._stop = True
            return {'ok': True, 'shutdown': True}
        if name in ('status', 'state', ''):
            return {'ok': True, 'state': self.refresh()}
        if name == 'windows':
            return {'ok': True, 'windows': self.refresh()['windows'], 'dialogs': self.refresh()['dialogs']}
        if name == 'wait':
            return self._wait(cmd)
        if name == 'answer':
            return self._answer(cmd)
        if name == 'launch':
            with self.lock:
                if not win32.pids_of(self.cfg.game.ck_exe):
                    self.ck = CreationKit.launch(cfg=self.cfg)
                self.attach()
                self.refresh()
                return {'ok': True, 'state': self.snapshot}
        with self.lock:
            ck = self.attach()
            if name == 'close':
                result = ck.close(force=bool(cmd.get('force')))
                self.ck = None
                self.snapshot = {}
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
                return {'ok': True, 'path': str(p)}
            elif name == 'camera':
                return {'ok': True, 'camera': ck.camera()}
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
            self.refresh()
            return {'ok': True, 'state': self.snapshot}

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
        with self.lock:
            ck = self.attach()
            hwnd = int(cmd['hwnd'])
            ck.press(hwnd, cmd['button'])
            self._answered.add(hwnd)
            return {'ok': True, 'answered': {'hwnd': hwnd, 'button': cmd['button']}}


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
    try:
        while not daemon._stop:
            conn, _addr = sock.accept()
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
                conn.sendall((json.dumps(reply, ensure_ascii=False) + '\n').encode('utf8'))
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
