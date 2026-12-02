from pathlib import Path
import tempfile
import unittest

from replay_timed_acquisition import generate


class TimedReplayTests(unittest.TestCase):
    def test_normal_and_interrupted_runs_pass_their_export_checks(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / 'SOFTWARE_FIXTURE'
            report = generate(directory)
            self.assertEqual(report['evidence_class'], 'SOFTWARE_FIXTURE')
            self.assertEqual(report['normal']['successful'], 34)
            self.assertEqual(report['interrupted']['recorded'], 4)
            self.assertEqual(report['interrupted']['successful'], 2)
            self.assertIn('S01', report['interrupted']['missed_station_ids'])
            self.assertNotIn('S07', report['interrupted']['missed_station_ids'])
            self.assertTrue((directory / 'replay-report.json').is_file())
