"""End-to-end software fixtures; no vehicle, room evidence, or MATLAB required."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
from check_field_handoff import inspect_bundle, load_layout


class FieldHandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        prepared = self.root / 'UNIT_TEST_not_field'
        subprocess.run([sys.executable, '-I', '-B', ROOT / 'matlab/tests/prepare_timed_room.py',
                        prepared, 'floorplan'], check=True, capture_output=True)
        csv, = prepared.rglob('temperature_points_*.csv')
        self.raw = self.root / 'raw'
        self.folder = self.raw / csv.parent.name
        shutil.copytree(csv.parent, self.folder)
        self.csv = self.folder / csv.name
        self.report = self.folder / 'position-review.json'
        self.floorplan = prepared / 'room survey & test.json'
        self.layout = load_layout()

    def check(self):
        return inspect_bundle(self.raw, self.floorplan, self.layout)

    def test_preflight_records_hashes_missing_points_and_valid_review(self):
        result = self.check()
        self.assertTrue(result['sealed_inputs_pass'])
        self.assertTrue(result['reviewed_inputs_pass'])
        self.assertEqual(result['accepted_positions'], 4)
        self.assertEqual(result['scope'], 'software_preflight_not_authenticated_field_evidence_or_matlab_result')
        run, = result['runs']
        self.assertEqual(run['counts'], {'timeout': 1, 'success': 5})
        self.assertEqual(len(run['unrecorded_stations']), 28)
        self.assertEqual(run['raw_csv_sha256'], hashlib.sha256(self.csv.read_bytes()).hexdigest())

    def test_intake_allows_missing_while_reviewed_gate_requires_report(self):
        self.report.unlink()
        result = self.check()
        self.assertTrue(result['sealed_inputs_pass'])
        self.assertFalse(result['reviewed_inputs_pass'])
        self.assertEqual(result['runs'][0]['position_status'], 'missing')

    def test_wrong_review_cannot_make_a_bundle_ready(self):
        review = json.loads(self.report.read_bytes())
        review['run']['RunID'] = 'UNIT_TEST_WRONG_RUN'
        self.report.write_text(json.dumps(review), encoding='utf-8')
        result = self.check()
        self.assertTrue(result['sealed_inputs_pass'])
        self.assertFalse(result['reviewed_inputs_pass'])
        self.assertEqual(result['runs'][0]['position_status'], 'invalid')

    def test_reject_changed_csv_or_wrong_floorplan(self):
        survey_before = self.floorplan.read_bytes()
        changed = json.loads(survey_before)
        changed['calibration_sha256'] = '0' * 64
        self.floorplan.write_text(json.dumps(changed), encoding='utf-8')
        result = self.check()
        self.assertFalse(result['sealed_inputs_pass'])
        self.assertEqual(result['runs'][0]['survey_status'], 'invalid')
        self.floorplan.write_bytes(survey_before)
        self.csv.write_bytes(self.csv.read_bytes() + b'\n')
        result = self.check()
        self.assertFalse(result['sealed_inputs_pass'])
        self.assertEqual(result['runs'][0]['seal_status'], 'invalid')

    def test_manifest_from_another_run_is_rejected_even_when_csv_checksum_matches(self):
        manifest = self.folder / 'run_manifest.json'
        other = json.loads(manifest.read_bytes())
        other['RunID'] = 'UNIT_TEST_OTHER_RUN'
        # Leave the checksum intact to exercise the RunID check independently.
        manifest.write_text(json.dumps(other), encoding='utf-8')
        result = self.check()
        self.assertFalse(result['sealed_inputs_pass'])
        self.assertFalse(result['reviewed_inputs_pass'])
        (run,) = result['runs']
        self.assertEqual(run['seal_status'], 'invalid')
        self.assertIn('CSV identity mismatch', run['seal_error'])
        self.assertEqual(run['position_status'], 'not_checked')

    def test_cli_refuses_to_write_audit_inside_raw_bundle(self):
        output = self.folder / 'accidental-audit.json'
        result = subprocess.run(
            [sys.executable, '-I', '-B', str(ROOT / 'tools/check_field_handoff.py'),
             str(self.raw), str(self.floorplan), '--output', str(output)],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('outside the raw input directory', result.stderr)
        self.assertFalse(output.exists())

    def test_bundle_rejects_mixed_sealed_calibrations_even_with_same_label(self):
        # A second, genuine-shaped seal in this disposable test differs only in
        # its run identity and in one surveyed evidence reference, not the ID.
        run_id = 'UNIT_TEST_SECOND'
        folder = self.raw / run_id
        folder.mkdir()
        raw = self.csv.read_bytes().replace(b'UNIT_TEST_RUN', run_id.encode())
        (folder / f'temperature_points_{run_id}.csv').write_bytes(raw)
        second = json.loads((self.folder / 'run_manifest.json').read_bytes())
        second['RunID'] = run_id
        second['raw_csv_sha256'] = hashlib.sha256(raw).hexdigest()
        second['metadata']['calibration']['stations'][33]['evidence_ref'] = 'UNIT_TEST revised evidence'
        (folder / 'run_manifest.json').write_text(json.dumps(second), encoding='utf-8')
        result = self.check()
        self.assertFalse(result['one_calibration'])
        self.assertFalse(result['sealed_inputs_pass'])
        self.assertEqual([run['seal_status'] for run in result['runs']], ['valid','valid'])
        self.assertEqual([run['survey_status'] for run in result['runs']], ['valid','invalid'])
        self.assertEqual(list(result['calibrations'].values()), ['UNIT_TEST_CAL','UNIT_TEST_CAL'])

    def test_repository_replay_is_rejected_even_beside_a_measured_shape(self):
        fixtures = ROOT / 'docs/examples/timed-acquisition'
        run = json.loads((fixtures / 'replay-report.json').read_bytes())['interrupted']
        source = (fixtures / run['csv']).parent
        shutil.copytree(source, self.raw / source.name)
        result = self.check()
        self.assertFalse(result['sealed_inputs_pass'])
        replay = next(r for r in result['runs'] if r['run_id'] == source.name)
        self.assertIn('Software replay', replay['seal_error'])

    def test_reviewed_cli_exit_and_new_file_preserve_sources(self):
        self.report.unlink()
        manifest = self.folder / 'run_manifest.json'
        sources = (self.csv, manifest, self.floorplan)
        before = tuple(p.read_bytes() for p in sources)
        cmd = [sys.executable, '-I', '-B', str(ROOT / 'tools/check_field_handoff.py'),
               str(self.raw), str(self.floorplan)]
        self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        out = self.root / 'status.json'
        result = subprocess.run(cmd + ['--reviewed', '--output', str(out)], capture_output=True)
        self.assertEqual(result.returncode, 1)
        report_before = out.read_bytes()
        self.assertFalse(json.loads(report_before)['reviewed_inputs_pass'])
        result = subprocess.run(cmd + ['--output', str(out)], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(out.read_bytes(), report_before)
        self.assertEqual(tuple(p.read_bytes() for p in sources), before)


if __name__ == '__main__':
    unittest.main()
