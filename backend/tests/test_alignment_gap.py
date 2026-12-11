"""PWM post-turn alignment tests with fake GPIO, IMU clock and UART."""
import unittest

from basic_line_follower import CENTER, WHITE
from imu_heading import ImuHeading
from motor_control import MotorControl
from test_autonomous_motor_bridge import Wire
from test_basic_line_follower import Clock, Feed
from track_imu_follower import TrackImuFollower


class AlignmentGapTests(unittest.TestCase):
    def begin_turn(self, side='right', *, sharp=False):
        self.clock = Clock()
        self.feed = Feed(self.clock)
        self.imu = ImuHeading(clock=self.clock)
        self.imu.accept((0, 0, 0))
        self.imu.calibrate()
        self.wire = Wire()
        self.motor = MotorControl(self.wire, clock=self.clock, mode='pwm')
        self.addCleanup(self.motor.close)
        self.follower = TrackImuFollower(self.motor, self.feed, self.imu,
            {'turns': [side], 'final_sharp_right': sharp}, clock=self.clock, threaded=False)
        self.addCleanup(self.follower.close)
        self.sign = 1 if side == 'left' else -1
        self.edge = (0, 1, 1, 1) if side == 'left' else (1, 1, 1, 0)
        self.pivot = [-self.sign * 650] * 2 + [self.sign * 650] * 2
        self.owner = self.follower.start()
        self.seq = 0
        for _ in range(3):
            self.step(CENTER, 0)
        self.step((0, 0, 0, 1) if side == 'left' else (1, 0, 0, 0), 0)
        if sharp:
            self.step(CENTER, 0)
            self.step(CENTER, 0)
        for _ in range(3):
            state = self.step(WHITE, 0)
        self.assertEqual((state['phase'], state['reason']), ('turn', 'route_turn_' + side))

    def step(self, values, right_or_left_angle, *, dt=.03, fresh=True, imu_live=True):
        self.clock.now += dt
        if fresh:
            self.feed.publish(reversed(values))
        if imu_live:
            self.imu.accept((0, 0, self.sign * right_or_left_angle))
        self.seq += 1
        self.follower.heartbeat(self.owner, self.seq)
        return self.follower.tick()

    def establish_edge(self, *, angle=71.438, align_outputs=None):
        self.assertEqual(self.step(self.edge, angle)['reason'], 'turn_angle_reached')
        for delta in (1, 2, 4, 7):
            state = self.step(self.edge, angle + delta)
        self.assertEqual((state['phase'], state['turn_index']), ('align', 0))
        self.assertEqual(self.motor.snapshot()['outputs'], self.pivot if align_outputs is None else align_outputs)

    def assert_stopped(self, state, reason):
        self.assertEqual(state['reason'], reason)
        self.assertFalse(state['running'])
        self.assertFalse(self.motor.snapshot()['armed'])
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        self.assertEqual(state['turn_index'], 0)

    def test_ordinary_pwm_turn_hands_off_on_fresh_black_without_an_angle_floor(self):
        for side in ('left', 'right'):
            with self.subTest(side=side):
                self.begin_turn(side)
                self.assertEqual(self.step(WHITE, -3)['phase'], 'turn')
                self.assertEqual(self.step(CENTER, -3, fresh=False)['phase'], 'turn')
                caught = self.step(CENTER, -3)
                self.assertEqual((caught['phase'], caught['turn_index'], caught['reason']),
                                 ('align', 0, 'turn_angle_reached'))
                self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
                self.assertEqual(self.step(CENTER, -2)['turn_index'], 0)
                self.assertEqual(self.step(CENTER, -1)['turn_index'], 1)

    def test_ordinary_pwm_white_at_40_still_turns_and_stops_at_150(self):
        for side in ('left', 'right'):
            with self.subTest(side=side):
                self.begin_turn(side)
                for angle in (40, 129, 130, 149):
                    state = self.step(WHITE, angle)
                    self.assertEqual((state['phase'], state['reason']), ('turn', 'route_turn_' + side))
                    self.assertEqual(self.motor.snapshot()['outputs'], self.pivot)
                self.assert_stopped(self.step(WHITE, 150), 'turn_angle_limit')

    def test_late_black_can_handoff_without_extending_blind_alignment_pivot(self):
        self.begin_turn('left')
        self.assertEqual(self.step(WHITE, 130)['phase'], 'turn')
        caught = self.step(self.edge, 146)
        self.assertEqual((caught['phase'], caught['turn_index']), ('align', 0))
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        visible = self.step(self.edge, 147)
        self.assertEqual(visible['reason'], 'corner_offset')
        self.assertEqual(self.motor.snapshot()['outputs'], [650] * 4)
        wait = self.step(WHITE, 148)
        self.assertEqual((wait['running'], wait['reason']), (True, 'align_gap_wait'))
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        self.assertEqual(self.step(CENTER, 149)['turn_index'], 0)
        self.assertEqual(self.step(CENTER, 149)['turn_index'], 1)

    def test_early_handoff_does_not_extend_blind_pivot_below_60(self):
        self.begin_turn()
        self.assertEqual(self.step(self.edge, 40)['phase'], 'align')
        self.step(self.edge, 41)
        self.step(self.edge, 42)
        self.assertEqual(self.motor.snapshot()['outputs'], self.pivot)
        state = self.step(WHITE, 43)
        self.assertEqual((state['running'], state['reason']), (True, 'align_gap_wait'))
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)

    def test_single_white_after_right_or_left_edge_keeps_same_pivot_and_finishes_only_centered(self):
        for side in ('right', 'left'):
            with self.subTest(side=side):
                self.begin_turn(side)
                self.establish_edge()
                before = len(self.wire.packets)
                state = self.step(WHITE, 79.899, dt=.02)
                self.assertTrue(state['running'])
                self.assertEqual((state['phase'], state['turn_index'], state['reason']), ('align', 0, 'align_gap_hold'))
                self.assertEqual(state['line_gap_limit_s'], self.follower.white_pivot_hold_limit_s)
                self.assertEqual(self.motor.snapshot()['outputs'], self.pivot)
                self.assertTrue(all(packet == (f'$pwm:{",".join(map(str, self.pivot))}#').encode()
                                    for packet in self.wire.packets[before:]))
                state = self.step(CENTER, 85)
                self.assertEqual((state['turn_index'], state['center_samples']), (0, 1))
                self.assertFalse(state['line_gap_active'])
                self.assertEqual(self.step(CENTER, 85, fresh=False)['turn_index'], 0)
                state = self.step(CENTER, 85)
                self.assertEqual((state['phase'], state['turn_index']), ('follow', 1))
                self.assertEqual(self.motor.snapshot()['outputs'], [650] * 4)

    def test_sustained_white_expires_from_first_lost_sample(self):
        self.begin_turn()
        self.establish_edge()
        first = self.step(WHITE, 80)
        self.assertEqual(first['reason'], 'align_gap_hold')
        for angle in (82, 85, 88):
            state = self.step(WHITE, angle, dt=.10)
            self.assertTrue(state['running'])
            self.assertEqual(state['reason'], 'align_gap_hold')
        self.assertAlmostEqual(state['line_gap_elapsed_s'], .30)
        self.assert_stopped(self.step(WHITE, 91, dt=.101), 'line_gap_timeout')

    def test_cached_white_cannot_renew_budget_or_mask_a_stale_gpio_source(self):
        self.begin_turn()
        self.establish_edge()
        first = self.step(WHITE, 80)
        for interval in (.10, .15, .10):
            state = self.step(WHITE, 80, dt=interval, fresh=False)
            self.assertEqual(state['sample_count'], first['sample_count'])
            self.assertEqual(state['reason'], 'align_gap_hold')
        self.assertAlmostEqual(state['line_gap_elapsed_s'], .35)
        self.assert_stopped(self.step(WHITE, 80, dt=.06, fresh=False), 'stale_line_sample')

    def test_first_edge_touch_then_white_waits_at_zero_and_can_realign(self):
        self.begin_turn()
        self.step(self.edge, 72)
        state = self.step(WHITE, 72)
        self.assertTrue(state['running']); self.assertEqual(state['reason'], 'align_gap_wait')
        self.assertEqual(state['line_gap_limit_s'], self.follower.white_correction_hold_limit_s)
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        self.assertEqual(self.step(CENTER, 74)['turn_index'], 0)
        self.assertEqual(self.step(CENTER, 74)['turn_index'], 1)

    def test_a_white_between_center_frames_does_not_complete_the_turn(self):
        self.begin_turn()
        self.establish_edge()
        self.assertEqual(self.step(CENTER, 86)['center_samples'], 1)
        state = self.step(WHITE, 86)
        self.assertTrue(state['running']); self.assertEqual(state['reason'], 'align_gap_wait')
        self.assertEqual(state['center_samples'], 0)
        self.assertEqual(self.step(CENTER, 87)['turn_index'], 0)
        self.assertEqual(self.step(CENTER, 87)['turn_index'], 1)

    def test_angle_limit_preempts_the_white_hold(self):
        self.begin_turn()
        self.establish_edge(angle=121)
        self.assertEqual(self.step(WHITE, 129)['reason'], 'align_gap_hold')
        self.assert_stopped(self.step(WHITE, 130), 'turn_angle_limit')

    def test_flicker_does_not_buy_a_second_powered_gap(self):
        self.begin_turn()
        self.establish_edge()
        self.assertEqual(self.step(WHITE, 80)['reason'], 'align_gap_hold')
        self.step(self.edge, 81)
        self.step(self.edge, 82)
        state = self.step(WHITE, 83)
        self.assertTrue(state['running']); self.assertEqual(state['reason'], 'align_gap_wait')
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        self.assert_stopped(self.step(WHITE, 83, dt=.201), 'line_gap_timeout')

    def test_reappearance_after_deadline_does_not_clear_loss_limit(self):
        self.begin_turn()
        self.establish_edge()
        self.step(WHITE, 80)
        self.assert_stopped(self.step(CENTER, 89, dt=.401), 'line_gap_timeout')

    def test_sharp_turn_can_confirm_a_single_white_without_powering_a_gap(self):
        self.begin_turn(sharp=True)
        self.establish_edge(angle=120, align_outputs=[650] * 4)
        state = self.step(WHITE, 128)
        self.assertTrue(state['running']); self.assertEqual(state['reason'], 'align_gap_wait')
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        self.assertEqual(self.step(CENTER, 130)['turn_index'], 0)
        self.assertEqual(self.step(CENTER, 130)['turn_index'], 1)

    def test_software_stop_cancels_the_gap_without_resuming(self):
        self.begin_turn()
        self.establish_edge()
        self.step(WHITE, 80)
        self.assert_stopped(self.follower.stop(), 'operator_stop')
        before = list(self.wire.packets)
        self.assertFalse(self.follower.tick()['running'])
        self.assertEqual(self.wire.packets, before)

    def test_stale_imu_preempts_any_gap_extension(self):
        self.begin_turn()
        self.establish_edge()
        self.step(WHITE, 80)
        self.assert_stopped(self.step(WHITE, 80, dt=.41, imu_live=False), 'imu_not_live')

    def test_short_imu_outage_stops_motion_then_resumes_same_turn(self):
        self.begin_turn()
        paused = self.step(WHITE, 30, dt=.41, imu_live=False)
        self.assertEqual((paused['reason'], paused['running'], paused['phase']), ('imu_not_live', True, 'turn'))
        self.assertEqual(self.motor.snapshot()['outputs'], [0] * 4)
        resumed = self.step(WHITE, 32)
        self.assertEqual((resumed['reason'], resumed['turn_index']), ('route_turn_right', 0))
        self.assertEqual(self.motor.snapshot()['outputs'], self.pivot)

    def test_imu_wait_aborts_if_sensor_is_still_out_at_deadline(self):
        self.begin_turn()
        self.assertTrue(self.step(WHITE, 30, dt=.41, imu_live=False)['running'])
        for _ in range(3):
            self.assertTrue(self.step(WHITE, 30, dt=.3, imu_live=False)['running'])
        self.assert_stopped(self.step(WHITE, 30, dt=.11, imu_live=False), 'imu_not_live')


if __name__ == '__main__':
    unittest.main()
