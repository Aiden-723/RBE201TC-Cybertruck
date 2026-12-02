"""Replay the checked-in route without a robot and verify the exported runs."""

import argparse
from collections import Counter
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from acquisition import AcquisitionManager
from experiment_log import Station
from route_progress import RouteProgress
from timed_acquisition import TimedAcquisition

LAYOUT_PATH = ROOT / 'frontend' / 'route-layout.json'
ROUTE_PATH = ROOT / 'deploy' / 'imu_route.json'
FIXTURE = 'SOFTWARE_FIXTURE'
PLAN = tuple(f'S{i:02}' for i in range(1, 35))
ORIGIN = datetime(2026, 12, 2, tzinfo=timezone.utc)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class FixtureClock:
    def __init__(self):
        self.seconds = 0.0

    def monotonic(self):
        return self.seconds

    def now(self):
        return ORIGIN + timedelta(seconds=self.seconds)

    def advance(self, seconds):
        require(seconds >= self.seconds, 'The replay clock cannot move backwards')
        self.seconds = seconds


def fixture_stations(layout):
    """Scale schematic points for map testing. These coordinates are synthetic."""
    points = layout['stations']
    min_x = min(point['trace_x'] for point in points)
    max_y = max(point['trace_y'] for point in points)
    return {point['id']: Station(point['id'], (point['trace_x'] - min_x) / 100,
                                (max_y - point['trace_y']) / 100, .1, FIXTURE)
            for point in points}


def no_fetch(*_):
    raise RuntimeError('This replay must not access HTTP or hardware')


class Replay:
    def __init__(self, root, layout):
        self.clock = FixtureClock()
        config = json.loads(ROUTE_PATH.read_text(encoding='utf-8'))
        self.route = RouteProgress.load(LAYOUT_PATH, config['turns'],
                                        final_sharp_right=config['final_sharp_right'],
                                        clock=self.clock.monotonic, now=self.clock.now)
        require(self.route is not None, 'The repository layout and turn config disagree')
        self.stations = fixture_stations(layout)
        self.source = {'status': 'starting'}
        self.publications = 0
        self.run_key = None
        self.capture = TimedAcquisition(root, self.route.station_ids, lambda: self.source,
                                        lambda _log: None, now=self.clock.now,
                                        clock=self.clock.monotonic)

    def wait_for(self, predicate, description):
        deadline = time.monotonic() + 10
        while not predicate():
            error = self.capture.snapshot()['timed_error']
            require(not error, f'Timed recorder failed: {error}')
            require(time.monotonic() < deadline, f'Timed recorder did not {description}')
            time.sleep(.005)

    def start(self):
        self.capture.prepare({'purpose': 'room_moving', 'stations': self.stations,
                              'notes': 'SOFTWARE_FIXTURE; schematic coordinates and simulated DHT',
                              'group_id': FIXTURE + '_GROUP', 'room_id': FIXTURE + '_ROOM'})
        self.wait_for(lambda: self.capture.snapshot()['timed_prepared_run_id'], 'prepare the run')
        self.route.observe({'event': 'start_armed'})

    def tick(self, leg, at, *, phase='follow', values=(1, 0, 0, 1), duplicate=False):
        self.clock.advance(at)
        frame = {'event': 'sample', 'turn_index': leg, 'phase': phase, 'values': values,
                 'left': 650, 'right': 650, 'monotonic': at, 'sample_monotonic': at - .01}
        events = self.route.observe(frame)
        if duplicate:
            require(not self.route.observe(frame), 'A duplicate route frame emitted another event')
        points = []
        for event in events:
            self.capture.observe(event)
            if event['kind'] == 'start':
                self.run_key = event['run_key']
                self.wait_for(lambda: self.capture.measurements(self.run_key), 'start the run')
            elif event['kind'] == 'point':
                sid = event['station_id']
                points.append(sid)
                self.wait_for(lambda: self.point_status(sid) == 'pending', f'persist pending {sid}')
                if duplicate:
                    self.capture.observe(event)
        return points

    def point_status(self, station_id):
        report = self.capture.measurements(self.run_key) or {}
        return next((point['status'] for point in report.get('points', ())
                     if point['station_id'] == station_id), None)

    def publish(self, station_id):
        self.clock.advance(self.clock.seconds + .25)
        self.publications += 1
        self.source = {'status': 'live', 'monotonic': self.clock.seconds,
                       'sampled_at': self.clock.now().isoformat(), 'successes': self.publications,
                       'failures': 0, 'value': {'temperature_c': 23, 'humidity_pct': 51}}
        self.wait_for(lambda: self.point_status(station_id) == 'success', f'record {station_id}')

    def stop(self, reason):
        events = self.route.observe({'event': 'stop', 'monotonic': self.clock.seconds, 'reason': reason})
        require(len(events) == 1 and events[0]['kind'] == 'end', 'Route did not emit its stop')
        self.capture.observe(events[0])
        self.wait_for(lambda: not self.capture.snapshot()['timed_running'], 'seal the run')
        return self.capture.measurements(self.run_key)['run_id']


