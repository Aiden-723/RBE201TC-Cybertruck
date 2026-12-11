"""Three-bend trial through the real local HTTP flow, fake GPIO/IMU/UART only."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

from basic_line_follower import CENTER, WHITE
from imu_heading import ImuHeading
from motor_control import MotorControl
from server import create_server
from test_autonomous_motor_bridge import Wire
from test_basic_line_follower import Clock, Feed

PROJECT = Path(__file__).resolve().parents[2]
ROUTE = json.loads((PROJECT / 'deploy/imu_route.json').read_text())
TEST = {'action': 'autonomy_final_sharp_test'}


class Sensors:
    directory = 'fixture-only'

    def __init__(self, feed):
        self.feed, self.dht_reads = feed, 0

    def one(self, name):
        if name == 'line_sensors':
            return self.feed()
        self.dht_reads += 1
        raise AssertionError('a final-bend trial must not read DHT')


class FinalSharpTrialTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.feed = Feed(self.clock)
        self.sensors = Sensors(self.feed)
        self.imu = ImuHeading(clock=self.clock)
        self.imu.accept((0, 0, -100))
        self.imu.calibrate()
        self.wire = Wire()
        self.motor = MotorControl(self.wire, clock=self.clock, mode='pwm')
        self.addCleanup(self.motor.close)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name)
        with patch.dict('os.environ', {'DEVICE_CONSOLE_TOKEN': 'fixture-only'}):
            self.server = create_server(port=0, sensors=self.sensors, motor=self.motor, imu=self.imu,
                                        route_config=ROUTE, trial_dir=path/'trials', acquisition_dir=path/'experiments')
        self.follower = self.server.driving_mode.follower
        self.follower.clock, self.follower.threaded = self.clock, False
        self.server.route_progress.clock = self.clock
        self.addCleanup(self.server.acquisition.close)
        self.addCleanup(self.server.trials.close)
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.worker.start()
        self.addCleanup(self.shutdown)
        self.http = build_opener(ProxyHandler({}))
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.key = self.request()['control_key']

    def shutdown(self):
        self.server.shutdown()
        self.worker.join(2)
        self.server.server_close()

    def request(self, data=None, *, path='control', origin=None):
        headers = {'Authorization': 'Bearer fixture-only'}
        if data is not None:
            headers.update({'Origin': origin or self.base, 'X-Control-Key': self.key,
                            'Content-Type': 'application/json'})
        with self.http.open(Request(self.base+'/api/v1/'+path,
                                    data=None if data is None else json.dumps(data).encode(), headers=headers), timeout=3) as r:
            return json.load(r)['data']

    def refused(self, command, status, reason, **kw):
        with self.assertRaises(HTTPError) as error:
            self.request(command, **kw)
        with error.exception as response:
            self.assertEqual(response.code, status)
            self.assertEqual(json.load(response)['error']['code'], reason)

    def select_auto(self):
        self.request({'action': 'set_mode', 'mode': 'automatic'})

    def start(self):
        self.select_auto()
        state = self.request(TEST)
        self.owner = state['autonomy_session']
        self.seq = 0
        self.assertEqual(state['autonomy']['turn_index'], 12)
        self.assertTrue(state['autonomy']['final_sharp_test'])
        self.assertEqual(state['outputs'], [0]*4)
        return state

    def tick(self, bits=CENTER, right_angle=0, *, publish=True, dt=.03):
        self.clock.now += dt
        if publish:
            self.feed.publish(reversed(bits))
        self.imu.accept((0, 0, (-100-right_angle+180) % 360 - 180))
        self.seq += 1
        self.server.driving_mode.command({'action': 'autonomy_heartbeat', 'autonomy_session': self.owner,
                                          'seq': self.seq, 'speed': 650})
        return self.follower.tick()

    def motor_outputs(self):
        return self.motor.snapshot()['outputs']

    def test_trial_runs_from_turn_thirteen_and_stops_at_tape_end(self):
        self.start()
        self.assertFalse(self.follower.tick()['heartbeat_received'])
        self.assertEqual(self.motor_outputs(), [0]*4)
        state = self.tick()
        self.assertEqual(state['reason'], 'final_sharp_test_confirming_start')
        self.assertEqual(self.motor_outputs(), [0]*4)
        self.tick(publish=False)
        self.assertEqual(self.motor_outputs(), [0]*4)
        self.tick()
        self.assertEqual(self.motor_outputs(), [650]*4)
        for _ in range(70):  # Long enough to cross the normal S23–S26 timetable.
            self.tick(dt=.24)
        progress = self.request(path='route-progress')
        self.assertEqual((progress['state'], progress['turn_index'], progress['sampling_method']),
                         ('following', 12, 'diagnostic_only'))
        self.assertIsNone(progress['run_key'])
        angle = 0
        for index in (12, 13):
            for count in (1, 2):
                state = self.tick(WHITE, angle)
                self.assertEqual((state['turn_index'], state['white_samples']), (index, count))
            self.assertEqual(self.tick(WHITE, angle)['reason'], 'route_turn_left')
            self.assertEqual(self.tick((0,1,1,1), angle - 45)['phase'], 'align')
            angle -= 86
            self.tick(CENTER, angle)
            state = self.tick(CENTER, angle)
            self.assertEqual((state['phase'], state['turn_index']), ('follow', index + 1))
            self.assertEqual(self.request(path='route-progress')['turn_index'], index + 1)

        self.assertTrue(self.tick((1,0,0,0), angle)['next_turn_ready'])
        self.tick((1,1,0,0), angle)
        self.assertTrue(self.tick((1,1,1,0), angle)['next_turn_ready'])
        for _ in range(2):
            self.assertEqual(self.tick(WHITE, angle)['reason'], 'white_confirmation')
        self.assertEqual(self.tick(WHITE, angle)['reason'], 'route_turn_right')
        self.assertEqual(self.motor_outputs(), [650,650,-650,-650])
        self.assertEqual(self.request(path='route-progress')['state'], 'turning')
        self.assertEqual(self.tick((1,1,1,0), angle + 119)['phase'], 'turn')
        self.assertEqual(self.tick((1,1,1,0), angle + 120)['phase'], 'align')
        self.assertEqual(self.tick((1,1,1,0), angle + 122)['reason'], 'corner_offset')
        self.assertEqual(self.motor_outputs(), [650]*4)
        self.tick(CENTER, angle + 123)
        state = self.tick(CENTER, angle + 124)
        self.assertEqual((state['phase'], state['turn_index']), ('follow', 15))
        self.assertEqual(self.request(path='route-progress')['turn_index'], 15)
        for _ in range(82):
            self.assertTrue(self.tick(CENTER, angle + 125, dt=.24)['running'])
        for count in (1, 2):
            state = self.tick(WHITE, angle + 125)
            self.assertEqual((state['white_samples'], state['running']), (count, True))
        state = self.tick(WHITE, angle + 125)
        self.assertEqual((state['reason'], state['running']), ('route_complete', False))
        self.assertEqual(self.motor_outputs(), [0]*4)
        self.assertFalse(self.motor.snapshot()['armed'])
        self.assertEqual(self.request(path='route-progress')['state'], 'stopped')
        self.assertEqual(self.sensors.dht_reads, 0)
        self.assertEqual(self.request(path='experiments')['runs'], [])
        self.server.trials.flush()
        journal = self.server.trials.export()['trials'][0]
        cfg = journal['summary']['configuration']
        self.assertEqual((cfg['test_scope'],cfg['start_station_hint'],cfg['start_turn_index']),
                         ('final_sharp_turn','S26',12))
        self.assertEqual(journal['summary']['stop_reason'], 'route_complete')
        self.assertEqual({(e['turn_index'],e['reason']) for e in journal['events'] if e['event']=='decision' and
                          e['reason'].startswith('route_turn_')},
                         {(12, 'route_turn_left'), (13, 'route_turn_left'), (14, 'route_turn_right')})

    def test_requires_mode_and_origin_and_never_allows_arbitrary_turn_or_speed(self):
        self.refused(TEST, 409, 'automatic_mode_required')
        self.select_auto()
        self.refused(TEST, 403, 'control_origin_rejected', origin='http://untrusted.invalid')
        for extra in ({'turn_index':14}, {'speed':800}, {'direction':'left'}):
            self.refused({**TEST, **extra}, 400, 'invalid_body')
        with patch.object(self.server.acquisition,'snapshot',return_value={'active_run_id':'occupied'}):
            self.refused(TEST, 409, 'finish_acquisition_before_test')
        self.assertFalse(self.motor.snapshot()['armed'])
        self.assertEqual(self.motor.snapshot()['drive_commands_sent'], 0)

    def test_do_not_pivot_if_placed_off_center(self):
        self.start()
        state = self.tick((1,1,1,0))
        self.assertFalse(state['running'])
        self.assertEqual(state['reason'], 'final_sharp_test_start_not_centered')
        self.assertEqual(self.motor.snapshot()['drive_commands_sent'], 0)
        self.assertEqual(self.motor_outputs(), [0]*4)

    def test_stop_and_subsequent_full_route_keep_distinct_start_indices(self):
        self.start()
        self.refused(TEST, 409, 'already_in_use')
        self.tick(); self.tick()
        self.request({'action':'stop'})
        self.assertEqual(self.motor_outputs(), [0]*4)
        state = self.request({'action':'autonomy_start','speed':650})['autonomy']
        self.assertFalse(state['final_sharp_test'])
        self.assertEqual(state['turn_index'], 0)
        progress = self.request(path='route-progress')
        self.assertEqual(progress['sampling_method'], 'timed_route')
        self.assertIsNone(progress['turn_index'])
        self.request({'action':'stop'})

    def test_existing_owner_deadline_stops_an_unattended_test(self):
        self.start()
        self.tick(); self.tick()
        self.assertEqual(self.motor_outputs(), [650]*4)
        self.clock.now += self.follower.owner_timeout + .01
        self.imu.accept((0, 0, -100))  # Isolate owner expiration from unrelated IMU staleness.
        state = self.follower.tick()
        self.assertEqual(state['reason'], 'owner_heartbeat_expired')
        self.assertEqual(self.motor_outputs(), [0]*4)
        self.assertFalse(self.motor.snapshot()['armed'])


if __name__=='__main__':
    unittest.main()
