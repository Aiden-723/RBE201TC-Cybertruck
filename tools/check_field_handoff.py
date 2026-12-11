"""Read-only intake check for the #10 field bundle, before position review or MATLAB.

Checks seals and schema, not the authenticity of the survey, videos or measurements.
"""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))  # Work with python -I.
from review_timed_positions import calibration_fingerprint, check, load_run, map_input
from room_floorplan import validate_floorplan
from timed_station_calibration import load_layout

INPUT_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError, csv.Error)
RUN_ID = re.compile(r'[A-Za-z0-9_-]+')


def inspect_bundle(raw, floorplan, layout):
    folders = sorted(raw.iterdir())
    check(folders, 'The raw folder must contain at least one RunID directory')
    check(all(p.is_dir() and RUN_ID.fullmatch(p.name) for p in folders),
          'Use a dedicated raw folder containing only RunID directories')
    source_bytes = floorplan.read_bytes()
    source = json.loads(source_bytes.decode('utf-8-sig'))
    runs, calibrations, surveys = [], {}, {}
    for folder in folders:
        details = {'run_id': folder.name, 'seal_status': 'invalid',
                   'survey_status': 'not_checked', 'position_status': 'not_checked'}
        runs.append(details)
        try:
            path = folder / f'temperature_points_{folder.name}.csv'
            check(list(folder.glob('temperature_points_*.csv')) == [path],
                  'Expected one original CSV named temperature_points_<RunID>.csv')
            capture = load_run(path, layout)
            identity, cal, plan, rows = capture
            check(cal is not None and identity['evidence_class'] == 'FIELD_POSITION_REVIEW',
                  'Software replay cannot be handed off as a field capture')
            check(identity['RunID'] == folder.name, 'RunID does not match this directory and filename')
            digest = calibration_fingerprint(cal, plan.values())
            calibrations[digest] = cal['calibration_id']
            details.update(seal_status='valid', raw_csv_sha256=identity['raw_csv_sha256'],
                           manifest_sha256=identity['manifest_sha256'], calibration_sha256=digest,
                           counts=dict(Counter(row['Status'] for row in rows.values())),
                           unrecorded_stations=[sid for sid in plan if sid not in rows])
        except INPUT_ERRORS as exc:
            details['seal_error'] = str(exc)
            continue

        if digest not in surveys:
            try:
                validate_floorplan(source, cal, layout)
                surveys[digest] = None
            except INPUT_ERRORS as exc:
                surveys[digest] = str(exc)
        if surveys[digest] is not None:
            details.update(survey_status='invalid', survey_error=surveys[digest])
            continue
        details['survey_status'] = 'valid'

        report = folder / 'position-review.json'
        if not report.exists():
            details['position_status'] = 'missing'
            continue
        try:
            review = map_input(capture, report)
            statuses = Counter(e['position_status'] for e in review['events'])
            details.update(position_status='verified', position_review_sha256=review['report_sha256'],
                           reviewed_event_counts=dict(statuses), accepted_positions=statuses['within_tolerance'])
        except INPUT_ERRORS as exc:
            details.update(position_status='invalid', position_error=str(exc))

    one_calibration = len(calibrations) == 1
    sealed_inputs = one_calibration and all(r['seal_status'] == r['survey_status'] == 'valid' for r in runs)
    accepted = sum(r.get('accepted_positions', 0) for r in runs)
    reviewed_inputs = sealed_inputs and all(r['position_status'] == 'verified' for r in runs) and accepted > 0
    return {'schema': 'rbe201tc-field-handoff-v1',
            'scope': 'software_preflight_not_authenticated_field_evidence_or_matlab_result',
            'floorplan_sha256': hashlib.sha256(source_bytes).hexdigest(),
            'one_calibration': one_calibration, 'calibrations': calibrations,
            'sealed_inputs_pass': sealed_inputs, 'reviewed_inputs_pass': reviewed_inputs,
            'accepted_positions': accepted, 'runs': runs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('raw', type=Path, help='Folder containing only per-RunID subfolders')
    parser.add_argument('floorplan', type=Path, help='Original filled room survey, not a preflight report')
    parser.add_argument('--reviewed', action='store_true', help='Require verified reports and at least one accepted point')
    parser.add_argument('--output', type=Path, help='New report JSON outside raw (default: stdout)')
    args = parser.parse_args()
    try:
        if args.output is not None:
            check(not args.output.resolve().is_relative_to(args.raw.resolve()),
                  'Report output must be outside the raw input directory')
        data = inspect_bundle(args.raw, args.floorplan, load_layout())
        encoded = json.dumps(data, ensure_ascii=True, allow_nan=False, indent=2) + '\n'
        if args.output is None:
            print(encoded, end='')
        else:
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(encoded)
    except INPUT_ERRORS as exc:
        parser.exit(1, f'Field handoff check failed: {exc}\n')
    return int(not data['reviewed_inputs_pass' if args.reviewed else 'sealed_inputs_pass'])


if __name__ == '__main__':
    sys.exit(main())
