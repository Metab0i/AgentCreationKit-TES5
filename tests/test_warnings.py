"""The CK warning log, and the daemon paths that must keep answering dialogs while a command waits.

All tests are offline: the daemon runs against a fake CK object and a fake window list, so no CK, no window and
no Windows call is needed to prove the locking and the warning bookkeeping.
"""
import io
import json
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from ack.ck import daemon as daemon_module
from ack.ck.warnings import WarningLog, category


def window(hwnd, title, texts=(), buttons=(), cls='#32770', controls=()):
    return SimpleNamespace(hwnd=hwnd, cls=cls, title=title, texts=list(texts),
                           buttons=[SimpleNamespace(text=b) for b in buttons], controls=list(controls))


class FakeRemote:
    """The parts of ack.ck.remote.Remote the Warnings-window reader uses."""

    def __init__(self, rows=(), order=None, error=None):
        self.rows = list(rows)
        self.order = order if order is not None else []
        self.error = error

    def lv_count(self, hwnd):
        if self.error:
            raise self.error
        return len(self.rows)

    def lv_text(self, hwnd, item):
        if self.error:
            raise self.error
        self.order.append(('read', item))
        return self.rows[item]


class FakeCK:
    pid = 4321
    main = 1
    title = 'Creation Kit'
    render = 0

    def __init__(self, remote=None):
        self.remote = remote if remote is not None else FakeRemote()
        self.pressed = []
        self.on_press = None

    def press(self, hwnd, button):
        self.pressed.append((hwnd, button))
        if self.on_press:
            self.on_press(hwnd, button)

    def status(self):
        return SimpleNamespace(cell='', selection='', camera=None, raw='')

    def active_file(self):
        return None


def make_daemon(tmp, ck, windows=()):
    d = daemon_module.Daemon(SimpleNamespace(work_dir=Path(tmp)))
    d.ck = ck
    d._watching = True  # never start the real WinEventHook pump thread in a test
    d.list_windows = lambda: list(windows)
    d.is_visible = lambda hwnd: True
    return d


def events(path):
    if not Path(path).exists():
        return []
    return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


class WarningLogTest(unittest.TestCase):
    def test_dedup_groups_and_top(self):
        log = WarningLog()
        self.assertEqual(log.ingest('MODELS: Missing mesh A'), ['MODELS: Missing mesh A'])
        self.assertEqual(log.ingest('MODELS: Missing mesh A'), [], 'the same text is counted, not stored twice')
        self.assertEqual(log.ingest('TEXTURES: bad texture\nNAVMESH: hole'),
                         ['TEXTURES: bad texture', 'NAVMESH: hole'], 'multi-line text is one warning per line')
        summary = log.summary()
        self.assertEqual(set(summary), {'total', 'unique', 'since_mark', 'groups', 'top', 'truncated'})
        self.assertEqual(summary['total'], 4)
        self.assertEqual(summary['unique'], 3)
        self.assertEqual(summary['since_mark'], 4, 'before any mark(): everything except the marked baseline')
        self.assertEqual(summary['groups'], {'MODELS': 2, 'NAVMESH': 1, 'TEXTURES': 1})
        self.assertEqual(summary['top'][0], {'count': 2, 'text': 'MODELS: Missing mesh A'})
        self.assertEqual(set(summary['top'][0]), {'count', 'text'})
        self.assertFalse(summary['truncated'])

    def test_category(self):
        self.assertEqual(category('MASTERFILE: Skyrim.esm is dirty'), 'MASTERFILE')
        self.assertEqual(category('masterfile: lower case still groups'), 'MASTERFILE')
        self.assertEqual(category('Unable to find file: Data\\x.nif'), 'other', 'prose before the colon is not one')
        self.assertEqual(category('no colon at all'), 'other')
        self.assertEqual(category('SCRIPTS: ' + 'x' * 5000), 'SCRIPTS')

    def test_cap_counts_repeats_and_reports_truncated(self):
        log = WarningLog(max_unique=2)
        log.ingest('MODELS: one')
        log.ingest('TEXTURES: two')
        self.assertEqual(log.ingest('SCRIPTS: three'), [], 'a new text past the cap is dropped')
        log.ingest('SCRIPTS: three')  # a repeat of a dropped text cannot be recognised; still bounded
        summary = log.summary()
        self.assertEqual((summary['total'], summary['unique']), (4, 2))
        self.assertTrue(summary['truncated'])
        self.assertEqual(log.dump()['dropped'], 2)
        self.assertEqual(summary['groups'], {'MODELS': 1, 'SCRIPTS': 2, 'TEXTURES': 1}, 'groups count every line')

    def test_top_is_capped(self):
        log = WarningLog(top=2)
        for i in range(5):
            log.ingest(f'MODELS: mesh {i}')
        self.assertEqual(len(log.summary()['top']), 2)

    def test_mark_starts_since_mark_for_one_operation(self):
        log = WarningLog()
        log.ingest('MODELS: old')
        log.mark()
        self.assertEqual(log.summary()['since_mark'], 0)
        log.ingest('MODELS: old')          # a repeat still counts: the CK really reported it again
        log.ingest('TEXTURES: new\nNAVMESH: new')
        self.assertEqual(log.summary()['since_mark'], 3)
        self.assertEqual(log.summary()['unique'], 3)

    def test_write_dumps_every_distinct_text(self):
        log = WarningLog(max_unique=50)
        log.ingest('MODELS: Missing mesh A')
        log.ingest('MODELS: Missing mesh A')
        log.ingest('TEXTURES: bad texture')
        with TemporaryDirectory() as tmp:
            path = log.write(Path(tmp) / 'sub' / 'warnings.json')
            data = json.loads(path.read_text(encoding='utf8'))
        self.assertEqual(data['unique'], 2)
        self.assertEqual(data['total'], 3)
        self.assertEqual([w['text'] for w in data['warnings']],
                         ['MODELS: Missing mesh A', 'TEXTURES: bad texture'])
        self.assertEqual(data['warnings'][0]['count'], 2)
        self.assertEqual(data['warnings'][0]['category'], 'MODELS')


