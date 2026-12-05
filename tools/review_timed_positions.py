"""Prepare or evaluate a publication-position worksheet without changing a sealed run."""
import argparse
from collections import Counter
import csv
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))  # Also works with python -I.
from check_data import read_csv
from timed_station_calibration import load_layout, validate
from station_calibration import finite, required_text
from experiment_log import FIELDS, FINAL_STATES


def check(condition, message):
    if not condition:
        raise ValueError(message)


def instant(value):
    check(isinstance(value, str) and value, 'Missing observation or recorder timestamp')
    dt = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
    check(dt.utcoffset() is not None, 'Timestamp must include timezone')
    return dt


def load_run(csv_path, layout):
    manifest_bytes = (csv_path.parent / 'run_manifest.json').read_bytes()
    m = json.loads(manifest_bytes)
    raw, fields, rows = read_csv(csv_path)
    digest = hashlib.sha256(raw).hexdigest()
    check(m['association_mode'] == 'automatic_timed' and m['purpose'] == 'room_moving' and
          m['motion_policy'] == 'timed_route', 'Expected an automatic_timed room export')
    instant(m['closed_at'])
    check(digest == m['raw_csv_sha256'] and len(rows) == m['row_count'] and
          Counter(r['Status'] for r in rows) == m['status_counts'], 'CSV does not match the run seal')
    meta, capture = m['metadata'], m['timed_capture']
    fixture = any('SOFTWARE_FIXTURE' in s for s in (m['GroupID'], m['RoomID'], meta.get('notes', ''))) or any(
        'SOFTWARE_FIXTURE' in r.get('Notes', '') for r in rows)
    stations = layout['stations'] if fixture else validate(meta.get('calibration'), layout)
    cal = None if fixture else meta['calibration']
    if cal:
        check((cal['room_id'], cal['group_id']) == (m['RoomID'], m['GroupID']), 'Calibration identity mismatch')
    ids = [s['id'] for s in stations]
    points = capture['points']
    check(capture['station_ids'] == ids and capture['expected'] == len(ids) and
          capture['successful'] == sum(r['Status'] == 'success' for r in rows) and
          len(rows) == len(points) == capture['recorded'], 'Station plan or point count mismatch')
    check(tuple(fields) == FIELDS, 'Unexpected recorder CSV columns')
    finite(capture['sample_timeout_s'], 'sample_timeout_s', 0)
    mapped = {}
    last_publication, last_counter = -1.0, 0
    plan = {s['id']: s for s in stations}
    recorded_ids = [r['StationID'] for r in rows]
    recorded_set = set(recorded_ids)
    check(recorded_ids == [sid for sid in ids if sid in recorded_set], 'Repeated, unknown or out-of-order recorded station')
    triggers = [instant(r['Trigger time']) for r in rows]
    check(all(a < b for a, b in zip(triggers, triggers[1:])), 'Triggers out of time order')
    for i, (row, p) in enumerate(zip(rows, points)):
        sid = row['StationID']
        check(row['Detection point'] == str(i + 1), 'Event numbering mismatch')
        check(None not in row and None not in row.values() and
              (row['RunID'], row['GroupID'], row['RoomID'], row['RunPurpose']) ==
              (m['RunID'], m['GroupID'], m['RoomID'], m['purpose']) and
              row['Trigger_source'] == 'timed_route/passive_next_result', 'CSV identity mismatch')
        check(sid in plan and sid not in mapped and row['Status'] in FINAL_STATES and
              (sid, row['Status'], row['Trigger time'], row['Sampled_at'] or None) ==
              (p['station_id'], p['status'], p['triggered_at'], p['sampled_at']) and
              (p['turn_index'], p['offset_s']) == (plan[sid]['expected_turn_index'], plan[sid]['scheduled_offset_s']),
              f'CSV, timed point or plan mismatch: {sid}')
        if cal:
            check((float(row['X_m']), float(row['Y_m']), float(row['SensorHeight_m'])) ==
                  (plan[sid]['x_m'], plan[sid]['y_m'], plan[sid]['sensor_height_m']), f'Survey mismatch: {sid}')
        if row['Status'] == 'success':
            t, rh = float(row['Temperature_°C']), float(row['Humidity_%RH'])
            check(-20 <= t <= 80 and 0 <= rh <= 100 and (t, rh) == (p['temperature_c'], p['humidity_pct']),
                  f'CSV/manifest reading mismatch: {sid}')
            published = instant(row['Sampled_at'])
            delay = (published - triggers[i]).total_seconds()
            tick, counter = float(row['Sampler_monotonic']), int(row['Sampler_successes'])
            # Trigger and result are truncated to milliseconds; publication can carry microseconds.
            check(0 <= delay < capture['sample_timeout_s'] + .001 and
                  (published - instant(row['Result time'])).total_seconds() < .001 and
                  (i + 1 == len(rows) or (published - triggers[i+1]).total_seconds() < .001) and
                  math.isfinite(tick) and tick >= 0 and tick > last_publication and counter > last_counter,
                  f'Invalid or reused publication: {sid}')
            last_publication, last_counter = tick, counter
        else:
            check(not row['Temperature_°C'] and not row['Humidity_%RH'] and
                  p['temperature_c'] is None and p['humidity_pct'] is None, f'Failed point contains a reading: {sid}')
        mapped[sid] = row
    check(capture['missed_station_ids'] == [sid for sid in ids if sid not in mapped], 'Missing station list mismatch')
    identity = {'RunID': m['RunID'], 'group_id': m['GroupID'], 'room_id': m['RoomID'],
                'layout_id': layout['layout_id'], 'calibration_id': cal['calibration_id'] if cal else None,
                'raw_csv_sha256': digest, 'manifest_sha256': hashlib.sha256(manifest_bytes).hexdigest(),
                'evidence_class': 'SOFTWARE_FIXTURE' if fixture else 'FIELD_POSITION_REVIEW'}
    return identity, cal, plan, mapped


