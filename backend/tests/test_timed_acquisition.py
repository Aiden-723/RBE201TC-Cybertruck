"""SOFTWARE_FIXTURE only: queued timing events, memory DHT and temporary disk."""
import copy
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from acquisition import AcquisitionError, AcquisitionManager
from experiment_log import COURSE_FIELDS, FIELDS, RunLog
from route_progress import RouteProgress
from station_calibration import template

IDS = tuple(f'S{i:02}' for i in range(1, 35))


class Feed:
    def __init__(self):
        self.source = {'status': 'starting'}
        self.reads = 0

    def read(self):
        self.reads += 1
        return copy.deepcopy(self.source)

    def publish(self, *, status='live', temperature=23, stamp=None, mono=None):
        self.source = {'status': status, 'monotonic': time.monotonic() if mono is None else mono,
                       'sampled_at': stamp or datetime.now(timezone.utc).isoformat(),
                       'successes': self.reads + 1, 'failures': int(status == 'error'),
                       'value': {'temperature_c': temperature, 'humidity_pct': 51},
                       'error': 'SOFTWARE_FIXTURE_CHECKSUM_FAILURE',
                       'last_good': {'value': {'temperature_c': 77, 'humidity_pct': 99}}}


class TimedTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='SOFTWARE_FIXTURE_TIMED_')
        self.addCleanup(self.directory.cleanup)
        self.feed = Feed()
        root = Path(__file__).resolve().parents[2]
        route = json.loads((root / 'deploy/imu_route.json').read_text())
        progress = RouteProgress.load(root / 'frontend/route-layout.json', route['turns'],
                                      final_sharp_right=route['final_sharp_right'])
        self.layout = json.loads((root / 'frontend/route-layout.json').read_text())
        self.assertEqual(progress.station_ids, tuple(p['id'] for p in self.layout['stations']))
        self.manager = AcquisitionManager(self.directory.name, self.forbidden_fetch,
                                          read_marker_dht=self.feed.read, timed_layout=self.layout, timeout=.4)
        self.addCleanup(self.manager.close)

    @staticmethod
    def forbidden_fetch(*_):
        raise AssertionError('timed capture must not perform HTTP fetch or own hardware')

    def wait(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            if time.monotonic() > deadline:
                self.fail('timed worker did not reach expected state: ' + repr(self.manager.snapshot()))
            time.sleep(.005)

    def start(self, key='SOFTWARE_FIXTURE_ROUTE'):
        self.manager.observe_timing({'kind': 'start', 'run_key': key, 'monotonic': time.monotonic()})
        self.wait(lambda: self.manager.timed_measurements(key) is not None)
        return self.manager.timed_measurements(key)

    def point(self, sid='S01', key='SOFTWARE_FIXTURE_ROUTE', **changes):
        event = {'kind': 'point', 'run_key': key, 'monotonic': time.monotonic(),
                 'scheduled_monotonic': time.monotonic() - .002,
                 'triggered_at': datetime.now(timezone.utc) - timedelta(milliseconds=2),
                 'station_id': sid, 'turn_index': 0, 'offset_s': 1}
        event.update(changes)
        self.manager.observe_timing(event)
        self.wait(lambda: any(p['station_id'] == sid for p in self.manager.timed_measurements(key)['points']))
        return event

    def end(self, key='SOFTWARE_FIXTURE_ROUTE', **changes):
        event = {'kind': 'end', 'run_key': key, 'monotonic': time.monotonic(),
                 'reason': 'operator_stop', 'missed_station_ids': list(IDS[1:])}
        event.update(changes)
        self.manager.observe_timing(event)
        self.wait(lambda: not self.manager.timed_measurements(key)['recording'])
        return self.manager.timed_measurements(key)

    def points(self, key='SOFTWARE_FIXTURE_ROUTE'):
        return self.manager.timed_measurements(key)['points']

    def terminal(self, status='success'):
        self.wait(lambda: self.points()[-1]['status'] == status)
        return self.points()[-1]

    def formal(self):
        identities = {'group_id': 'SOFTWARE_FIXTURE_GROUP', 'room_id': 'SOFTWARE_FIXTURE_ROOM',
                      'calibration_id': 'SOFTWARE_FIXTURE_SURVEY'}
        calibration = template(self.layout)
        calibration.update(**identities, position_tolerance_m=.1, tolerance_basis='SOFTWARE_FIXTURE')
        calibration['coordinate_system'].update(origin='O', x_axis='east', y_axis='north')
        for i, p in enumerate(calibration['stations']):
            p.update(x_m=i, y_m=i / 10, sensor_height_m=.1, evidence_ref='survey:' + p['id'])
        calibration['stations'].reverse()
        return {'action': 'start_run', 'trigger': 'timed', 'purpose': 'room_moving',
                **identities, 'calibration': calibration}

    def test_default_start_creates_bench_run_without_manual_task_and_every_start_is_new(self):
        state = self.manager.snapshot()
        self.assertTrue(state['timed_enabled']); self.assertTrue(state['timed_ready'])
        self.assertFalse(state['timed_running']); self.assertFalse(state['marker_enabled'])
        first = self.start(); self.assertEqual(first['expected'], 34)
        self.assertEqual(self.manager.snapshot()['selected_run']['purpose'], 'bench_diagnostic')
        self.point(); self.feed.publish(); self.terminal()
        first = self.end()
        self.assertFalse(first['recording']); self.assertIsNone(first['error'])
        second = self.start('SOFTWARE_FIXTURE_SECOND')
        self.assertNotEqual(second['run_id'], first['run_id'])
        self.assertEqual(second['points'], [])
        self.assertIsNone(self.manager.timed_measurements('SOFTWARE_FIXTURE_ROUTE'))
        self.end('SOFTWARE_FIXTURE_SECOND')
        self.assertEqual(len(self.manager.snapshot()['runs']), 2)

    def test_trigger_durable_before_dht_read_and_only_new_published_value_is_used(self):
        self.feed.publish(temperature=77)
        self.start()
        observed = []
        original = self.manager.timed_capture.read_dht
        def inspect():
            run_id = self.manager.timed_capture.log.run_id
            rows = list(self.manager.timed_capture.log.records.values())
            observed.append((run_id, rows[0]['Status']))
            self.assertIn(b'pending', self.manager.timed_capture.log.path.read_bytes())
            return original()
        with patch.object(self.manager.timed_capture, 'read_dht', side_effect=inspect):
            self.point(); self.wait(lambda: bool(observed))
            self.assertEqual(self.points()[0]['status'], 'pending')
            self.feed.publish(temperature=24); row = self.terminal()
        self.assertEqual(row['temperature_c'], 24); self.assertEqual(row['humidity_pct'], 51)
        self.assertEqual(observed[0][1], 'pending')
        self.end()

    def test_csv_fields_sources_actual_sample_time_and_manifest_history_round_trip(self):
        self.start(); self.point(turn_index=4, offset_s=12)
        self.feed.publish(); self.terminal()
        report = self.end()
        _, raw = self.manager.export(report['run_id'], 'csv')
        reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
        self.assertEqual(tuple(reader.fieldnames), FIELDS)
        self.assertEqual(tuple(reader.fieldnames[:8]), COURSE_FIELDS)
        row = list(reader)[0]
        self.assertEqual(row['StationID'], 'S01')
        self.assertEqual([row[k] for k in ('X_m', 'Y_m', 'SensorHeight_m')], ['', '', ''])
        self.assertEqual(row['Trigger_source'], 'timed_route/passive_next_result')
        self.assertEqual(row['Sampled_at'], self.feed.source['sampled_at'])
        self.assertIn('turn_index=4; offset_s=12', row['Motion_evidence'])
        manifest = json.loads(self.manager.export(report['run_id'], 'manifest')[1])
        self.assertEqual(manifest['association_mode'], 'automatic_timed')
        self.assertEqual(manifest['motion_policy'], 'timed_route')
        summary = manifest['timed_capture']
        self.assertEqual((summary['expected'], summary['recorded'], summary['successful']), (34, 1, 1))
        self.assertEqual(summary['missed_station_ids'], list(IDS[1:]))
        self.assertEqual(summary['points'][0]['offset_s'], 12)
        self.assertEqual(manifest['raw_csv_sha256'], hashlib.sha256(raw).hexdigest())
        replacement = AcquisitionManager(self.directory.name, self.forbidden_fetch)
        self.addCleanup(replacement.close)
        self.assertEqual(replacement.export(report['run_id'], 'csv')[1], raw)
        self.assertEqual(replacement.snapshot(report['run_id'])['selected_run']['timed_capture'], summary)
        self.assertIsNone(replacement.timed_measurements('SOFTWARE_FIXTURE_ROUTE'))

    def test_formal_measured_exact_ids_bind_by_id_not_submission_or_event_order(self):
        self.manager.command(self.formal())
        self.wait(lambda: self.manager.snapshot()['timed_prepared_run_id'] is not None)
        prepared = self.manager.snapshot()['timed_prepared_run_id']
        self.assertFalse(self.manager.snapshot(prepared)['selected_run']['interrupted'])
        self.assertEqual(self.start()['run_id'], prepared)
        self.point('S07'); self.feed.publish(temperature=26); self.terminal()
        report = self.end()
        row = self.manager.snapshot(prepared)['selected_run']['events'][0]
        self.assertEqual(row['StationID'], 'S07'); self.assertEqual(row['X_m'], 6)
        self.assertEqual(row['Y_m'], .6); self.assertEqual(row['GroupID'], 'SOFTWARE_FIXTURE_GROUP')
        self.assertEqual(report['points'][0]['station_id'], 'S07')
        manifest = json.loads(self.manager.export(prepared, 'manifest')[1])
        self.assertEqual(manifest['RunID'], row['RunID'])
        calibration = manifest['metadata']['calibration']
        expected = self.formal()['calibration']
        expected['stations'].reverse()
        self.assertEqual(calibration, expected)
        self.assertEqual(row['Notes'], calibration['stations'][6]['evidence_ref'])
        reopened = AcquisitionManager(self.directory.name, self.forbidden_fetch)
        self.addCleanup(reopened.close)
        self.assertEqual(json.loads(reopened.export(prepared, 'manifest')[1]), manifest)

    def test_formal_rejects_wrong_calibration_before_creating_or_reserving_a_run(self):
        for key in ('group_id', 'room_id', 'calibration_id'):
            payload = self.formal()
            payload[key] += '_OTHER'
            with self.subTest(key=key), self.assertRaisesRegex(AcquisitionError, 'identity_mismatch'):
                self.manager.command(payload)
        for mutate in (lambda d: d.update(layout_id='OTHER'), lambda d: d['stations'].pop(),
                       lambda d: d['stations'][0].update(id='S99'), lambda d: d['stations'][0].update(id='S01'),
                       lambda d: d['stations'][0].update(scheduled_offset_s=1),
                       lambda d: d['stations'][0].update(x_m=None)):
            payload = self.formal()
            mutate(payload['calibration'])
            with self.assertRaisesRegex(AcquisitionError, 'invalid_timed_calibration'):
                self.manager.command(payload)
        for extra in ({}, {'stations': []}, {'calibration': self.formal()['calibration'], 'stations': []}):
            payload = self.formal()
            del payload['calibration']
            with self.assertRaisesRegex(AcquisitionError, 'timed_calibration_required'):
                self.manager.command({**payload, **extra})
        self.assertEqual(self.manager.snapshot()['runs'], [])
        self.assertFalse(self.manager.snapshot()['timed_preparing'])

    def test_formal_rejects_marker_and_stationary_when_timed_selected(self):
        payload = self.formal()
        broken = copy.deepcopy(payload); broken['trigger'] = 'marker'
        with self.assertRaisesRegex(AcquisitionError, 'marker_capture_unavailable'): self.manager.command(broken)
        broken = copy.deepcopy(payload); broken['purpose'] = 'room_stationary'
        with self.assertRaisesRegex(AcquisitionError, 'purpose_mismatch'): self.manager.command(broken)
        self.assertEqual(self.manager.snapshot()['runs'], [])

    def test_manual_log_stays_open_and_unmodified_during_automatic_route(self):
        self.manager.command({'action': 'start_run', 'purpose': 'bench_diagnostic'})
        self.manager.worker.join(2)
        manual = self.manager.log
        with self.assertRaisesRegex(AcquisitionError, 'run_already_open'):
            self.manager.command(self.formal())
        self.start(); self.point(); self.feed.publish(); self.terminal(); self.end()
        self.assertIs(self.manager.log, manual); self.assertFalse(manual.closed)
        self.assertEqual(manual.records, {})
        self.assertEqual(self.manager.snapshot()['active_run_id'], manual.run_id)
        self.assertEqual(len(self.manager.snapshot()['runs']), 2)

    def test_formal_next_point_cancels_old_window_without_reusing_a_publication(self):
        self.manager.command(self.formal())
        self.wait(lambda: self.manager.snapshot()['timed_prepared_run_id'] is not None)
        self.start(); self.point()
        self.feed.publish(temperature=21); self.terminal()
        self.point('S02', offset_s=5)
        time.sleep(.06)
        self.assertEqual(self.points()[1]['status'], 'pending')
        self.point('S03', turn_index=2, offset_s=4)
        self.assertEqual(self.points()[1]['status'], 'timeout')
        self.feed.publish(temperature=25); self.terminal()
        report = self.end()
        self.assertEqual([p['temperature_c'] for p in report['points']], [21, None, 25])

    def test_bench_fallback_preserves_the_original_timestamp_and_marks_the_source(self):
        self.manager.timed_capture.timeout = .15
        stamp = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        self.feed.publish(temperature=22, stamp=stamp, mono=time.monotonic() - 1)
        self.start()
        self.point()
        point = self.terminal()
        self.assertEqual(point['sample_source'], 'recent_good_fallback')
        self.assertEqual(point['sampled_at'], stamp)
        self.assertEqual(point['temperature_c'], 22)
        report = self.end()
        manifest = json.loads(self.manager.export(report['run_id'], 'manifest')[1])
        self.assertEqual(manifest['timed_capture']['points'][0], point)
        rows = self.manager.snapshot(report['run_id'])['selected_run']['events']
        self.assertEqual(rows[0]['Sampled_at'], stamp)

    def test_timeout_failure_cancel_keep_values_blank_without_valid_recent_data(self):
        self.manager.timed_capture.timeout = .08
        self.start(); self.point(); self.terminal('timeout')
        self.point('S02'); self.feed.publish(status='error'); self.terminal('sensor_failure')
        self.point('S03'); report = self.end()
        self.assertEqual([p['status'] for p in report['points']], ['timeout', 'sensor_failure', 'cancelled'])
        self.assertTrue(all(p['temperature_c'] is None and p['humidity_pct'] is None for p in report['points']))
        rows = self.manager.snapshot(report['run_id'])['selected_run']['events']
        self.assertTrue(all(r['Temperature_°C'] == r['Humidity_%RH'] == '' for r in rows))

    def test_stop_cutoff_rejects_post_stop_publication_even_if_worker_processes_later(self):
        self.start(); self.point()
        entered, release = threading.Event(), threading.Event()
        original = self.manager.timed_capture.read_dht
        def blocked():
            entered.set(); release.wait(2); return original()
        with patch.object(self.manager.timed_capture, 'read_dht', side_effect=blocked):
            self.assertTrue(entered.wait(1))
            stop = time.monotonic()
            self.manager.observe_timing({'kind': 'end', 'run_key': 'SOFTWARE_FIXTURE_ROUTE',
                                         'monotonic': stop, 'reason': 'stop', 'missed_station_ids': []})
            # read_dht may already be inflight, but publication timestamps may
            # not overrun a queued stop boundary.
            self.feed.publish(mono=stop + .05)
            release.set()
            self.wait(lambda: not self.manager.timed_measurements('SOFTWARE_FIXTURE_ROUTE')['recording'])
        self.assertEqual(self.points()[0]['status'], 'cancelled')

    def test_duplicate_start_point_wrong_run_events_and_late_sample_do_not_shift_rows(self):
        first = self.start()
        self.manager.observe_timing({'kind': 'start', 'run_key': first['run_key'], 'monotonic': time.monotonic()})
        event = self.point(); self.manager.observe_timing(event)
        self.manager.observe_timing(dict(event, run_key='SOFTWARE_FIXTURE_STALE', station_id='S02'))
        self.feed.publish(); self.terminal(); report = self.end()
        self.assertEqual(report['recorded'], 1)
        self.feed.publish(temperature=33); self.manager.observe_timing(dict(event, station_id='S02'))
        time.sleep(.06)
        self.assertEqual(self.manager.timed_measurements(first['run_key']), report)

    def test_get_and_driver_offer_do_not_lock_read_disk_or_read_sampler(self):
        self.start(); self.point(); self.feed.publish(); self.terminal()
        report = self.end()
        before = self.feed.reads
        with patch.object(Path, 'open', side_effect=AssertionError('no request disk')), \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('no request disk')):
            received = self.manager.timed_measurements(report['run_key'])
            received['points'][0]['temperature_c'] = -999
            self.assertEqual(self.manager.timed_measurements(report['run_key'])['points'][0]['temperature_c'], 23)
            self.manager.snapshot(report['run_id']); self.manager.export(report['run_id'], 'csv')
        self.assertEqual(self.feed.reads, before)
        # A held manager state lock cannot hold up the motor-thread offer.
        complete = threading.Event()
        with self.manager.lock:
            thread = threading.Thread(target=lambda: (self.manager.observe_timing({'kind': 'end',
                'run_key': 'SOFTWARE_FIXTURE_STALE', 'monotonic': time.monotonic(),
                'reason': 'stale', 'missed_station_ids': []}), complete.set()))
            thread.start(); self.assertTrue(complete.wait(.2))
        thread.join(1)

    def test_close_prepared_without_route_and_shutdown_pending_close_logs(self):
        self.manager.command(self.formal())
        self.wait(lambda: self.manager.snapshot()['timed_prepared_run_id'] is not None)
        run_id = self.manager.snapshot()['timed_prepared_run_id']
        self.manager.command({'action': 'close_run'})
        self.wait(lambda: self.manager.snapshot()['timed_prepared_run_id'] is None)
        self.assertIsNotNone(self.manager.snapshot(run_id)['selected_run']['closed_at'])
        self.start(); self.point(); self.manager.close()
        self.assertFalse(self.manager.timed_capture.thread.is_alive())
        self.assertEqual(self.points()[0]['status'], 'cancelled')
        self.assertFalse(self.manager.snapshot()['timed_ready'])

    def test_queued_start_during_slow_creation_preserves_point_and_end(self):
        entered, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            entered.set(); release.wait(2); return RunLog(*args, **kwargs)
        with patch('timed_acquisition.RunLog', side_effect=slow):
            self.manager.observe_timing({'kind': 'start', 'run_key': 'SOFTWARE_FIXTURE_ROUTE',
                                         'monotonic': time.monotonic()})
            self.assertTrue(entered.wait(1))
            mono = time.monotonic()
            self.manager.observe_timing({'kind': 'point', 'run_key': 'SOFTWARE_FIXTURE_ROUTE',
                'monotonic': mono, 'scheduled_monotonic': mono, 'triggered_at': datetime.now(timezone.utc),
                'station_id': 'S01', 'turn_index': 0, 'offset_s': 1})
            self.manager.observe_timing({'kind': 'end', 'run_key': 'SOFTWARE_FIXTURE_ROUTE',
                'monotonic': time.monotonic(), 'reason': 'stop', 'missed_station_ids': list(IDS[1:])})
            release.set()
            self.wait(lambda: self.manager.timed_measurements('SOFTWARE_FIXTURE_ROUTE') is not None and
                      not self.manager.timed_measurements('SOFTWARE_FIXTURE_ROUTE')['recording'])
        self.assertEqual(self.points()[0]['status'], 'cancelled')
        self.assertEqual(self.manager.snapshot()['selected_run']['timed_capture']['recorded'], 1)

    def test_finished_report_is_not_visible_before_final_export_cache(self):
        self.start()
        self.point('S01')
        self.feed.publish(temperature=21)
        self.wait(lambda: self.points() and self.points()[0]['status'] == 'success')
        capture = self.manager.timed_capture
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        remember = capture.remember

        def slow_final(log):
            if log.closed:
                entered.set()
                release.wait(2)
            remember(log)

        with patch.object(capture, 'remember', side_effect=slow_final):
            self.manager.observe_timing({'kind': 'end', 'run_key': 'SOFTWARE_FIXTURE_ROUTE',
                                         'monotonic': time.monotonic(), 'reason': 'operator_stop',
                                         'missed_station_ids': list(IDS[1:])})
            try:
                self.assertTrue(entered.wait(1))
                self.assertTrue(self.manager.timed_measurements('SOFTWARE_FIXTURE_ROUTE')['recording'])
                self.assertTrue(self.manager.snapshot()['timed_running'])
            finally:
                release.set()
            self.wait(lambda: not self.manager.timed_measurements('SOFTWARE_FIXTURE_ROUTE')['recording'])
        report = self.manager.timed_measurements('SOFTWARE_FIXTURE_ROUTE')
        manifest = json.loads(self.manager.export(report['run_id'], 'manifest')[1])
        self.assertIsNotNone(manifest['closed_at'])
        self.assertEqual(manifest['timed_capture']['missed_station_ids'], list(IDS[1:]))

    def test_all_34_expected_points_have_distinct_samples_and_complete_summary(self):
        self.start()
        for index, sid in enumerate(IDS):
            self.point(sid, turn_index=0 if index < 2 else min(15, 2 + 2 * ((index - 2) // 4)),
                       offset_s=(1, 5)[index] if index < 2 else (4, 8, 12, 16)[(index - 2) % 4])
            self.feed.publish(temperature=20 + index / 10)
            self.wait(lambda: self.points()[-1]['status'] == 'success')
        report = self.end(reason='route_complete', missed_station_ids=[])
        self.assertEqual((report['expected'], report['recorded'], report['successful']), (34, 34, 34))
        self.assertEqual([point['station_id'] for point in report['points']], list(IDS))
        manifest = json.loads(self.manager.export(report['run_id'], 'manifest')[1])
        self.assertTrue(manifest['timed_capture']['station_count_matched'])
        self.assertEqual(manifest['timed_capture']['missed_station_ids'], [])
        rows = self.manager.snapshot(report['run_id'])['selected_run']['events']
        self.assertEqual(len({row['Sampler_monotonic'] for row in rows}), 34)

    def test_disk_failure_before_pending_never_reads_or_invents_a_measurement(self):
        self.start(); log = self.manager.timed_capture.log
        before = self.feed.reads
        with patch.object(log, '_atomic', side_effect=OSError('SOFTWARE_FIXTURE_DISK_FAILURE')):
            mono = time.monotonic()
            self.manager.observe_timing({'kind': 'point', 'run_key': 'SOFTWARE_FIXTURE_ROUTE',
                'monotonic': mono, 'scheduled_monotonic': mono, 'triggered_at': datetime.now(timezone.utc),
                'station_id': 'S01', 'turn_index': 0, 'offset_s': 1})
            self.wait(lambda: self.manager.timed_measurements('SOFTWARE_FIXTURE_ROUTE')['error'] is not None)
        report = self.manager.timed_measurements('SOFTWARE_FIXTURE_ROUTE')
        self.assertEqual(report['recorded'], 0); self.assertFalse(report['recording'])
        self.assertIn('SOFTWARE_FIXTURE_DISK_FAILURE', report['error'])
        self.assertEqual(self.feed.reads, before)

    def test_id_only_recorder_still_accepts_bench_but_cannot_bind_a_formal_survey(self):
        manager = AcquisitionManager(self.directory.name, self.forbidden_fetch, read_marker_dht=self.feed.read,
                                     timed_station_ids=IDS)
        self.addCleanup(manager.close)
        with self.assertRaisesRegex(AcquisitionError, 'layout_unavailable'):
            manager.command(self.formal())
        manager.command({'action':'start_run', 'trigger':'timed', 'purpose':'bench_diagnostic'})
        self.wait(lambda: manager.snapshot()['timed_prepared_run_id'] is not None)
        self.assertEqual(manager.snapshot()['selected_run']['purpose'], 'bench_diagnostic')

    def test_missing_reader_or_empty_configuration_disable_timed_without_changing_manual(self):
        for kwargs in ({'timed_layout': self.layout}, {'read_marker_dht': self.feed.read},
                       {'timed_layout': self.layout, 'read_marker_dht': self.feed.read, 'sensor_only': True}):
            manager = AcquisitionManager(self.directory.name, self.forbidden_fetch, **kwargs)
            self.addCleanup(manager.close)
            self.assertFalse(manager.snapshot()['timed_enabled'])
            self.assertIsNone(manager.timed_measurements('arbitrary'))
            manager.observe_timing({'kind': 'start'})


if __name__ == '__main__':
    unittest.main()
