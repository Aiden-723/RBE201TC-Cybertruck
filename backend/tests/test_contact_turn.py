"""Mock motor tests for an already-driven corner that never went all WHITE."""
import unittest

from basic_line_follower import CENTER, WHITE
from imu_heading import ImuHeading
from motor_control import MotorControl
from test_autonomous_motor_bridge import Wire
from test_basic_line_follower import Clock, Feed
from track_imu_follower import TrackImuFollower


LEFT_WIDE = (0, 0, 0, 1)
RIGHT_WIDE = LEFT_WIDE[::-1]
FULL = (0, 0, 0, 0)


class ContactTurnTests(unittest.TestCase):
    def make(self, turns=('right','right','left'), *, sharp=False):
        self.clock = Clock()
        self.feed = Feed(self.clock)
        self.imu = ImuHeading(clock=self.clock)
        self.imu.accept((0,0,0)); self.imu.calibrate()
        self.wire = Wire()
        self.motor = MotorControl(self.wire, clock=self.clock, mode='pwm')
        self.follower = TrackImuFollower(self.motor, self.feed, self.imu,
            {'turns': list(turns), 'final_sharp_right': sharp}, clock=self.clock, threaded=False)
        self.addCleanup(self.motor.close); self.addCleanup(self.follower.close)
        self.owner = self.follower.start()
        self.seq = 0
        # Two frames establish tracking; the next fresh center anchors a later bend.
        self.step(); self.step(); self.step()

    def step(self, bits=CENTER, heading=0, *, dt=.03, fresh=True):
        self.clock.now += dt
        if fresh:
            self.feed.publish(reversed(bits))
        self.imu.accept((0,0,heading))
        self.seq += 1
        self.follower.heartbeat(self.owner, self.seq)
        return self.follower.tick()

    def sweep(self, side, motion_scale=1):
        wide,sign = (LEFT_WIDE,1) if side=='left' else (RIGHT_WIDE,-1)
        for angle in (0, 2, 8, 18, 34, 50, 62, 71, 78):
            state=self.step(wide,sign*angle*motion_scale,dt=.1)
            self.assertEqual(state['turn_index'],0)
            self.assertEqual(state['phase'],'follow')
        return sign*86*motion_scale

    def settle(self, heading):
        states=[self.step(CENTER,heading,dt=.05) for _ in range(9)]
        return states

    def test_right_and_left_contact_turn_once_with_no_added_pivot(self):
        for side in ('left','right'):
            with self.subTest(side=side):
                self.make((side,side,'left'))
                heading=self.sweep(side)
                states=self.settle(heading)
                self.assertEqual(states[-1]['turn_index'],1)
                complete=[x for x in states if x['reason']=='contact_turn_completed']
                self.assertEqual(len(complete),1)
                self.assertEqual(complete[0]['phase'],'follow')
                self.assertEqual((complete[0]['left'],complete[0]['right']),(650,650))
                self.assertEqual(self.motor.snapshot()['outputs'],[650]*4)
                self.assertEqual(self.settle(heading)[-1]['turn_index'],1)

    def test_small_ordinary_correction_does_not_count(self):
        self.make()
        self.assertEqual(self.settle(self.sweep('right',.33))[-1]['turn_index'],0)

    def test_large_yaw_without_commanded_correction_does_not_count(self):
        self.make()
        for heading in (0,-10,-30,-50,-70,-90):
            self.assertEqual(self.step(CENTER,heading)['turn_index'],0)
        self.assertEqual(self.settle(-90)[-1]['turn_index'],0)

    def test_cache_and_short_center_flicker_cannot_complete_a_turn(self):
        self.make()
        heading=self.sweep('right')
        self.step(CENTER,heading)
        for _ in range(6):
            state=self.step(CENTER,heading,dt=.044,fresh=False)
            self.assertEqual(state['turn_index'],0)
        self.assertEqual(self.step(RIGHT_WIDE,heading)['turn_index'],0)
        states=self.settle(heading)
        self.assertTrue(all(x['turn_index']==0 for x in states[:4]))
        self.assertEqual(states[-1]['turn_index'],1)

    def test_restart_discards_unconfirmed_contact_turn(self):
        self.make()
        heading=self.sweep('right')
        self.step(CENTER,heading)
        self.follower.stop(); self.owner=self.follower.start(); self.seq=0
        self.assertEqual(self.settle(heading)[-1]['turn_index'],0)
        self.assertEqual(self.motor.snapshot()['outputs'],[650]*4)

    def test_opposite_evidence_then_full_black_cannot_force_prescribed_right(self):
        self.make()
        for _ in range(6): self.step(LEFT_WIDE, heading=4)
        self.step(FULL,heading=4)
        for expected in (1,2):
            self.assertEqual(self.step(WHITE,heading=4)['white_samples'],expected)
        state=self.step(WHITE,heading=4)
        self.assertEqual(state['reason'],'turn_direction_conflict')
        self.assertEqual(state['turn_index'],0)
        self.assertFalse(state['running'])
        self.assertEqual(self.motor.snapshot()['outputs'],[0]*4)
        self.assertNotIn(b'$pwm:650,650,-650,-650#',self.wire.packets)

    def test_full_black_without_contradiction_still_allows_three_white(self):
        self.make()
        self.step(FULL)
        for _ in range(3): state=self.step(WHITE)
        self.assertEqual(state['phase'],'turn')
        self.assertEqual(state['reason'],'route_turn_right')

    def test_final_sharp_bend_keeps_existing_special_policy(self):
        self.make(('right',),sharp=True)
        self.assertEqual(self.settle(self.sweep('right'))[-1]['turn_index'],0)
        self.assertEqual(self.follower.sharp_minimum_reacquire_angle,120.)