def worksheet(run):
    identity, _, _, rows = run
    return {'run': identity, 'clock_alignment_ref': '', 'max_frame_offset_s': None,
            'observations': [{'station_id': sid, 'sampled_at': r['Sampled_at'], 'frame_at': None,
                              'observed_x_m': None, 'observed_y_m': None, 'evidence_ref': ''}
                             for sid, r in rows.items() if r['Status'] == 'success']}


def review(run, sheet):
    identity, cal, plan, rows = run
    check(sheet['run'] == identity, 'Worksheet belongs to a different run, seal or calibration')
    observations = {}
    for obs in sheet['observations']:
        sid = obs['station_id']
        check(sid in rows and sid not in observations and rows[sid]['Status'] == 'success' and
              obs['sampled_at'] == rows[sid]['Sampled_at'], f'Unknown, duplicate or mismatched observation: {sid}')
        observations[sid] = obs
    points = []
    for sid, station in plan.items():
        row = rows.get(sid, {})
        obs = observations.get(sid, {})
        status = row.get('Status', 'unrecorded')
        p = {'station_id': sid, 'capture_status': status, 'capture_note': row.get('Explanation'),
             'triggered_at': row.get('Trigger time'), 'sampled_at': row.get('Sampled_at') or None,
             'survey_xy_m': [station['x_m'], station['y_m']] if cal else None,
             'survey_evidence_ref': station['evidence_ref'] if cal else None,
             'publication_delay_s': None, 'observation': obs or None, 'frame_offset_s': None, 'error_m': None}
        points.append(p)
        if status != 'success':
            p['position_status'] = 'no_reading'
            continue
        sampled = instant(p['sampled_at'])
        p['publication_delay_s'] = (sampled - instant(p['triggered_at'])).total_seconds()
        if cal is None:
            p['position_status'] = 'software_fixture_only'
            continue
        if any(obs.get(k) in (None, '') for k in ('frame_at', 'observed_x_m', 'observed_y_m', 'evidence_ref')):
            p['position_status'] = 'missing_observation'
            continue
        if not sheet.get('clock_alignment_ref') or sheet.get('max_frame_offset_s') is None:
            p['position_status'] = 'missing_time_alignment'
            continue
        required_text(obs['evidence_ref'], 'evidence_ref')
        required_text(sheet['clock_alignment_ref'], 'clock_alignment_ref')
        finite(sheet['max_frame_offset_s'], 'max_frame_offset_s', 0)
        offset = (instant(obs['frame_at']) - sampled).total_seconds()
        p['frame_offset_s'] = offset
        if abs(offset) > sheet['max_frame_offset_s']:
            p['position_status'] = 'time_mismatch'
            continue
        for key in ('observed_x_m', 'observed_y_m'):
            finite(obs[key], key)
        dx, dy = (Decimal(str(obs['observed_' + k])) - Decimal(str(station[k])) for k in ('x_m', 'y_m'))
        error = math.hypot(dx, dy)
        finite(error, 'position error')
        p['error_m'] = error
        inside = dx * dx + dy * dy <= Decimal(str(cal['position_tolerance_m'])) ** 2
        p['position_status'] = 'within_tolerance' if inside else 'outside_tolerance'
    return {'run': identity, 'association_source': 'scheduled_time_only',
            'coordinate_system': cal['coordinate_system'] if cal else None,
            'position_tolerance_m': cal['position_tolerance_m'] if cal else None,
            'tolerance_basis': cal['tolerance_basis'] if cal else None,
            'clock_alignment_ref': sheet.get('clock_alignment_ref'), 'max_frame_offset_s': sheet.get('max_frame_offset_s'),
            'counts': dict(Counter(p['position_status'] for p in points)), 'points': points}


