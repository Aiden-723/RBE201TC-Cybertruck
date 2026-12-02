import json
from pathlib import Path
import threading
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from basic_line_follower import CENTER, WHITE
from imu_heading import ImuHeading
from motor_control import MotorControl
from route_progress import LAYOUT_ID, RouteProgress
from server import create_server
from test_autonomous_motor_bridge import Wire
from test_marker_capture import TestSensors

PROJECT = Path(__file__).resolve().parents[2]
LAYOUT = PROJECT / 'frontend' / 'route-layout.json'
CONFIG = json.loads((PROJECT / 'deploy' / 'imu_route.json').read_text())
BLACK = (0, 0, 0, 0)


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.now = 20.
        self.pos = RouteProgress.load(LAYOUT, CONFIG['turns'], final_sharp_right=True, clock=lambda: self.now)
        self.assertIsNotNone(self.pos)
        self.assertEqual(self.pos.observe({'event': 'start_armed'}), ())

    def push(self, *, dt=.023, index=0, phase='follow', bits=CENTER, left=650, right=650):
        self.now += dt
        self.entry = {'event': 'sample', 'turn_index': index, 'phase': phase, 'values': bits,
                      'monotonic': self.now, 'sample_monotonic': self.now - .01, 'left': left, 'right': right}
        return self.pos.observe(self.entry)

    def end(self, reason='operator_stop'):
        return self.pos.observe({'event': 'stop', 'monotonic': self.now, 'reason': reason})

    def test_complete_34_points_in_fixed_order_with_no_black_frames(self):
        events = []
        for i in range(16):
            if i:
                self.assertEqual(self.push(index=i-1, phase='turn', bits=WHITE), ())
                self.assertEqual(self.push(index=i-1, phase='align'), ())
            events += self.push(index=i)
            start = self.now
            planned = [1,5] if i == 0 else [4,8,12,16] if i % 2 == 0 or i == 15 else []
            for second in planned:
                self.assertEqual(self.push(dt=start+second-.02-self.now,index=i,bits=(1,0,1,1)), ())
                new = self.push(dt=.020001,index=i,bits=(1,0,1,1))
                self.assertEqual([(e['turn_index'],e['offset_s']) for e in new], [(i,second)])
                self.assertAlmostEqual(new[0]['scheduled_monotonic'], start+second)
                events += new
            self.assertEqual(self.push(dt=start+20-self.now,index=i), ())
        final = self.end('route_complete')
        self.assertEqual(final[0]['missed_station_ids'], [])
        self.assertEqual([e['station_id'] for e in events[1:]], [f'S{i:02}' for i in range(1,35)])
        self.assertEqual([e['kind'] for e in events].count('start'), 1)
        self.assertTrue(all(e['run_key']==final[0]['run_key'] for e in events))
        self.assertIsNone(self.pos.snapshot('automatic')['last_marker'])
        self.assertEqual(self.pos.snapshot('manual')['run_key'], final[0]['run_key'])
        self.assertEqual(self.end(), ())

    def test_start_clock_requires_first_applied_forward_and_not_black_count(self):
        self.assertEqual(self.push(left=0,right=0), ())
        self.assertEqual(self.push(dt=8,left=-650,right=650), ())
        self.assertEqual(self.pos.snapshot('automatic')['state'], 'waiting')
        self.assertEqual(self.push()[0]['kind'], 'start')
        for _ in range(5): self.assertEqual(self.push(bits=BLACK), ())
        self.assertEqual(self.push(dt=.885,bits=(0,1,1,1))[0]['station_id'], 'S01')
        self.assertEqual(self.pos.observe(self.entry), ())
        self.now += .51
        self.assertEqual(self.pos.snapshot('automatic')['state'], 'stale')
        self.assertIsNone(self.pos.snapshot('automatic')['last_marker'])

    def test_early_turn_stop_and_late_sensor_do_not_backfill_or_shift_ids(self):
        self.push()
        self.assertEqual(self.push(dt=2), ())  # S01 missed its timing window.
        next_ = self.push(dt=3)[0]
        self.assertEqual(next_['station_id'], 'S02')
        self.assertEqual(self.pos.snapshot('automatic')['last_marker']['sequence_in_leg'], 2)
        self.push(phase='turn')
        self.assertEqual(self.pos.snapshot('automatic')['mismatched_legs'], [0])
        self.assertEqual(self.push(dt=20,index=1), ())  # Connector does not sample.
        self.push(index=2)
        self.assertEqual(self.push(dt=4,index=2,bits=WHITE,left=0,right=0), ())
        self.assertEqual(self.push(dt=.12,index=2,phase='turn'), ())
        self.push(index=3);self.push(index=4)
        self.assertEqual(self.push(dt=4,index=4)[0]['station_id'], 'S07')
        ended = self.end()[0]
        self.assertIn('S01', ended['missed_station_ids']);self.assertIn('S03', ended['missed_station_ids'])
        self.assertNotIn('S07', ended['missed_station_ids'])
        self.assertEqual(self.push(dt=20,index=4), ())
        self.assertEqual(self.pos.snapshot('automatic')['state'], 'stopped')

    def test_missing_or_mismatched_layout_and_run_jumps(self):
        self.assertIsNone(RouteProgress.load(LAYOUT, ['left'], final_sharp_right=True))
        self.assertIsNone(RouteProgress.load(LAYOUT, CONFIG['turns'], final_sharp_right=False))
        self.assertIsNone(RouteProgress.load(LAYOUT.with_suffix('.missing'), CONFIG['turns'], final_sharp_right=True))
        self.assertEqual(self.end(), ())  # no forward -> no run
        self.pos.observe({'event': 'start_armed'});self.push()
        self.assertEqual(self.push(index=3)[0]['reason'], 'observation_failed')
        self.assertEqual(self.pos.snapshot('automatic')['state'], 'unavailable')


