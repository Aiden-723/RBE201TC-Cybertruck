import csv
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from replay_timed_acquisition import LAYOUT_PATH, ROOT, generate, verify_export

EXAMPLES = ROOT / 'docs' / 'examples' / 'timed-acquisition'
ALL_IDS = [f'S{i:02}' for i in range(1, 35)]
EXPECTED = {
    'normal': dict.fromkeys(ALL_IDS, 'success'),
    'interrupted': {'S02': 'timeout', 'S03': 'success', 'S07': 'success', 'S08': 'cancelled'},
    'shutdown': {'S01': 'cancelled'},
}


class TimedReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.layout = json.loads(LAYOUT_PATH.read_bytes())
        cls.examples_report = json.loads((EXAMPLES / 'replay-report.json').read_bytes())

    def check_report(self, output, report):
        self.assertEqual(report['evidence_class'], 'SOFTWARE_FIXTURE')
        self.assertEqual(set(report), {'evidence_class', *EXPECTED})
        for name, expected in EXPECTED.items():
            with self.subTest(scenario=name):
                entry = report[name]
                run_id = entry['run_id']
                prefix = f'{name}/room_moving/{run_id}/'
                self.assertEqual(entry['csv'], prefix + f'temperature_points_{run_id}.csv')
                self.assertEqual(entry['manifest'], prefix + 'run_manifest.json')
                raw = (output / entry['csv']).read_bytes()
                manifest = json.loads((output / entry['manifest']).read_bytes())
                digest = hashlib.sha256(raw).hexdigest()
                self.assertEqual(entry['sha256'], digest)
                self.assertEqual(manifest['raw_csv_sha256'], digest)
                rows = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
                self.assertEqual([(r['StationID'], r['Status']) for r in rows], list(expected.items()))
                self.assertEqual(entry['recorded'], len(expected))
                self.assertEqual(entry['successful'], list(expected.values()).count('success'))
                self.assertEqual(entry['missed_station_ids'], [s for s in ALL_IDS if s not in expected])
                self.assertEqual(entry, verify_export(output, name, run_id, self.layout))

    def test_all_scenarios_generate_sealed_exports(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'SOFTWARE_FIXTURE'
            report = generate(output)
            self.assertEqual(json.loads((output / 'replay-report.json').read_bytes()), report)
            self.check_report(output, report)

    def test_committed_report_resolves_from_its_own_directory(self):
        self.check_report(EXAMPLES, self.examples_report)

    def reject_corruption(self, error, *, name='interrupted', edit_rows=None, edit_manifest=None):
        """Check semantically bad examples even when their raw CSV hash is valid."""
        entry = self.examples_report[name]
        csv_raw = (EXAMPLES / entry['csv']).read_bytes()
        manifest = json.loads((EXAMPLES / entry['manifest']).read_bytes())
        if edit_rows:
            reader = csv.DictReader(io.StringIO(csv_raw.decode('utf-8-sig')))
            rows = list(reader)
            edit_rows(rows)
            stream = io.StringIO(newline='')
            writer = csv.DictWriter(stream, reader.fieldnames)
            writer.writeheader()
            writer.writerows(rows)
            csv_raw = stream.getvalue().encode('utf-8-sig')
            manifest['raw_csv_sha256'] = hashlib.sha256(csv_raw).hexdigest()
        if edit_manifest:
            edit_manifest(manifest)
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            (output / entry['csv']).parent.mkdir(parents=True)
            (output / entry['csv']).write_bytes(csv_raw)
            (output / entry['manifest']).write_text(json.dumps(manifest), encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, error):
                verify_export(output, name, entry['run_id'], self.layout)

    def test_incomplete_normal_and_wrong_interrupted_state_rejected(self):
        self.reject_corruption('number of CSV or manifest points', name='normal', edit_rows=lambda rows: rows.pop())
        self.reject_corruption('incorrect CSV point number, station or status',
                               edit_rows=lambda rows: rows[0].update(Status='cancelled'),
                               edit_manifest=lambda m: m['timed_capture']['points'][0].update(status='cancelled'))

    def test_wrong_values_rejected_even_when_csv_and_manifest_agree(self):
        for csv_key, manifest_key in [('Temperature_°C', 'temperature_c'), ('Humidity_%RH', 'humidity_pct')]:
            with self.subTest(field=csv_key):
                self.reject_corruption('incorrect fixture reading',
                                       edit_rows=lambda rows: rows[1].update({csv_key: '24'}),
                                       edit_manifest=lambda m: m['timed_capture']['points'][1].update({manifest_key: 24}))

    def test_stale_future_and_reused_publications_rejected(self):
        for field, change in [('Sampled_at', lambda rows: rows[2]['Trigger time']),
                              ('Sampled_at', lambda rows: rows[3]['Result time']),
                              ('Sampler_monotonic', lambda rows: rows[1]['Sampler_monotonic']),
                              ('Sampler_successes', lambda rows: rows[1]['Sampler_successes'])]:
            with self.subTest(field=field, change=change):
                self.reject_corruption('stale, reused or inconsistent fixture publication',
                                       edit_rows=lambda rows: rows[2].update({field: change(rows)}))

    def test_timeout_and_cancellation_cannot_have_readings_or_source(self):
        for index, field in [(0, 'Temperature_°C'), (3, 'Humidity_%RH'), (3, 'Sampler_monotonic')]:
            with self.subTest(index=index, field=field):
                self.reject_corruption('timeout/cancellation contains a reading or source',
                                       edit_rows=lambda rows: rows[index].update({field: '0'}))

    def test_manifest_point_must_match_csv_and_schedule(self):
        for field, wrong in [('station_id', 'S04'), ('status', 'timeout'), ('temperature_c', 24),
                             ('humidity_pct', None), ('triggered_at', None), ('sampled_at', None),
                             ('turn_index', 0), ('offset_s', 8)]:
            with self.subTest(field=field):
                self.reject_corruption('manifest point differs from CSV or schedule',
                                       edit_manifest=lambda m: m['timed_capture']['points'][1].update({field: wrong}))

    def test_shutdown_cannot_claim_scheduler_omissions_or_operator_stop(self):
        for field, wrong in [('scheduler_missed_station_ids', ALL_IDS[1:]), ('stop_reason', 'operator_stop')]:
            with self.subTest(field=field):
                self.reject_corruption('Timed manifest does not match', name='shutdown',
                                       edit_manifest=lambda m: m['timed_capture'].update({field: wrong}))

    def test_bad_seal_rejected(self):
        self.reject_corruption('CSV hash differs', edit_manifest=lambda m: m.update(raw_csv_sha256='0' * 64))
