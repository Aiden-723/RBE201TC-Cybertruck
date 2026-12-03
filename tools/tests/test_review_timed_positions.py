import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from experiment_log import RunLog, Station
from review_timed_positions import load_run, map_input, review, worksheet
from timed_station_calibration import ROOT, load_layout, template

EXAMPLES = ROOT / 'docs/examples/timed-acquisition'


class PositionReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.layout = load_layout()
        cal = template(self.layout)
        cal.update(calibration_id='unit-test', group_id='test', room_id='test-room',
                   position_tolerance_m=.1, tolerance_basis='unit test only')
        cal['coordinate_system'].update(origin='test origin', x_axis='test X', y_axis='test Y')
        for i, s in enumerate(cal['stations']):
            s.update(x_m=float(i), y_m=2, sensor_height_m=.1, evidence_ref='test survey')
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        log = RunLog(tmp.name, purpose='room_moving', group_id='test', room_id='test-room',
                     association_mode='automatic_timed', motion_policy='timed_route', now=lambda: now,
                     metadata={'calibration': cal})
        points = []
        for i, status in [(1, 'timeout'), (2, 'success'), (6, 'success')]:
            s = cal['stations'][i]
            now += timedelta(seconds=5)
            station = Station(s['id'], s['x_m'], s['y_m'], s['sensor_height_m'])
            idx = log.begin(station, triggered_at=now, turn_index=s['expected_turn_index'], offset_s=s['scheduled_offset_s'])
            now += timedelta(microseconds=260128)
            good = status == 'success'
            log.finish(idx, status, explanation='unit test', value={'temperature_c': 23, 'humidity_pct': 51} if good else None,
                       source={'monotonic': float(i), 'successes': i, 'sampled_at': now.isoformat()} if good else None)
            r = log.records[idx]
            points.append(dict(station_id=s['id'], status=status, triggered_at=r['Trigger time'],
                               sampled_at=r['Sampled_at'] or None, turn_index=s['expected_turn_index'],
                               offset_s=s['scheduled_offset_s'], temperature_c=23 if good else None, humidity_pct=51 if good else None))
        ids = [s['id'] for s in cal['stations']]
        log.manifest['timed_capture'] = dict(station_ids=ids, expected=len(ids), recorded=len(points), successful=2, points=points,
                                             missed_station_ids=[sid for sid in ids if sid not in {'S02','S03','S07'}], sample_timeout_s=3)
        log.close()
        self.csv, self.manifest = log.path, log.manifest_path
        self.run = load_run(self.csv, self.layout)
        self.sheet = worksheet(self.run)

    def observe(self):
        self.sheet.update(clock_alignment_ref='unit-test sync', max_frame_offset_s=.02)
        for obs, x in zip(self.sheet['observations'], (2.1, 6.2)):
            obs.update(frame_at=(datetime.fromisoformat(obs['sampled_at']) + timedelta(seconds=.02)).isoformat(),
                       observed_x_m=x, observed_y_m=2, evidence_ref='unit-test frame')

    def test_blank_worksheet_does_not_invent_positions(self):
        self.assertEqual([o['station_id'] for o in self.sheet['observations']], ['S03', 'S07'])
        result = review(self.run, self.sheet)
        self.assertEqual(result['counts'], {'no_reading': 32, 'missing_observation': 2})
        self.assertEqual([p['capture_status'] for p in result['points'][:3]], ['unrecorded', 'timeout', 'success'])
        self.assertIsNone(result['points'][2]['error_m'])

    def test_inclusive_boundary_and_excess_use_station_ids_not_worksheet_order(self):
        self.observe()
        self.sheet['observations'].reverse()
        points = review(self.run, self.sheet)['points']
        self.assertEqual((points[2]['position_status'], points[2]['error_m']), ('within_tolerance', .1))
        self.assertEqual((points[6]['position_status'], points[6]['error_m']), ('outside_tolerance', .2))
        self.assertEqual(points[2]['frame_offset_s'], .02)
        self.assertNotEqual(points[2]['publication_delay_s'], .26)
        self.assertAlmostEqual(points[2]['publication_delay_s'], .260256, places=6)

    def test_missing_or_late_time_alignment_never_passes(self):
        self.observe()
        self.sheet['clock_alignment_ref'] = ''
        self.assertEqual(review(self.run, self.sheet)['points'][2]['position_status'], 'missing_time_alignment')
        self.sheet.update(clock_alignment_ref='test', max_frame_offset_s=.019999)
        p = review(self.run, self.sheet)['points'][2]
        self.assertEqual(p['position_status'], 'time_mismatch')
        self.assertIsNone(p['error_m'])

    def test_missing_evidence_and_bad_coordinates(self):
        self.observe()
        obs = self.sheet['observations'][0]
        obs['evidence_ref'] = ''
        self.assertEqual(review(self.run, self.sheet)['points'][2]['position_status'], 'missing_observation')
        obs.update(evidence_ref='frame', observed_x_m=float('nan'))
        with self.assertRaisesRegex(ValueError, 'finite'):
            review(self.run, self.sheet)
        obs.update(observed_x_m=0, frame_at='2026-01-01T00:00:00')
        with self.assertRaisesRegex(ValueError, 'timezone'):
            review(self.run, self.sheet)

    def test_wrong_or_duplicate_observation_rejected(self):
        for change in ({'station_id': 'S02'}, {'station_id': 'S01'}, {'sampled_at': 'wrong'}):
            sheet = copy.deepcopy(self.sheet)
            sheet['observations'][0].update(change)
            with self.assertRaisesRegex(ValueError, 'observation'):
                review(self.run, sheet)
        self.sheet['observations'] *= 2
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            review(self.run, self.sheet)

    def test_raw_or_manifest_change_rejected(self):
        m = json.loads(self.manifest.read_bytes())
        m['metadata']['calibration']['calibration_id'] = 'different'
        self.manifest.write_text(json.dumps(m), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'seal or calibration'):
            review(load_run(self.csv, self.layout), self.sheet)
        m['timed_capture']['points'][1]['sampled_at'] = 'different'
        self.manifest.write_text(json.dumps(m), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            load_run(self.csv, self.layout)
        with self.csv.open('ab') as f:
            f.write(b'\n')
        with self.assertRaisesRegex(ValueError, 'seal'):
            load_run(self.csv, self.layout)

    def test_map_input_recomputes_status_from_the_observations(self):
        self.observe()
        report = review(self.run, self.sheet)
        rp = self.csv.parent / 'position-review.json'
        rp.write_text(json.dumps(report), encoding='utf-8')
        data = map_input(self.run, rp)
        self.assertEqual([(e['station_id'], e['position_status']) for e in data['events']],
                         [('S02', 'no_reading'), ('S03', 'within_tolerance'), ('S07', 'outside_tolerance')])
        self.assertEqual(data['events'][1]['observed_x_m'], 2.1)
        for change in ({'position_status': 'within_tolerance'}, {'error_m': .01}, {'station_id': 'S03'}):
            edited = copy.deepcopy(report)
            edited['points'][6].update(change)
            rp.write_text(json.dumps(edited), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'differs'):
                map_input(self.run, rp)

    def test_fixture_review_cannot_feed_formal_map_input(self):
        path = EXAMPLES / json.loads((EXAMPLES / 'replay-report.json').read_bytes())['normal']['csv']
        run = load_run(path, self.layout)
        with self.assertRaisesRegex(ValueError, 'fixtures cannot'):
            map_input(run, self.csv.parent / 'unused.json')

    def test_cli_replays_cannot_become_field_evidence_or_overwrite_input(self):
        path = EXAMPLES / json.loads((EXAMPLES / 'replay-report.json').read_bytes())['interrupted']['csv']
        cmd = [sys.executable, str(ROOT / 'tools/review_timed_positions.py'), str(path)]
        sheet, report = (self.csv.parent / n for n in ('worksheet.json', 'report.json'))
        subprocess.run([*cmd, '--worksheet', str(sheet)], check=True, capture_output=True)
        data = json.loads(sheet.read_bytes())
        self.assertEqual(data['run']['evidence_class'], 'SOFTWARE_FIXTURE')
        data.update(max_frame_offset_s=1, clock_alignment_ref='simulated')
        for obs in data['observations']:
            obs.update(frame_at=obs['sampled_at'], observed_x_m=0, observed_y_m=0, evidence_ref='simulated')
        sheet.write_text(json.dumps(data), encoding='utf-8')
        subprocess.run([*cmd, '--review', str(sheet), '--output', str(report)], check=True, capture_output=True)
        result = json.loads(report.read_bytes())
        self.assertEqual(result['counts'], {'no_reading': 32, 'software_fixture_only': 2})
        self.assertTrue(all(p['error_m'] is None and p['survey_xy_m'] is None for p in result['points']))
        before = sheet.read_bytes()
        self.assertNotEqual(subprocess.run([*cmd, '--review', str(sheet), '--output', str(sheet)], capture_output=True).returncode, 0)
        self.assertEqual(sheet.read_bytes(), before)