class ConsoleTimelineTests(unittest.TestCase):
    def setUp(self):
        self.sensors = TestSensors()
        self.imu = ImuHeading()
        self.motor = MotorControl(Wire(), mode='pwm')
        self.addCleanup(self.motor.close)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.dict('os.environ', {'DEVICE_CONSOLE_TOKEN': 'fixture-only'}):
            self.server = create_server(port=0, sensors=self.sensors, imu=self.imu,
                                        motor=self.motor, route_config=CONFIG, acquisition_dir=folder.name)
        self.assertIsNotNone(self.server.route_progress)
        self.follower = self.server.driving_mode.follower
        self.follower.threaded = False
        self.http = build_opener(ProxyHandler({}))
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.worker.start()
        self.addCleanup(self.shutdown)

    def shutdown(self):
        self.server.shutdown();self.worker.join(2);self.server.server_close()

    def get(self,path='/api/v1/route-progress',*,token=True,host=None,method='GET'):
        headers = {'Authorization':'Bearer fixture-only'} if token else {}
        if host:headers['Host']=host
        address='http://127.0.0.1:'+str(self.server.server_port)
        with self.http.open(Request(address+path,headers=headers,method=method),timeout=2) as r:return json.load(r)

    def start(self):
        self.imu.accept((0,0,0));self.imu.calibrate()
        mode=self.server.driving_mode
        mode.command({'action':'set_mode','mode':'automatic'})
        self.owner=mode.command({'action':'autonomy_start'})['autonomy_session'];self.seq=0
        return mode

    def tick(self,bits=CENTER):
        self.sensors.publish_probe(bits);self.imu.accept((0,0,0));self.seq+=1
        self.follower.heartbeat(self.owner,self.seq)
        return self.follower.tick()

    def test_http_prepares_only_a_matching_room_survey_without_starting_the_motor(self):
        survey = json.loads((PROJECT / 'docs/examples/timed-acquisition/station-calibration-template.json').read_bytes())
        survey.update(group_id='SOFTWARE_FIXTURE', room_id='ROOM_A', calibration_id='TEST_SURVEY',
                      position_tolerance_m=.1, tolerance_basis='SOFTWARE_FIXTURE')
        survey['coordinate_system'].update(origin='O', x_axis='east', y_axis='north')
        for i, point in enumerate(survey['stations']):
            point.update(x_m=i, y_m=0, sensor_height_m=.1, evidence_ref='SOFTWARE_FIXTURE')
        origin = f'http://127.0.0.1:{self.server.server_port}'
        key = self.get('/api/v1/experiments')['data']['experiment_key']
        headers = {'Authorization': 'Bearer fixture-only', 'Origin': origin,
                   'X-Experiment-Key': key, 'Content-Type': 'application/json'}
        def prepare(room):
            payload = {'action':'start_run', 'purpose':'room_moving', 'trigger':'timed', 'room_id':room,
                       'group_id':survey['group_id'], 'calibration_id':survey['calibration_id'], 'calibration':survey}
            req = Request(origin + '/api/v1/experiments', json.dumps(payload).encode(), headers)
            with self.http.open(req, timeout=2) as response:
                return response.status
        with self.assertRaises(HTTPError) as error:
            prepare('ROOM_B')
        with error.exception as response:
            self.assertEqual(response.code, 409)
            self.assertEqual(json.load(response)['error']['code'], 'timed_calibration_identity_mismatch')
        self.assertEqual(self.get('/api/v1/experiments')['data']['runs'], [])
        self.assertEqual(prepare('ROOM_A'), 200)
        for _ in range(100):
            run_id = self.get('/api/v1/experiments')['data']['timed_prepared_run_id']
            if run_id:
                break
            time.sleep(.01)
        self.assertTrue(run_id)
        manifest = self.get('/api/v1/experiments/' + run_id + '/manifest')
        self.assertEqual(manifest['RunID'], run_id)
        self.assertEqual(manifest['metadata']['calibration'], survey)
        self.assertEqual(self.motor.snapshot()['drive_commands_sent'], 0)

    def test_routes_only_authenticated_local_get_and_no_motor_snapshot(self):
        for kwargs,code in (({'token':False},401),({'host':'other.invalid:8765'},403),({'method':'POST'},405)):
            with self.assertRaises(HTTPError) as error:self.get(**kwargs)
            self.assertEqual(error.exception.code,code);error.exception.close()
        with patch.object(self.motor,'snapshot',side_effect=AssertionError('map GET touched motor')):
            state=self.get()['data']
        self.assertEqual(state['state'],'manual');self.assertIsNone(state['timed_measurements'])
        self.assertEqual(self.get('/route-layout.json',token=False)['layout_id'],LAYOUT_ID)
        self.assertEqual(self.motor.snapshot()['drive_commands_sent'],0)

    def test_real_follower_stream_uses_time_and_preserves_original_motor_profile(self):
        mode=self.start()
        self.assertEqual(self.get()['data']['state'],'waiting')
        self.tick();tick=time.monotonic()
        for _ in range(3):self.tick(BLACK)
        self.assertIsNone(self.get()['data']['last_marker'])
        while time.monotonic()-tick<1.75:
            self.tick()
            hit = self.get()['data']['last_marker']
            if hit:
                break
            time.sleep(.04)
        else:
            self.fail('S01 was not triggered by the timed route')
        self.assertEqual(hit['station_id'],'S01')
        self.sensors.publish_dht(23.5)
        end = time.monotonic() + 1.1
        while time.monotonic() < end:
            self.tick()
            recorded = self.get()['data']['timed_measurements']
            if recorded and recorded['successful'] == 1:
                break
            time.sleep(.04)
        else:
            self.fail('Timed measurement did not reach the map')
        self.assertEqual(recorded['points'][0]['temperature_c'],23.5)
        self.assertEqual(recorded['points'][0]['offset_s'],1)
        self.assertEqual(self.motor.snapshot()['outputs'],[650]*4)
        mode.command({'action':'stop'})
        self.assertEqual(self.get()['data']['state'],'stopped')
        self.assertEqual(self.motor.snapshot()['outputs'],[0]*4)
        for _ in range(100):
            run = self.get('/api/v1/experiments/'+recorded['run_id'])['data']['selected_run']
            if run['closed_at']:
                break
            time.sleep(.01)
        else:
            self.fail('Timed log was not closed at stop')
        self.assertEqual(run['events'][0]['StationID'],'S01')
        self.assertEqual(run['events'][0]['X_m'],'')
        csv = self.server.acquisition.export(recorded['run_id'],'csv')[1].decode('utf-8-sig')
        self.assertIn('timed_route/passive_next_result',csv)

    def test_observer_error_does_not_change_motor(self):
        self.start()
        with patch.object(self.server.route_progress,'observe',side_effect=RuntimeError('fixture')):
            self.assertTrue(self.tick()['running'])
        self.assertEqual(self.get()['data']['state'],'unavailable')
        self.assertEqual(self.motor.snapshot()['outputs'],[650]*4)