def calibration_fingerprint(calibration, stations):
    """Canonical survey content; stations have been validated and ordered by layout."""
    def normalized(value):
        # The browser reserializes JSON numbers, e.g. 1.0 -> 1 and -0.0 -> 0.
        # Ignore spelling differences without rounding any measured values.
        if isinstance(value, dict):
            return {k: normalized(v) for k, v in value.items()}
        if isinstance(value, list):
            return [normalized(v) for v in value]
        if type(value) is float and value.is_integer():
            return int(value)
        return value

    content = json.dumps(normalized({**calibration, 'stations': list(stations)}),
                         sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(content).hexdigest()


def map_input(run, report_path):
    identity, cal, plan, rows = run
    check(cal is not None and identity['evidence_class'] == 'FIELD_POSITION_REVIEW',
          'Software fixtures cannot supply a formal map')
    report_raw = report_path.read_bytes()
    report = json.loads(report_raw)
    sheet = {'run': report['run'], 'clock_alignment_ref': report['clock_alignment_ref'],
             'max_frame_offset_s': report['max_frame_offset_s'],
             'observations': [p['observation'] for p in report['points'] if p['observation'] is not None]}
    rebuilt = review(run, sheet)
    check(rebuilt == report, 'Position report differs from the sealed run or recomputed observations')
    points = {p['station_id']: p for p in rebuilt['points']}
    events = []
    for sid, row in rows.items():
        p = points[sid]
        obs = p['observation'] or {}
        events.append({'station_id': sid, 'event': row['Detection point'], 'capture_status': row['Status'],
                       'position_status': p['position_status'],
                       'observed_x_m': obs['observed_x_m'] if p['error_m'] is not None else None,
                       'observed_y_m': obs['observed_y_m'] if p['error_m'] is not None else None,
                       'evidence_ref': obs.get('evidence_ref') if isinstance(obs.get('evidence_ref'), str) else '',
                       'error_m': p['error_m'], 'frame_offset_s': p['frame_offset_s'],
                       'publication_delay_s': p['publication_delay_s']})
    return {'run': identity, 'report_sha256': hashlib.sha256(report_raw).hexdigest(),
            'calibration_sha256': calibration_fingerprint(cal, plan.values()), 'events': events}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path, help='Sealed CSV next to run_manifest.json')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--worksheet', type=Path, help='Create a blank observation JSON')
    mode.add_argument('--review', type=Path, help='Read a completed observation JSON')
    mode.add_argument('--map-input', type=Path, help='Verify a position report and emit its formal map input to stdout')
    parser.add_argument('--output', type=Path, help='New position report JSON (with --review)')
    args = parser.parse_args()
    if bool(args.review) != bool(args.output):
        parser.error('--review requires --output; --worksheet takes no --output')
    try:
        run = load_run(args.csv, load_layout())
        if args.map_input:
            print(json.dumps(map_input(run, args.map_input), allow_nan=False))
            return
        data = worksheet(run) if args.worksheet else review(run, json.loads(args.review.read_bytes()))
        encoded = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + '\n'
        with (args.worksheet or args.output).open('x', encoding='utf-8') as out:
            out.write(encoded)
        print(data['run']['evidence_class'], data['run']['RunID'], data.get('counts', 'blank worksheet'))
    except (ValueError, KeyError, TypeError, OSError, OverflowError, csv.Error) as exc:
        parser.exit(1, f'Position review failed: {exc}\n')


if __name__ == '__main__':
    main()
