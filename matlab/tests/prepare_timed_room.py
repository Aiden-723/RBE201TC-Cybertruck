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
from room_floorplan import template as floorplan_template, validate_floorplan
from timed_station_calibration import load_layout, template


FLOORPLAN_CASES = {'floorplan', 'floorplanPoints', 'floorplanCollinear', 'floorplanOutside', 'floorplanMismatch', 'floorplanPreflight'}
CORNERS = {'S03': (1., 1.), 'S04': (7., 1.), 'S05': (7., 5.), 'S07': (1., 5.)}


def synthetic_capture(root, layout, scenario):
    cal = template(layout)
    cal.update(calibration_id='UNIT_TEST_CAL', group_id='UNIT_TEST_GROUP', room_id='UNIT_TEST_ROOM',
               position_tolerance_m=.1, tolerance_basis='UNIT_TEST synthetic radius')
    cal['coordinate_system'].update(origin='synthetic origin', x_axis='test X', y_axis='test Y')
    stations = {}
    for n, s in enumerate(cal['stations'], 1):
        sid = s['id']
        x, y = float(n), 2.
        if scenario in FLOORPLAN_CASES:
            x, y = CORNERS.get(sid, (.5 + (n % 12)*.5, .25 + (n//12)*.25))
            if sid == 'S05':
                y = 4.95  # Observed y=5, so the planned point would give a different area.
            if scenario == 'floorplanCollinear' and sid == 'S06':
                x, y = 2., 1.
            if scenario == 'floorplanOutside' and sid == 'S03':
                x = 0.
        s.update(x_m=x, y_m=y, sensor_height_m=.15, evidence_ref=f'UNIT_TEST survey {sid}')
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
            t, rh = 20 + n, 40 + n
            if scenario in FLOORPLAN_CASES:
                x, y = CORNERS.get(sid, (s['x_m'], s['y_m']))
                t, rh = 20 + .5*x + .25*y, 40 + x + 2*y
            log.finish(event, 'success', explanation='UNIT_TEST synthetic publication',
                       value={'temperature_c': t, 'humidity_pct': rh},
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


def write_floorplan(root, layout, cal, plan, scenario):
    survey = floorplan_template(cal, layout)
    survey.update(floorplan_id='UNIT_TEST_ONLY_NOT_FIELD_DATA', input_unit='cm',
                  survey_ref='UNIT_TEST geometry', reference_tolerance_m=.01, tolerance_basis='UNIT_TEST only',
                  wall_boundary=[[-100,-100],[900,-100],[900,700],[-100,700]],
                  reachable_boundary=[[0,0],[800,0],[800,600],[500,600],[500,300],[300,300],[300,600],[0,600]],
                  reference_points=[{'station_id': sid, 'xy': [plan[sid]['x_m']*100,plan[sid]['y_m']*100],
                                     'evidence_ref': 'UNIT_TEST anchor'} for sid in ('S03','S04','S07')])
    if scenario not in ('floorplanPoints', 'floorplanCollinear'):
        survey['surveyed_route'] = {'evidence_ref': 'UNIT_TEST route',
                                    'vertices': [[100,500],[100,100],[700,100],[700,500]]}
    if scenario == 'floorplanMismatch':
        survey['calibration_sha256'] = '0'*64
    elif scenario == 'floorplanPreflight':
        survey = validate_floorplan(survey, cal, layout)
    (root / 'room survey & test.json').write_text(json.dumps(survey, indent=2, allow_nan=False), encoding='utf-8')


def prepare(root, scenario):
    if root == ROOT or ROOT in root.parents:
        raise ValueError('Use a fresh temporary directory outside the checkout')
    root.mkdir()  # Refuse to reuse a run or edit existing evidence.
    layout = load_layout()
    csv = copy_repo_capture(root) if scenario == 'repoReplay' else synthetic_capture(root, layout, scenario)
    run = load_run(csv, layout)
    sheet = worksheet(run)
    sheet.update(clock_alignment_ref='UNIT_TEST synthetic clock', max_frame_offset_s=.02)
    for obs in sheet['observations']:
        sid = obs['station_id']
        row = run[3][sid]
        dx = {'S05': .3, 'S07': -.1}.get(sid, .03)
        dy = 0 if sid == 'S07' else -.04
        missing_ref = sid == 'S04'
        frame_late = sid == 'S06'
        if scenario in FLOORPLAN_CASES:
            dx, dy = (-.05 if scenario == 'floorplanOutside' and sid == 'S03' else 0.), .05 if sid == 'S05' else 0.
            missing_ref = scenario in ('floorplanPoints','floorplanCollinear') and sid in ('S05','S07')
            frame_late = frame_late and scenario != 'floorplanCollinear'
        frame = datetime.fromisoformat(obs['sampled_at']) + timedelta(milliseconds=50 if frame_late else 10)
        obs.update(observed_x_m=float(row['X_m']) + dx, observed_y_m=float(row['Y_m']) + dy,
                   frame_at=frame.isoformat(), evidence_ref='' if missing_ref else f'UNIT_TEST frame {sid}')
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
    elif scenario in FLOORPLAN_CASES:
        write_floorplan(root, layout, run[1], run[2], scenario)
    elif scenario not in ('mixed', 'repoReplay'):
        raise ValueError(f'Unknown test case: {scenario}')
    csv.with_name('position-review.json').write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf-8')


if __name__ == '__main__':
    prepare(Path(sys.argv[1]).resolve(), sys.argv[2])
