"""Build disposable inputs for TestTimedRoom. All observations here are invented."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'tools'), str(ROOT / 'backend')]
from experiment_log import RunLog, Station
from review_timed_positions import load_run, review, worksheet
from timed_station_calibration import load_layout, template


def synthetic_capture(root, layout):
    cal = template(layout)
    cal.update(calibration_id='UNIT_TEST_CAL', group_id='UNIT_TEST_GROUP', room_id='UNIT_TEST_ROOM',
               position_tolerance_m=.1, tolerance_basis='UNIT_TEST synthetic radius')
    cal['coordinate_system'].update(origin='synthetic origin', x_axis='test X', y_axis='test Y')
    stations = {}
    for n, s in enumerate(cal['stations'], 1):
        sid = s['id']
        s.update(x_m=float(n), y_m=2., sensor_height_m=.15, evidence_ref=f'UNIT_TEST survey {sid}')
        stations[sid] = Station(sid, s['x_m'], s['y_m'], s['sensor_height_m'], s['evidence_ref'])

    start = now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    log = RunLog(root, run_id='UNIT_TEST_RUN', group_id=cal['group_id'], room_id=cal['room_id'],
                 purpose='room_moving', association_mode='automatic_timed', motion_policy='timed_route',
                 transport='in_process_snapshot', now=lambda: now,
                 metadata={'calibration': cal, 'notes': 'UNIT_TEST synthetic only',
                           'stations': [vars(s) for s in stations.values()]})
    points = []
    # Omit S01; S02 times out. Later rows must still match by station ID.
    for n in range(2, 8):
        s = cal['stations'][n - 1]
        sid, turn, offset = s['id'], s['expected_turn_index'], s['scheduled_offset_s']
        trigger = now = start + timedelta(seconds=5 + 15 * turn + offset)
        event = log.begin(stations[sid], triggered_at=trigger, turn_index=turn, offset_s=offset)
        if n == 2:
            now += timedelta(seconds=3)
            log.finish(event, 'timeout', explanation='UNIT_TEST no publication')
        else:
            sampled = trigger + timedelta(microseconds=260128)
            now = trigger + timedelta(milliseconds=270)
            log.finish(event, 'success', explanation='UNIT_TEST synthetic publication',
                       value={'temperature_c': 20 + n, 'humidity_pct': 40 + n},
                       source={'sampled_at': sampled.isoformat(), 'successes': 100 + n, 'failures': 0,
                               'monotonic': 1000 + (sampled - start).total_seconds()})
        r = log.records[event]
        points.append(dict(station_id=sid, status=r['Status'], turn_index=turn, offset_s=offset,
                           triggered_at=r['Trigger time'], sampled_at=r['Sampled_at'] or None,
                           temperature_c=r['Temperature_°C'] or None, humidity_pct=r['Humidity_%RH'] or None))
    missing = [sid for sid in stations if sid not in {p['station_id'] for p in points}]
    log.manifest['timed_capture'] = dict(station_ids=list(stations), expected=len(stations),
                                         recorded=len(points), successful=len(points)-1, points=points,
                                         missed_station_ids=missing, scheduler_missed_station_ids=missing,
                                         sample_timeout_s=3, station_count_matched=False,
                                         run_key='UNIT_TEST_ROUTE', stop_reason='operator_stop')
    log.close()
    return log.path


def copy_repo_capture(root):
    # Never relabel the checked-in replay or write a position report beside it.
    examples = ROOT / 'docs/examples/timed-acquisition'
    entry = json.loads((examples / 'replay-report.json').read_bytes())['interrupted']
    shutil.copy2(examples / entry['manifest'], root)
    return Path(shutil.copy2(examples / entry['csv'], root))


def prepare(root, scenario):
    if root == ROOT or ROOT in root.parents:
        raise ValueError('Use a fresh temporary directory outside the checkout')
    root.mkdir()  # Refuse to reuse a run or edit existing evidence.
    layout = load_layout()
    csv = copy_repo_capture(root) if scenario == 'repoReplay' else synthetic_capture(root, layout)
    run = load_run(csv, layout)
    sheet = worksheet(run)
    sheet.update(clock_alignment_ref='UNIT_TEST synthetic clock', max_frame_offset_s=.02)
    for obs in sheet['observations']:
        sid = obs['station_id']
        dx = {'S05': .3, 'S07': -.1}.get(sid, .03)
        dy = 0 if sid == 'S07' else -.04
        frame = datetime.fromisoformat(obs['sampled_at']) + timedelta(milliseconds=50 if sid == 'S06' else 10)
        row = run[3][sid]
        obs.update(observed_x_m=float(row['X_m']) + dx, observed_y_m=float(row['Y_m']) + dy,
                   frame_at=frame.isoformat(), evidence_ref='' if sid == 'S04' else f'UNIT_TEST frame {sid}')
    report = review(run, sheet)  # Actual #3 producer, not a hand-built lookalike report.

    # Change one input *after* review. In particular, changing just the label
    # and recomputing the counts must not promote an out-of-tolerance station.
    if scenario == 'rawBytes':
        csv.write_bytes(csv.read_bytes().replace(b'\r\n', b'\n'))  # Same fields and values.
    elif scenario == 'manifestBytes':
        with csv.with_name('run_manifest.json').open('ab') as f:
            f.write(b'\n')  # Same JSON document, different bytes.
    elif scenario == 'otherCalibration':
        report['run']['calibration_id'] = 'UNIT_TEST_OTHER_CAL'
    elif scenario == 'falseStatus':
        next(p for p in report['points'] if p['station_id'] == 'S05')['position_status'] = 'within_tolerance'
        report['counts'] = dict(Counter(p['position_status'] for p in report['points']))
    elif scenario == 'wrongError':
        next(p for p in report['points'] if p['station_id'] == 'S03')['error_m'] = .04
    elif scenario == 'missingReview':
        return
    elif scenario not in ('mixed', 'repoReplay'):
        raise ValueError(f'Unknown test case: {scenario}')
    csv.with_name('position-review.json').write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf-8')


if __name__ == '__main__':
    prepare(Path(sys.argv[1]).resolve(), sys.argv[2])