def replay_normal(replay):
    for index, leg in enumerate(replay.route.schedule):
        if index:
            require(not replay.tick(index - 1, replay.clock.seconds + .1, phase='turn'),
                    'The turn emitted a scheduled point')
        start = replay.clock.seconds + .1
        require(not replay.tick(index, start), 'Entry emitted a scheduled point')
        for station_id, offset in leg:
            require(replay.tick(index, start + offset + .01) == [station_id],
                    f'The scheduler emitted an unexpected event at {station_id}')
            replay.publish(station_id)
    return replay.stop('route_complete')


def replay_interrupted(replay):
    replay.tick(0, 1.)
    require(not replay.tick(0, 2.01, values=(1, 1, 1, 1)), 'No-line frame captured S01')
    require(not replay.tick(0, 2.8), 'Late frame backfilled S01')
    require(replay.tick(0, 6.01) == ['S02'], 'Missed S01 shifted S02')
    replay.clock.advance(9.1)
    replay.wait_for(lambda: replay.point_status('S02') == 'timeout', 'time out S02')
    replay.tick(0, 9.2, phase='turn')
    replay.tick(1, 9.3)
    replay.tick(1, 9.4, phase='turn')
    replay.tick(2, 9.5)
    require(replay.tick(2, 13.51, duplicate=True) == ['S03'], 'Repeated frame shifted S03')
    replay.publish('S03')
    replay.tick(2, 14., phase='turn')
    replay.tick(3, 14.1)
    replay.tick(3, 14.2, phase='turn')
    replay.tick(4, 14.3)
    require(replay.tick(4, 18.31) == ['S07'], 'Early turn shifted the next long segment')
    replay.publish('S07')
    require(replay.tick(4, 22.31) == ['S08'], 'S08 was not pending at the stop')
    return replay.stop('operator_stop')


def replay_shutdown(replay):
    replay.tick(0, 1.)
    require(replay.tick(0, 2.01) == ['S01'], 'S01 was not pending at shutdown')
    # No route end event: generate() calls TimedAcquisition.close() with S01 still pending.
    return replay.capture.measurements(replay.run_key)['run_id']


SCENARIOS = {
    'normal': (replay_normal, 'route_complete', dict.fromkeys(PLAN, 'success')),
    'interrupted': (replay_interrupted, 'operator_stop',
                    {'S02': 'timeout', 'S03': 'success', 'S07': 'success', 'S08': 'cancelled'}),
    'shutdown': (replay_shutdown, 'operator_closed', {'S01': 'cancelled'}),
}


def instant(text):
    value = datetime.fromisoformat(text)
    require(value.utcoffset() is not None, 'Fixture timestamp missing timezone')
    return value


def verify_points(rows, points, expected, layout):
    require(len(rows) == len(points) == len(expected), 'Incorrect number of CSV or manifest points')
    stations = {s['id']: s for s in layout['stations']}
    last_mono, last_sample, publications = -1., ORIGIN, 0
    for index, ((sid, status), row, point) in enumerate(zip(expected.items(), rows, points), 1):
        require((row['Detection point'], row['StationID'], row['Status']) == (str(index), sid, status),
                f'{sid}: incorrect CSV point number, station or status')
        leg, offset = stations[sid]['expected_turn_index'], stations[sid]['scheduled_offset_s']
        motion = row['Motion_evidence'].split('; ')
        require(f'turn_index={leg}' in motion and f'offset_s={offset}' in motion,
                f'{sid}: CSV timing differs from layout')
        triggered, result = instant(row['Trigger time']), instant(row['Result time'])
        require(triggered <= result, f'{sid}: result precedes trigger')
        temperature = humidity = None
        if status == 'success':
            temperature, humidity = float(row['Temperature_°C']), float(row['Humidity_%RH'])
            require((temperature, humidity) == (23, 51), f'{sid}: incorrect fixture reading')
            sampled, mono = instant(row['Sampled_at']), float(row['Sampler_monotonic'])
            publications += 1
            # The synthetic wall and monotonic clocks have a common origin. Check both
            # representations and the publication counter, not just the repeated values.
            require(max(triggered, last_sample) < sampled <= min(result, triggered + timedelta(seconds=3)) and
                    (triggered - ORIGIN).total_seconds() < mono and last_mono < mono and
                    math.isclose(mono, (sampled - ORIGIN).total_seconds(), abs_tol=1e-6, rel_tol=0) and
                    (row['Sampler_successes'], row['Sampler_failures']) == (str(publications), '0'),
                    f'{sid}: stale, reused or inconsistent fixture publication')
            last_mono, last_sample = mono, sampled
        else:
            require(all(row[key] == '' for key in ('Temperature_°C', 'Humidity_%RH', 'Sampled_at',
                        'Sampler_monotonic', 'Sampler_successes', 'Sampler_failures')) and row['Explanation'].strip(),
                    f'{sid}: timeout/cancellation contains a reading or source, or lacks an explanation')
        shared = {'station_id': sid, 'status': status, 'temperature_c': temperature,
                  'humidity_pct': humidity, 'triggered_at': row['Trigger time'],
                  'sampled_at': row['Sampled_at'] or None, 'turn_index': leg, 'offset_s': offset}
        require(all(point[key] == value for key, value in shared.items()),
                f'{sid}: manifest point differs from CSV or schedule')


