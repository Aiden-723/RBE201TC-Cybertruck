"""Navigation timing extraction uses a SOFTWARE_FIXTURE journal, never hardware."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from line_trials import LineTrials
from summarize_final_turn import summarize


SCRIPT = Path(__file__).resolve().parents[1] / 'summarize_final_turn.py'
FULL_ROUTE = json.loads((SCRIPT.parents[1] / 'deploy' / 'imu_route.json').read_text())


def sample(index, phase, mono, reason='center'):
    return dict(event='sample', turn_index=index, phase=phase, monotonic=mono, reason=reason)


class FinalTurnSummaryTests(unittest.TestCase):
    def journal(self, samples, *, short=False, stopped=True, stop_reason='operator_stop'):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        route = {**FULL_ROUTE, 'turns': ['right']} if short else FULL_ROUTE
        store = LineTrials(temp.name, {'route': route, 'fixture': 'SOFTWARE_FIXTURE'})
        self.addCleanup(store.close)
        store.observe({'event': 'start_armed', 'monotonic': 1})
        for entry in samples:
            store.observe(entry)
        if stopped:
            store.observe({'event': 'stop' if stop_reason == 'operator_stop' else 'failure',
                           'monotonic': 90, 'reason': stop_reason})
        store.flush()
        self.assertIsNone(store.snapshot()['error'])
        return store.export()

    def result(self, document):
        result = summarize(document)
        self.assertEqual(result['scope'], 'software_timing_only')
        (row,) = result['trials']
        self.assertNotIn('physical_stop', row)
        self.assertNotIn('passed', row)
        return row

    def test_full_route_ignores_alignments_at_earlier_bends(self):
        document = self.journal([
            sample(0, 'turn', 4), sample(0, 'align', 6, 'turn_angle_reached'),
            sample(1, 'follow', 7), sample(14, 'follow', 40), sample(14, 'turn', 45),
            sample(14, 'align', 47, 'turn_angle_reached'), sample(14, 'align', 48),
            sample(15, 'follow', 49), sample(15, 'follow', 50),
        ])
        row = self.result(document)
        self.assertEqual(row['target_turn_index'], 14)
        self.assertEqual(row['software_status'], 'recentered')
        self.assertEqual(row['turn_started_monotonic_s'], 45)
        self.assertEqual(row['first_sight_elapsed_s'], 2)
        self.assertEqual(row['recentered_elapsed_s'], 4)

    def test_single_bend_with_first_sighting_then_failure_retains_partial_times(self):
        row = self.result(self.journal([
            sample(0, 'turn', 5), sample(0, 'align', 7, 'turn_angle_reached'),
        ], short=True, stop_reason='line_not_found_after_turn'))
        self.assertEqual(row['target_turn_index'], 0)
        self.assertEqual(row['software_status'], 'turn_not_recentered')
        self.assertEqual(row['first_sight_elapsed_s'], 2)
        self.assertIsNone(row['recentered_monotonic_s'])
        self.assertEqual(row['stop_reason'], 'line_not_found_after_turn')

    def test_angle_limit_and_not_reaching_final_turn_do_not_become_zero_times(self):
        limit = self.result(self.journal([sample(14, 'turn', 7)], stop_reason='turn_angle_limit'))
        early = self.result(self.journal([sample(3, 'turn', 4)], stop_reason='line_lost'))
        self.assertEqual(limit['software_status'], 'turn_not_recentered')
        self.assertEqual(early['software_status'], 'no_target_turn_sample')
        for row in (limit, early):
            self.assertIsNone(row['first_sight_elapsed_s'])
            self.assertIsNone(row['recentered_elapsed_s'])

    def test_running_truncated_and_legacy_exports_are_retained_as_unusable(self):
        running = self.journal([sample(14, 'turn', 7)], stopped=False)
        truncated = self.journal([sample(14, 'turn', 7)])
        truncated['trials'][0]['events'].pop()
        legacy = self.journal([sample(14, 'turn', 7)])
        legacy['trials'][0]['summary']['configuration'] = {}
        for document, expected in ((running, 'trial_not_finished'), (truncated, 'incomplete_or_inconsistent_events'),
                                   (legacy, 'unsupported_route')):
            with self.subTest(reason=expected):
                row = self.result(document)
                self.assertEqual(row['software_status'], 'unusable_log')
                self.assertEqual(row['reason'], expected)
                self.assertIsNone(row['turn_started_monotonic_s'])

    def test_completion_without_first_sighting_and_regressed_clock_are_unusable(self):
        for samples, expected in (
            ([sample(14, 'turn', 7), sample(15, 'follow', 8)], 'missing_or_invalid_first_sighting'),
            ([sample(14, 'turn', 7), sample(14, 'align', 6, 'turn_angle_reached')], 'invalid_sample'),
        ):
            with self.subTest(reason=expected):
                self.assertEqual(self.result(self.journal(samples))['reason'], expected)

    def test_impossible_final_turn_transitions_cannot_report_recentering(self):
        start = sample(0, 'turn', 5)
        align = sample(0, 'align', 6, 'turn_angle_reached')
        done = sample(1, 'follow', 8)
        for samples in (
            [start, align, sample(0, 'follow', 7), done],
            [start, align, sample(0, 'turn', 7), done],
            [start, align, sample(1, 'align', 7), done],
            [start, align, done, sample(0, 'align', 9)],
        ):
            with self.subTest(samples=samples):
                row = self.result(self.journal(samples, short=True))
                self.assertEqual(row['software_status'], 'unusable_log')
                self.assertEqual(row['reason'], 'invalid_final_turn_transition')
                self.assertIsNone(row['recentered_elapsed_s'])

    def test_cli_stdout_matches_analysis_and_never_rewrites_the_export(self):
        record = self.journal([sample(14, 'turn', 5)])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'trial export.json'
            source = json.dumps(record).encode()
            path.write_bytes(source)
            completed = subprocess.run([sys.executable, '-I', '-B', str(SCRIPT), str(path)],
                                       capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(completed.stdout), summarize(record))
            self.assertEqual(path.read_bytes(), source)

    def test_duplicate_trial_ids_are_not_counted_twice(self):
        document = self.journal([sample(14, 'turn', 7)])
        document['trials'] *= 2
        with self.assertRaisesRegex(ValueError, 'duplicate trial ID'):
            summarize(document)
