import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ack import scenario


class ScenarioTest(unittest.TestCase):
    def test_load_accepts_list_and_mapping(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / 's.json'
            p.write_text(json.dumps([{'type': 'xedit.build', 'plugin': 'X.esp'}]), encoding='utf8')
            self.assertEqual(scenario.load(p)[0]['type'], 'xedit.build')
            p.write_text(json.dumps({'steps': [{'type': 'plugin.check'}]}), encoding='utf8')
            self.assertEqual(scenario.load(p)[0]['type'], 'plugin.check')

    def test_assert_checks_values(self):
        ok, _ = scenario._assert({'equals': {'name': 'Room'}}, {'name': 'Room'})
        self.assertTrue(ok)
        ok, detail = scenario._assert({'equals': {'name': 'Room'}}, {'name': 'Other'})
        self.assertFalse(ok)
        self.assertIn('want', detail)
        ok, _ = scenario._assert({'approx': {'posZ': -31.6}}, {'posZ': -31.65})
        self.assertTrue(ok)
        ok, _ = scenario._assert({'exists': ['posZ']}, {'posZ': 0})
        self.assertTrue(ok)


if __name__ == '__main__':
    unittest.main()