def verify_export(output, scenario, run_id, layout):
    _, stop_reason, expected = SCENARIOS[scenario]
    root = output / scenario
    run_dir = root / 'room_moving' / run_id
    csv_path = run_dir / f'temperature_points_{run_id}.csv'
    manifest_path = run_dir / 'run_manifest.json'
    csv_raw = csv_path.read_bytes()
    manifest_raw = manifest_path.read_bytes()
    manifest = json.loads(manifest_raw)
    rows = list(csv.DictReader(io.StringIO(csv_raw.decode('utf-8-sig'))))
    digest = hashlib.sha256(csv_raw).hexdigest()
    require(manifest['raw_csv_sha256'] == digest, 'CSV hash differs from sealed manifest')
    timing = manifest['timed_capture']
    omissions = [station_id for station_id in PLAN if station_id not in expected]
    counts = dict(Counter(expected.values()))
    require(manifest['RunID'] == run_id and manifest['closed_at'], 'Run ID or seal missing')
    require(manifest['association_mode'] == 'automatic_timed', 'Unexpected acquisition mode')
    require(all(row['RunID'] == run_id for row in rows), 'CSV contains a different RunID')
    verify_points(rows, timing['points'], expected, layout)
    require(manifest['row_count'] == len(rows) and manifest['status_counts'] == counts and
            timing['station_ids'] == list(PLAN) and timing['expected'] == len(PLAN) and
            timing['recorded'] == len(rows) and timing['stop_reason'] == stop_reason and
            timing['successful'] == counts.get('success', 0) and timing['sample_timeout_s'] == 3 and
            timing['station_count_matched'] is (not omissions) and timing['missed_station_ids'] == omissions and
            timing['scheduler_missed_station_ids'] == ([] if scenario == 'shutdown' else omissions),
            'Timed manifest does not match the run')

    history = AcquisitionManager(root, no_fetch)
    try:
        require(history.export(run_id, 'csv')[1] == csv_raw and
                history.export(run_id, 'manifest')[1] == manifest_raw,
                'A fresh acquisition manager did not reopen the same sealed bytes')
    finally:
        history.close()
    return {'layout_id': layout['layout_id'], 'run_id': run_id,
            'csv': csv_path.relative_to(output).as_posix(), 'manifest': manifest_path.relative_to(output).as_posix(),
            'sha256': digest, 'recorded': len(rows), 'successful': timing['successful'], 'missed_station_ids': omissions}


def generate(output):
    layout = json.loads(LAYOUT_PATH.read_text(encoding='utf-8'))
    output.mkdir(parents=True, exist_ok=False)
    result = {'evidence_class': FIXTURE}
    for name, (run, _, _) in SCENARIOS.items():
        replay = Replay(output / name, layout)
        try:
            replay.start()
            run_id = run(replay)
        finally:
            replay.capture.close()
        result[name] = verify_export(output, name, run_id, layout)
    (output / 'replay-report.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New output folder for software fixtures')
    args = parser.parse_args()
    try:
        result = generate(args.output.resolve())
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, csv.Error) as exc:
        parser.exit(1, f'Replay failed: {exc}\n')
    for name in SCENARIOS:
        run = result[name]
        print(f"{name}: {run['recorded']} recorded, {run['successful']} successful, "
              f"{len(run['missed_station_ids'])} missed; CSV and manifest verified")
    print(args.output.resolve() / 'replay-report.json')


if __name__ == '__main__':
    main()