class DaemonWarningTest(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def _quiet(self):
        return redirect_stdout(io.StringIO())

    def _events(self, d):
        return events(d.events_path)

    def test_modal_warning_is_logged_and_answered(self):
        d = make_daemon(self.tmp, FakeCK(), [window(101, 'Warning', texts=['MODELS: Missing mesh A'],
                                                    buttons=['Yes to all', 'Yes'])])
        with self._quiet():
            d._handle_dialogs()
        self.assertEqual(d.ck.pressed, [(101, 'Yes to all')])
        summary = d.warnings.summary()
        self.assertEqual((summary['unique'], summary['groups']), (1, {'MODELS': 1}))
        kinds = [e['type'] for e in self._events(d)]
        self.assertIn('warning', kinds)
        self.assertIn('answered', kinds)
        warning = next(e for e in self._events(d) if e['type'] == 'warning')
        self.assertEqual((warning['text'], warning['group']), ('MODELS: Missing mesh A', 'MODELS'))

    def test_warnings_window_rows_are_read_before_clear(self):
        order = []
        ck = FakeCK(remote=FakeRemote(['MODELS: Missing mesh A', 'TEXTURES: bad texture'], order=order))
        ck.on_press = lambda hwnd, button: order.append(('press', button))
        view = SimpleNamespace(cls='SysListView32', hwnd=77)
        d = make_daemon(self.tmp, ck, [window(202, 'Warnings', texts=['...'], buttons=['Clear'],
                                              controls=[view])])
        with self._quiet():
            d._handle_dialogs()
        self.assertEqual([e for e in order if e[0] == 'read'], [('read', 0), ('read', 1)],
                         'both rows are read before Clear is pressed')
        self.assertEqual(order[-1], ('press', 'Clear'))
        self.assertEqual(d.warnings.summary()['unique'], 2)
        self.assertEqual(d.warnings.summary()['groups'], {'MODELS': 1, 'TEXTURES': 1})

    def test_unreadable_warnings_window_degrades_without_crashing(self):
        ck = FakeCK(remote=FakeRemote(error=OSError('cannot read the CK process')))
        view = SimpleNamespace(cls='SysListView32', hwnd=77)
        d = make_daemon(self.tmp, ck, [window(202, 'Warnings', texts=[], buttons=['Clear'], controls=[view])])
        with self._quiet():
            d._handle_dialogs()
        self.assertEqual(ck.pressed, [(202, 'Clear')], 'the window is still cleared, with no texts captured')

    def test_unknown_dialog_is_never_clicked(self):
        d = make_daemon(self.tmp, FakeCK(), [window(303, 'Select Triangle', texts=['Pick one'],
                                                    buttons=['OK'])])
        with self._quiet():
            d._handle_dialogs()
        self.assertEqual(d.ck.pressed, [], 'a known tool window is never clicked')
        self.assertEqual([e for e in self._events(d) if e['type'] == 'attention'], [])
        d2 = make_daemon(self.tmp, FakeCK(), [window(304, 'Unknown Prompt', texts=['Do it?'],
                                                     buttons=['OK', 'Cancel'])])
        with self._quiet():
            d2._handle_dialogs()
            d2._handle_dialogs()
        self.assertEqual(d2.ck.pressed, [])
        attention = [e for e in self._events(d2) if e['type'] == 'attention']
        self.assertEqual(len(attention), 1, 'reported once, and left open')
        self.assertEqual(attention[0]['buttons'], ['OK', 'Cancel'])

    def test_snapshot_carries_the_warning_summary(self):
        d = make_daemon(self.tmp, FakeCK(), [])
        d.warnings.ingest('NAVMESH: hole in cell')
        with mock.patch.object(daemon_module.win32, 'process_alive', return_value=True), self._quiet():
            snap = d.refresh()
        self.assertEqual(snap['warnings']['unique'], 1)
        self.assertEqual(snap['warnings']['groups'], {'NAVMESH': 1})
        saved = json.loads(Path(d.state_path).read_text(encoding='utf8'))
        self.assertEqual(saved['warnings']['unique'], 1, 'ck_state.json carries the summary too')

    def test_long_command_does_not_block_dialogs_or_status(self):
        started = threading.Event()
        released = threading.Event()

        class SlowCK(FakeCK):
            def load(self, plugins, active):
                started.set()
                released.wait(10)  # like a real load: does not return until the warning was answered
                return ['loaded']

        ck = SlowCK()
        ck.on_press = lambda hwnd, button: released.set()
        d = make_daemon(self.tmp, ck, [window(101, 'Warning', texts=['MODELS: Missing mesh A'],
                                             buttons=['Yes to all'])])

        def fake_refresh():
            with d.lock:
                d.snapshot = {'idle': False, 'warnings': d.warnings.summary()}
            return d.snapshot
        d.refresh = fake_refresh

        results = {}
        with mock.patch.object(daemon_module.win32, 'process_alive', return_value=True), self._quiet():
            worker = threading.Thread(target=lambda: results.update(d.command({'cmd': 'load',
                                                                             'plugins': ['x.esp']})))
            worker.start()
            self.assertTrue(started.wait(2), 'the command started')
            self.assertTrue(d.cmd_lock.locked(), 'the command holds the command lock')
            status = d.command({'cmd': 'status'})  # must not wait for cmd_lock
            self.assertIn('state', status)
            notifier = threading.Thread(target=d._handle_dialogs)
            notifier.start()
            notifier.join(5)
            self.assertFalse(notifier.is_alive(), 'the dialog was answered without waiting for the command')
            worker.join(5)
            self.assertFalse(worker.is_alive(), 'the command finishes once the warning is answered')
        self.assertEqual(ck.pressed, [(101, 'Yes to all')])
        self.assertTrue(results.get('ok'))
        kinds = [e['type'] for e in self._events(d)]
        self.assertIn('warning', kinds)
        self.assertIn('warning_report', kinds)
        report = next(e for e in self._events(d) if e['type'] == 'warning_report')
        self.assertEqual(report['cmd'], 'load')
        self.assertEqual(report['since_mark'], 1)

    def test_warnings_command_and_full_dump(self):
        d = make_daemon(self.tmp, FakeCK(), [])
        d.warnings.ingest('MODELS: Missing mesh A')
        reply = d.command({'cmd': 'warnings'})
        self.assertEqual(reply['warnings']['unique'], 1)
        path = Path(self.tmp) / 'warnings.json'
        reply = d.command({'cmd': 'warnings', 'full': True, 'path': str(path)})
        self.assertEqual(reply['path'], str(path))
        self.assertEqual(json.loads(path.read_text(encoding='utf8'))['warnings'][0]['text'],
                         'MODELS: Missing mesh A')

    def test_ctl_parses_warnings_and_warnings_full(self):
        from ack.ck.ctl import _command
        self.assertEqual(_command(['warnings']), {'cmd': 'warnings'})
        self.assertEqual(_command(['warnings', 'full']), {'cmd': 'warnings', 'full': True})
        self.assertEqual(_command(['warnings', 'full', 'out.json']),
                         {'cmd': 'warnings', 'full': True, 'path': 'out.json'})


if __name__ == '__main__':
    unittest.main()
