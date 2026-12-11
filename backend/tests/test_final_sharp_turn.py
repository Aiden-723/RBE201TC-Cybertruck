import json
from pathlib import Path
import subprocess
import sys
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
            # Hypothetical single-setting change on current main, not a copy
            # of the historical controller. Never applied on the car.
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
        self.assertFalse(self.tick((0, 0, 0, 0))['next_turn_ready'])
        self.assertTrue(self.tick(RIGHT_BRANCH)['next_turn_ready'])
        self.assertEqual(self.motor.snapshot()['outputs'], [650] * 4)
        self.assertTrue(self.tick(CENTER)['next_turn_ready'])
        self.assertTrue(self.tick(CENTER)['next_turn_ready'])
        for count in (1, 2):
            state = self.tick(WHITE)
            self.assertEqual(state['white_samples'], count)
            self.assertEqual(self.motor.snapshot()['outputs'], [650] * 4)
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

    def test_sharp_turn_stops_at_260_if_exit_line_is_missing(self):
        self.start_trial()
        self.begin_final_turn()
        for angle in (30, 67, 101, 139, 179, 180, 220, 259):
            self.assertEqual(self.tick(WHITE, right_angle=angle)['phase'], 'turn')
            self.assertEqual(self.motor.snapshot()['outputs'], [650, 650, -650, -650])
        state = self.tick(WHITE, right_angle=260)
        self.assertFalse(state['running'])
        self.assertEqual(state['reason'], 'turn_angle_limit')
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)

    def test_sharp_turn_accepts_a_fresh_line_beyond_old_180_ceiling(self):
        self.start_trial()
        self.begin_final_turn()
        for angle in (75, 119, 179, 181, 219):
            self.assertEqual(self.tick(WHITE, right_angle=angle)['phase'], 'turn')
        state = self.tick(RIGHT_EDGE, right_angle=220)
        self.assertEqual((state['phase'], state['turn_index']), ('align', 14))
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        self.assertEqual(self.tick(CENTER, right_angle=221)['turn_index'], 14)
        self.assertEqual(self.tick(CENTER, right_angle=221)['turn_index'], 15)

    def test_sharp_right_edge_handoff_advances_instead_of_restarting_pivot(self):
        self.start_trial()
        self.begin_final_turn()
        for angle in (82, 119, 173, 220):
            self.assertEqual(self.tick(WHITE, right_angle=angle)['phase'], 'turn')
        caught = self.tick(RIGHT_EDGE, right_angle=224)
        self.assertEqual((caught['phase'], caught['reason']), ('align', 'turn_angle_reached'))
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        for bits in (RIGHT_EDGE, (1, 1, 0, 0), (1, 1, 0, 1), RIGHT_BRANCH):
            state = self.tick(bits, right_angle=225)
            self.assertEqual((state['phase'], state['turn_index'], state['reason']), ('align', 14, 'corner_offset'))
            self.assertEqual(self.motor.snapshot()['outputs'], [650] * 4)
        self.assertEqual(self.tick(CENTER, right_angle=225)['turn_index'], 14)
        self.assertEqual(self.tick(CENTER, right_angle=225)['turn_index'], 15)
        self.tick(RIGHT_EDGE, right_angle=225)
        self.assertEqual(self.tick(RIGHT_EDGE, right_angle=225)['reason'], 'track_right')
        self.assertEqual(self.motor.snapshot()['outputs'], [650, 650, -650, -650])

    def test_sharp_right_handoff_never_continues_forward_without_line(self):
        self.start_trial()
        self.begin_final_turn()
        for angle in (85, 154, 221):
            self.tick(WHITE, right_angle=angle)
        self.tick(RIGHT_EDGE, right_angle=224)
        self.assertEqual(self.tick(RIGHT_EDGE, right_angle=225)['reason'], 'corner_offset')
        for _ in range(7):
            state = self.tick(WHITE, right_angle=225)
            self.assertTrue(state['running'])
            self.assertEqual(state['reason'], 'align_gap_wait')
            self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        state = self.tick(WHITE, right_angle=225)
        self.assertFalse(state['running'])
        self.assertEqual(state['reason'], 'line_gap_timeout')
        self.assertEqual(state['turn_index'], 14)

    def test_line_loss_before_confirming_connector_does_not_trigger_sharp_turn(self):
        self.start_trial()
        self.tick((0, 0, 0, 0))
        self.tick(CENTER)
        for _ in range(3):
            state = self.tick(WHITE)
        self.assertEqual(state['reason'], 'line_lost')
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)

    def test_ordinary_turn_has_150_degree_limit_with_sharp_turn_configured(self):
        self.start_trial()
        self.follower.turn_index = 0
        self.tick((0, 0, 0, 1))
        for _ in range(3):
            state = self.tick(WHITE)
        self.assertEqual(state['reason'], 'route_turn_left')
        for angle in (30, 64, 98, 129, 130, 149):
            self.assertEqual(self.tick(WHITE, right_angle=-angle)['phase'], 'turn')
        self.assertEqual(self.tick(WHITE, right_angle=-150)['reason'], 'turn_angle_limit')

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
                    if state['reason'] == 'align_gap_wait':
                        self.assertEqual(phase, 'align')
                        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
                        observed.append(state['reason'])
                    else:
                        observed.append(phase)
                self.assertEqual(observed, expected)

    def test_compare_earlier_line_requires_two_distinct_center_frames(self):
        self.compare_thresholds(
            [(119, WHITE), (120, RIGHT_EDGE), (125, CENTER), (130, None), (135, CENTER)],
            at_120=['turn', 'align', 'align', 'align', 'follow'],
            at_145=['turn', 'turn', 'turn', 'turn', 'turn'],
        )

    def test_compare_both_can_recover_after_brief_alignment_gap(self):
        self.compare_thresholds(
            [(130, RIGHT_EDGE), (132, WHITE), (145, RIGHT_EDGE), (146, CENTER), (147, CENTER)],
            at_120=['align', 'align_gap_wait', 'align', 'align', 'follow'],
            at_145=['turn', 'turn', 'align', 'align', 'follow'],
        )

    def test_compare_alignment_gap_timeout_vs_continued_search(self):
        self.compare_thresholds(
            [(130, RIGHT_EDGE)] + [(132, WHITE)] * 8
            + [(145, RIGHT_EDGE), (146, CENTER), (147, CENTER)],
            at_120=['align'] + ['align_gap_wait'] * 7 + ['line_gap_timeout'],
            at_145=['turn'] * 9 + ['align', 'align', 'follow'],
        )

    def test_compare_cached_sighting_cannot_trigger_either_threshold(self):
        shared = ['turn', 'turn', 'turn', 'align', 'align', 'follow']
        self.compare_thresholds(
            [(119, RIGHT_EDGE), (120, None), (145, None), (146, RIGHT_EDGE), (147, CENTER), (148, CENTER)],
            at_120=shared, at_145=shared,
        )

    def test_compare_both_stop_at_limit_with_no_exit_line(self):
        shared = ['turn'] * 5 + ['turn_angle_limit']
        self.compare_thresholds(
            [(120, WHITE), (145, WHITE), (179, WHITE), (180, WHITE), (259, WHITE), (260, WHITE)],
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
        root = ROUTE_PATH.parents[1]
        self.assertIsNone(RouteProgress.load(root / 'frontend/route-layout.json', route['turns'],
                                             final_sharp_right=True))
        for reference in (False, True):
            for outcome in ('recentered', 'missing_line', 'lost_after_sight'):
                with self.subTest(reference=reference, outcome=outcome):
                    temp = tempfile.TemporaryDirectory()
                    self.addCleanup(temp.cleanup)
                    store = LineTrials(temp.name, {'fixture': 'SOFTWARE_FIXTURE', 'route': route})
                    self.addCleanup(store.close)
                    self.start_trial(reference=reference, route=route, event_sink=store.observe)
                    self.assertEqual(self.follower.snapshot()['turn_index'], 0)
                    self.begin_final_turn(expected_turns=1)
                    self.tick(WHITE, right_angle=120)
                    if outcome == 'missing_line':
                        self.tick(WHITE, right_angle=259)
                        self.tick(WHITE, right_angle=260)
                        stop_reason = 'turn_angle_limit'
                    else:
                        self.tick(RIGHT_EDGE, right_angle=224)
                        self.tick(RIGHT_EDGE, right_angle=225)
                        gap_frames = 8 if outcome == 'lost_after_sight' else 2
                        for _ in range(gap_frames):
                            self.tick(WHITE, right_angle=225)
                        if outcome == 'lost_after_sight':
                            stop_reason = 'line_gap_timeout'
                        else:
                            self.tick(RIGHT_EDGE, right_angle=225)
                            self.tick(CENTER, right_angle=225)
                            self.tick(None, right_angle=225)
                            self.tick(CENTER, right_angle=225)
                            self.follower.stop()
                            stop_reason = 'operator_stop'
                    self.assertEqual(self.wire.packets[-1], b'$pwm:0,0,0,0#')
                    store.flush()
                    self.assertIsNone(store.snapshot()['error'])
                    data = store.export()
                    self.assertEqual(data['motion_feedback'], 'unverified')
                    (trial,) = data['trials']
                    samples = [event for event in trial['events'] if event['event'] == 'sample']
                    start = next(e for e in samples if (e['turn_index'], e['phase']) == (0, 'turn'))
                    self.assertEqual(start['reason'], 'route_turn_right')
                    expected_tail = 'stop' if outcome == 'recentered' else 'failure'
                    self.assertEqual(trial['summary']['final_state']['event'], expected_tail)
                    if outcome != 'missing_line':
                        aligned = next(e for e in samples if (e['turn_index'], e['phase']) == (0, 'align'))
                        self.assertEqual(aligned['reason'], 'turn_angle_reached')
                        self.assertEqual(aligned['motor']['outputs'], [0] * 4)
                        self.assertIn('corner_offset', [e['reason'] for e in samples])
                        self.assertIn('align_gap_wait', [e['reason'] for e in samples])
                    if outcome == 'recentered':
                        finished = next(e for e in samples if (e['turn_index'], e['phase']) == (1, 'follow'))
                        self.assertEqual(finished['values'], list(CENTER))

                    # Use the real recorder output; an edge handoff, a gap,
                    # or a cached center frame must not count as completion.
                    export = Path(temp.name) / 'trial export.json'
                    export.write_text(json.dumps(data), encoding='utf-8')
                    result = subprocess.run(
                        [sys.executable, '-I', '-B', str(root / 'tools/summarize_final_turn.py'), str(export)],
                        check=True, capture_output=True, text=True)
                    (timing,) = json.loads(result.stdout)['trials']
                    self.assertEqual(timing['turn_started_monotonic_s'], start['monotonic'])
                    self.assertEqual(timing['stop_reason'], stop_reason)
                    if outcome == 'missing_line':
                        self.assertIsNone(timing['first_sight_elapsed_s'])
                    else:
                        self.assertAlmostEqual(timing['first_sight_elapsed_s'], .06)
                    if outcome == 'recentered':
                        self.assertEqual(timing['software_status'], 'recentered')
                        self.assertAlmostEqual(timing['recentered_elapsed_s'], .27)
                    else:
                        self.assertEqual(timing['software_status'], 'turn_not_recentered')
                        self.assertIsNone(timing['recentered_elapsed_s'])
