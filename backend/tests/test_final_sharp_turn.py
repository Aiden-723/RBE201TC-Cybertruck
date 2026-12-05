import json
from pathlib import Path
import tempfile
import unittest

from basic_line_follower import CENTER, WHITE
from imu_heading import ImuHeading
from line_trials import LineTrials
from motor_control import MotorControl
from route_progress import RouteProgress
from test_autonomous_motor_bridge import Wire
from test_basic_line_follower import Clock, Feed
from track_imu_follower import TrackImuFollower


ROUTE_PATH = Path(__file__).resolve().parents[2] / 'deploy' / 'imu_route.json'
RIGHT_BRANCH = (1, 0, 0, 0)
RIGHT_EDGE = (1, 1, 1, 0)


class FinalSharpTurnTests(unittest.TestCase):
    def start_trial(self, *, reference=False, route=None, event_sink=None):
        self.clock = Clock()
        self.feed = Feed(self.clock)
        self.imu = ImuHeading(clock=self.clock)
        self.entry_yaw = -100
        self.imu.accept((0, 0, self.entry_yaw))
        self.imu.calibrate()
        self.wire = Wire()
        self.motor = MotorControl(self.wire, clock=self.clock, mode='pwm', startup_boost=True)
        config = json.loads(ROUTE_PATH.read_text()) if route is None else route
        self.follower = TrackImuFollower(
            self.motor, self.feed, self.imu, config, clock=self.clock, threaded=False,
        )
        self.addCleanup(self.motor.close)
        self.addCleanup(self.follower.close)
        if reference:
            # Restore only the pre-d39ae08 threshold on the current controller.
            self.follower.sharp_minimum_reacquire_angle = 145.0
        self.follower.event_sink = event_sink
        self.owner = self.follower.start()
        self.seq = 0
        if route is None:
            self.follower.turn_index = 14  # Approach after the previous 14 bends.
        self.tick(CENTER)
        self.tick(CENTER)

    def tick(self, values, right_angle=0):
        self.clock.now += .03
        if values is not None:  # None reuses the preceding probe frame.
            self.feed.publish(reversed(values))
        yaw = (self.entry_yaw - right_angle + 180) % 360 - 180
        self.imu.accept((0, 0, yaw))
        self.seq += 1
        self.follower.heartbeat(self.owner, self.seq, speed=650)
        return self.follower.tick()

    def begin_final_turn(self, *, expected_turns=15):
        self.assertEqual(len(self.follower.turns), expected_turns)
        self.assertEqual(self.follower.turns[-1], 'right')
        for pattern in ((0, 0, 0, 0), RIGHT_BRANCH):
            self.assertFalse(self.tick(pattern)['next_turn_ready'])
            self.assertEqual(self.motor.snapshot()['outputs'], [650] * 4)
        self.assertFalse(self.tick(CENTER)['next_turn_ready'])
        self.assertTrue(self.tick(CENTER)['next_turn_ready'])
        for count in (1, 2):
            state = self.tick(WHITE)
            self.assertEqual(state['white_samples'], count)
            self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        state = self.tick(WHITE)
        self.assertEqual(state['reason'], 'route_turn_right')
        self.assertEqual(state['turn_entry_heading_deg'], 0)
        self.assertEqual(self.motor.snapshot()['outputs'], [650, 650, -650, -650])

    def test_sharp_turn_accepts_line_at_120_across_imu_wrap(self):
        self.start_trial()
        self.begin_final_turn()
        for angle in (22, 56, 90, 116, 119):
            result = self.tick(RIGHT_EDGE, right_angle=angle)
            self.assertEqual(result['phase'], 'turn')
        self.assertEqual(self.tick(RIGHT_EDGE, right_angle=120)['phase'], 'align')
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        self.tick(CENTER, right_angle=120)
        state = self.tick(CENTER, right_angle=120)
        self.assertEqual(state['turn_index'], 15)
        self.assertEqual(state['phase'], 'follow')
        self.assertEqual(self.motor.snapshot()['outputs'], [650] * 4)

    def test_sharp_turn_stops_at_180_if_exit_line_is_missing(self):
        self.start_trial()
        self.begin_final_turn()
        for angle in (30, 67, 101, 139, 179):
            self.assertEqual(self.tick(WHITE, right_angle=angle)['phase'], 'turn')
        state = self.tick(WHITE, right_angle=180)
        self.assertFalse(state['running'])
        self.assertEqual(state['reason'], 'turn_angle_limit')
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)

    def test_line_loss_at_connector_does_not_trigger_sharp_turn(self):
        self.start_trial()
        self.tick(RIGHT_BRANCH)
        self.tick(CENTER)
        state = self.tick(WHITE)
        self.assertEqual(state['reason'], 'line_lost')
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)

    def test_ordinary_turn_retains_130_degree_limit_with_sharp_turn_configured(self):
        self.start_trial()
        self.follower.turn_index = 0
        self.tick((0, 0, 0, 1))
        for _ in range(3):
            state = self.tick(WHITE)
        self.assertEqual(state['reason'], 'route_turn_left')
        for angle in (30, 64, 98, 129):
            self.assertEqual(self.tick(WHITE, right_angle=-angle)['phase'], 'turn')
        self.assertEqual(self.tick(WHITE, right_angle=-130)['reason'], 'turn_angle_limit')

    def compare_thresholds(self, trace, *, at_120, at_145):
        # SOFTWARE_FIXTURE: fixed input, not a model of vehicle motion. Use a
        # fresh controller and fake wire for each variant; stop feeding a run
        # once it halts, just as an ended run cannot consume later frames.
        for reference, expected in ((False, at_120), (True, at_145)):
            with self.subTest(threshold=145 if reference else 120):
                self.start_trial(reference=reference)
                self.begin_final_turn()
                observed = []
                for angle, probes in trace:
                    state = self.tick(probes, right_angle=angle)
                    if not state['running']:
                        self.assertEqual(state['turn_index'], 14)
                        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
                        self.assertEqual(self.wire.packets[-1], b'$pwm:0,0,0,0#')
                        observed.append(state['reason'])
                        break
                    phase = state['phase']
                    self.assertEqual(state['turn_index'], 15 if phase == 'follow' else 14)
                    observed.append(phase)
                self.assertEqual(observed, expected)

    def test_compare_earlier_line_requires_two_distinct_center_frames(self):
        self.compare_thresholds(
            [(119, WHITE), (120, RIGHT_EDGE), (125, CENTER), (130, None), (135, CENTER)],
            at_120=['turn', 'align', 'align', 'align', 'follow'],
            at_145=['turn', 'turn', 'turn', 'turn', 'turn'],
        )

    def test_compare_transient_early_sighting_is_not_a_completed_turn(self):
        self.compare_thresholds(
            [(130, RIGHT_EDGE), (132, WHITE), (145, RIGHT_EDGE), (146, CENTER), (147, CENTER)],
            at_120=['align', 'line_not_found_after_turn'],
            at_145=['turn', 'turn', 'align', 'align', 'follow'],
        )

    def test_compare_cached_sighting_cannot_trigger_either_threshold(self):
        shared = ['turn', 'turn', 'turn', 'align', 'align', 'follow']
        self.compare_thresholds(
            [(119, RIGHT_EDGE), (120, None), (145, None), (146, RIGHT_EDGE), (147, CENTER), (148, CENTER)],
            at_120=shared, at_145=shared,
        )

    def test_compare_both_stop_at_limit_with_no_exit_line(self):
        shared = ['turn', 'turn', 'turn', 'turn_angle_limit']
        self.compare_thresholds(
            [(120, WHITE), (145, WHITE), (179, WHITE), (180, WHITE)],
            at_120=shared, at_145=shared,
        )

    def test_compare_both_stop_on_invalid_probe_frame(self):
        shared = ['turn', 'invalid_line_values']
        self.compare_thresholds(
            [(119, WHITE), (150, (1, 1, 2, 0))], at_120=shared, at_145=shared,
        )

    def test_short_route_trial_export_records_alignment_completion_and_failure(self):
        route = json.loads(ROUTE_PATH.read_text())
        route['turns'] = route['turns'][-1:]
        layout = ROUTE_PATH.parents[1] / 'frontend' / 'route-layout.json'
        self.assertIsNone(RouteProgress.load(layout, route['turns'], final_sharp_right=True))
        for reference in (False, True):
            for found_exit in (False, True):
                with self.subTest(reference=reference, found_exit=found_exit):
                    temp = tempfile.TemporaryDirectory()
                    self.addCleanup(temp.cleanup)
                    store = LineTrials(temp.name, {'fixture': 'SOFTWARE_FIXTURE', 'route': route})
                    self.addCleanup(store.close)
                    self.start_trial(reference=reference, route=route, event_sink=store.observe)
                    self.assertEqual(self.follower.snapshot()['turn_index'], 0)
                    self.begin_final_turn(expected_turns=1)
                    self.tick(WHITE, right_angle=120)
                    if found_exit:
                        self.tick(RIGHT_EDGE, right_angle=145)
                        self.tick(CENTER, right_angle=145)
                        self.tick(None, right_angle=145)
                        self.tick(CENTER, right_angle=145)
                        self.follower.stop()
                    else:
                        self.tick(WHITE, right_angle=179)
                        self.tick(WHITE, right_angle=180)
                    store.flush()
                    self.assertIsNone(store.snapshot()['error'])
                    data = store.export()
                    self.assertEqual(data['motion_feedback'], 'unverified')
                    (trial,) = data['trials']
                    samples = [event for event in trial['events'] if event['event'] == 'sample']
                    start = next(e for e in samples if (e['turn_index'], e['phase']) == (0, 'turn'))
                    self.assertEqual(start['reason'], 'route_turn_right')
                    self.assertEqual(start['turn_entry_heading_deg'], 0)
                    summary = trial['summary']
                    self.assertEqual(summary['status'], 'finished')
                    if found_exit:
                        aligned = next(e for e in samples if (e['turn_index'], e['phase']) == (0, 'align'))
                        finished = next(e for e in samples if (e['turn_index'], e['phase']) == (1, 'follow'))
                        self.assertEqual(aligned['reason'], 'turn_angle_reached')
                        self.assertEqual(aligned['motor']['outputs'], [0] * 4)
                        self.assertEqual(finished['values'], list(CENTER))
                        self.assertAlmostEqual(aligned['monotonic'] - start['monotonic'], .06)
                        self.assertAlmostEqual(finished['monotonic'] - start['monotonic'], .15)
                        self.assertEqual(summary['stop_reason'], 'operator_stop')
                    else:
                        self.assertFalse(any(e['phase'] == 'align' or e['turn_index'] == 1 for e in samples))
                        self.assertEqual(summary['stop_reason'], 'turn_angle_limit')
                        self.assertEqual(summary['final_state']['event'], 'failure')
                        self.assertEqual(self.wire.packets[-1], b'$pwm:0,0,0,0#')
