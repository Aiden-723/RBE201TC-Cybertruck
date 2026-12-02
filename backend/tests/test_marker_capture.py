"""Replay real controller interfaces using simulated probe and DHT data."""
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from basic_line_follower import CENTER, WHITE
from experiment_log import RunLog
from imu_heading import ImuHeading
from marker_capture import MarkerCapture, MarkerHit
from motor_control import MotorControl
from server import create_server
from test_autonomous_motor_bridge import Wire

BLACK = (0, 0, 0, 0)


class DetectorTests(unittest.TestCase):
    @staticmethod
    def detector():
        detector = MarkerCapture(lambda: datetime.now(timezone.utc), clock=lambda: 30)
        detector.observe({'event': 'start_armed'})
        return detector

    def test_third_black_confirms_immediately_with_first_black_timestamp(self):
        detector = self.detector()
        self.feed(detector, [CENTER, BLACK, BLACK])
        self.assertTrue(detector.events.empty())
        self.feed(detector, [BLACK], start=4)
        marker = detector.events.get_nowait()
        self.assertIsInstance(marker, MarkerHit)
        self.assertEqual(marker.monotonic, 2)
        self.assertTrue(detector.events.empty())

    def test_same_crossing_does_not_repeat_until_two_fresh_center_frames(self):
        detector = self.detector()
        self.feed(detector, [BLACK] * 6)
        self.assertEqual(detector.events.get_nowait().monotonic, 1)
        self.feed(detector, [CENTER], start=7)
        self.feed(detector, [CENTER], start=7)  # Cached, cannot re-arm.
        self.feed(detector, [BLACK] * 3, start=8)
        self.assertTrue(detector.events.empty())
        self.feed(detector, [CENTER, CENTER, BLACK, BLACK, BLACK], start=11)
        self.assertEqual(detector.events.get_nowait().monotonic, 13)
        self.assertTrue(detector.events.empty())

    def test_repeats_gaps_and_non_black_do_not_complete_a_streak(self):
        detector = self.detector()
        self.feed(detector, [BLACK, BLACK])
        self.feed(detector, [BLACK], start=2)  # Cached, cannot confirm.
        self.assertTrue(detector.events.empty())
        self.feed(detector, [BLACK, BLACK], start=4)  # Sample 3 was not observed.
        self.assertTrue(detector.events.empty())
        self.feed(detector, [WHITE, BLACK, BLACK], start=6)
        self.assertTrue(detector.events.empty())
        self.feed(detector, [BLACK], start=9)
        self.assertEqual(detector.events.get_nowait().monotonic, 7)

    def test_turning_alignment_and_segment_boundaries_do_not_combine_streaks(self):
        detector = self.detector()
        self.feed(detector, [BLACK, BLACK])
        self.feed(detector, [BLACK] * 3, start=3, phase='turn')
        self.feed(detector, [BLACK] * 3, start=6, phase='align')
        self.feed(detector, [BLACK], start=9)
        self.assertTrue(detector.events.empty())
        self.feed(detector, [BLACK, BLACK], start=10, segment=1)
        self.assertTrue(detector.events.empty())
        self.feed(detector, [BLACK], start=12, segment=1)
        self.assertEqual(detector.events.get_nowait().turn_index, 1)

    @staticmethod
    def feed(detector, patterns, *, start=1, phase='follow', segment=0):
        for frame, pattern in enumerate(patterns, start):
            detector.observe({'event': 'sample', 'phase': phase, 'turn_index': segment,
                              'sample_monotonic': frame, 'sample_count': frame, 'values': list(pattern)})


class MarkerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.imu = ImuHeading()
        self.motor = MotorControl(Wire(), mode='pwm')
        self.addCleanup(self.motor.close)
        self.sensors = TestSensors()
        self.server = create_server(port=0, motor=self.motor, sensors=self.sensors, imu=self.imu,
                                    route_config={'controller': 'track_imu', 'turns': ['left']},
                                    acquisition_dir=self.root.name)
        self.addCleanup(self.server.server_close)
        self.driver = self.server.driving_mode
        self.follower = self.driver.follower
        self.follower.threaded = False
        self.manager = self.server.acquisition
        self.sequence = 0

    def start(self, stations):
        self.manager.command({'action': 'start_run', 'purpose': 'room_moving', 'trigger': 'marker',
                              'group_id': 'SOFTWARE_FIXTURE', 'room_id': 'SOFTWARE_FIXTURE_ROOM',
                              'stations': stations})
        self.wait_for(lambda: self.manager.snapshot()['operation'] == 'marker')
        self.assertFalse(self.manager.snapshot()['marker_running'])
        self.start_route()

    def start_route(self):
        self.imu.accept((0, 0, 0))
        self.imu.calibrate()
        self.driver.command({'action': 'set_mode', 'mode': 'automatic'})
        self.owner = self.driver.command({'action': 'autonomy_start'})['autonomy_session']
        self.tick(CENTER)
        self.tick(CENTER)

    def tick(self, pattern):
        self.sequence += 1
        self.sensors.publish_probe(pattern)
        self.imu.accept((0, 0, 0))
        self.driver.command({'action': 'autonomy_heartbeat', 'autonomy_session': self.owner,
                             'seq': self.sequence})
        return self.follower.tick()

    def marker(self):
        for values in (BLACK, BLACK, BLACK, CENTER, CENTER):
            self.assertTrue(self.tick(values)['running'])

    def test_real_follow_dispatches_third_black_before_recovering_center(self):
        self.start([self.station(1, 0, 0)])
        self.tick(BLACK)
        self.tick(BLACK)
        self.assertEqual(self.manager.snapshot()['selected_run']['event_count'], 0)
        self.tick(BLACK)
        self.wait_for(lambda: self.manager.snapshot()['selected_run']['event_count'] == 1)
        self.assertEqual(self.manager.snapshot()['selected_run']['events'][0]['Status'], 'pending')
        for _ in range(3):
            self.assertTrue(self.tick(BLACK)['running'])
        self.sensors.publish_dht(21)
        self.wait_for(lambda: self.manager.snapshot()['selected_run']['status_counts'].get('success') == 1)
        run = self.end()
        self.assertEqual(run['event_count'], 1)
        self.assertTrue(run['marker_capture']['station_count_matched'])

    def end(self):
        self.driver.command({'action': 'stop'})
        self.wait_for(lambda: not self.manager.snapshot()['busy'])
        return self.manager.snapshot()['selected_run']

    @staticmethod
    def station(index, x, y):
        return {'station_id': f'S{index}', 'x_m': x, 'y_m': y, 'height_m': 0.1}

    def test_real_follow_events_save_distinct_fresh_samples_and_measured_positions(self):
        self.start([self.station(1, 0, 0), self.station(2, 1, 0), self.station(3, 0, 1)])
        self.sensors.publish_dht(11)
        self.marker()
        self.wait_for(lambda: self.manager.snapshot()['selected_run']['event_count'] == 1)
        self.assertEqual(self.manager.snapshot()['selected_run']['events'][0]['Status'], 'pending')
        for index in (1, 2, 3):
            if index > 1:
                self.marker()
            self.sensors.publish_dht(20 + index)
            self.wait_for(lambda: self.manager.snapshot()['selected_run']['status_counts'].get('success') == index)
        run = self.end()
        self.assertEqual(run['event_count'], 3)
        self.assertTrue(run['marker_capture']['station_count_matched'])
        _, raw = self.manager.export(run['run_id'], 'csv')
        _, manifest_raw = self.manager.export(run['run_id'], 'manifest')
        self.assertEqual(json.loads(manifest_raw)['row_count'], 3)
        rows = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
        self.assertEqual([row['StationID'] for row in rows], ['S1', 'S2', 'S3'])
        self.assertEqual([(row['X_m'], row['Y_m']) for row in rows], [('0', '0'), ('1', '0'), ('0', '1')])
        self.assertEqual([row['Temperature_°C'] for row in rows], ['21', '22', '23'])
        self.assertEqual(len({row['Sampler_monotonic'] for row in rows}), 3)

    def test_close_markers_keep_unmatched_and_unmeasured_events(self):
        self.start([self.station(1, 0, 0), self.station(2, 1, 0)])
        self.marker()
        self.marker()
        self.sensors.publish_dht(22)
        self.wait_for(lambda: self.manager.snapshot()['selected_run']['status_counts'].get('success') == 1)
        self.marker()
        run = self.end()
        self.assertFalse(run['marker_capture']['station_count_matched'])
        self.assertEqual([r['Status'] for r in run['events']], ['timeout', 'success', 'request_failure'])
        self.assertEqual(run['events'][2]['X_m'], '')

    def test_route_started_during_run_creation_can_capture_first_marker(self):
        creating, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow_create(*args, **kwargs):
            creating.set()
            self.assertTrue(release.wait(2))
            return RunLog(*args, **kwargs)

        with patch('acquisition.RunLog', side_effect=slow_create):
            self.manager.command({'action': 'start_run', 'purpose': 'bench_diagnostic', 'trigger': 'marker'})
            self.assertTrue(creating.wait(1))
            self.start_route()
            self.marker()
            self.sensors.publish_dht(24)
            release.set()
            self.wait_for(lambda: (self.manager.snapshot()['selected_run'] or {}).get(
                'status_counts', {}).get('success') == 1)
        run = self.end()
        self.assertEqual(run['events'][0]['StationID'], 'MARKER_01')
        self.assertEqual(run['events'][0]['X_m'], '')

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail('Recorder did not reach its expected state')
            time.sleep(0.01)


class TestSensors:
    directory = Path('SOFTWARE_FIXTURE_NOT_COURSE_DATA')

    def __init__(self):
        self.line = None
        self.successes = 0
        self.dht = {'status': 'starting'}

    def publish_probe(self, pattern):
        self.successes += 1
        self.line = {'status': 'live', 'value': list(pattern), 'monotonic': time.monotonic(),
                     'age_seconds': 0, 'successes': self.successes, 'failures': 0,
                     'physical_pins': [15, 18, 16, 11]}

    def publish_dht(self, temperature):
        self.dht = {'status': 'live', 'monotonic': time.monotonic(),
                    'sampled_at': datetime.now(timezone.utc).isoformat(), 'successes': temperature,
                    'value': {'temperature_c': temperature, 'humidity_pct': 50}}

    def one(self, name):
        return self.line if name == 'line_sensors' else self.dht
