"""A build run is only 'done' when its result.txt shows the spec was carried out.

The script counts operations it completed without an error ("applied"); the runner counts what the spec asked for
(ref/refx/set/new) and fails the run when the two disagree or the script logged errors.
"""
import shutil
import tempfile
import unittest
from pathlib import Path

from ack.xedit.runner import RunReport, _script_counts, _spec_plan


class ResultCounts(unittest.TestCase):
    def _out(self, text: str | None) -> Path:
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        if text is not None:
            (d / 'result.txt').write_text(text, encoding='utf8')
        return d

    def test_errors_and_partial_operations(self):
        out = self._out('6 operations, 2 errors, 4 applied\n'
                        'ERROR  unknown record Skyrim.esm:FFFFFF\n'
                        'placed TutorialRef\n'
                        'ERROR  record not found: MissingCell\n')
        applied, errors = _script_counts(out)
        self.assertEqual(applied, 4)
        self.assertEqual(errors, ['unknown record Skyrim.esm:FFFFFF', 'record not found: MissingCell'])

    def test_no_errors_all_applied(self):
        applied, errors = _script_counts(self._out('3 operations, 0 errors, 3 applied\nplaced A\nplaced B\n'))
        self.assertEqual((applied, errors), (3, []))

    def test_older_script_without_applied_count(self):
        applied, errors = _script_counts(self._out('5 operations, 0 errors\n'))
        self.assertEqual((applied, errors), (5, []))

    def test_missing_result_is_no_progress(self):
        self.assertEqual(_script_counts(self._out(None)), (0, []))


class SpecPlan(unittest.TestCase):
    def _spec(self, text: str) -> str:
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        p = d / 'spec.txt'
        p.write_text(text, encoding='utf8')
        return str(p)

    def test_counts_ref_forms_and_finds_vmad_work(self):
        spec = self._spec('# layout\n'
                          'file | MyMod.esp\n'
                          'ref | A | QASmoke | Skyrim.esm:000123 | 0 0 0 | 0 0 0 | -\n'
                          'refx | B | Skyrim.esm:000ABC | Skyrim.esm:000123 | 1 2 3 | 0 0 0 | persistent\n'
                          'set | Chest | NAME | Thing\n'
                          'new | CONT | Chest\n'
                          'qstage | Q | 10 | Done\n'
                          'fragment | Q | 10 | 0 | QF_Q.psc | Q | Fragment_10\n')
        expected, vmad, entries = _spec_plan(spec)
        self.assertEqual(expected, 4)
        self.assertTrue(vmad)
        self.assertEqual(entries, [('Q', 10, 'Done')])

    def test_plain_ref_spec_wants_no_vmad_fix(self):
        spec = self._spec('ref | A | QASmoke | Skyrim.esm:000123 | 0 0 0 | 0 0 0 | -\n')
        self.assertEqual(_spec_plan(spec), (1, False, []))

    def test_missing_spec_asks_nothing(self):
        self.assertEqual(_spec_plan(''), (0, False, []))


class Summary(unittest.TestCase):
    def test_verify_error_names_the_count_and_first_errors(self):
        report = RunReport('build', 'MyMod.esp', True, 'out', outcome='verify_error', applied=1, expected=3,
                           errors=['unknown record Skyrim.esm:FFFFFF', 'record not found: MissingCell'])
        text = report.summary()
        self.assertIn('VERIFY: the spec asked for 3 operation(s), the script applied 1', text)
        self.assertIn('unknown record Skyrim.esm:FFFFFF', text)
        self.assertIn('record not found: MissingCell', text)


if __name__ == '__main__':
    unittest.main()
