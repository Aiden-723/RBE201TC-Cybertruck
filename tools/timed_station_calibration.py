"""Generate and check a measured station calibration against the GitHub layout."""

import argparse
import csv
import json
import math
from pathlib import Path

LAYOUT = Path(__file__).resolve().parents[1] / 'frontend' / 'route-layout.json'
PLAN_FIELDS = ('id', 'order', 'expected_turn_index', 'scheduled_offset_s')
CSV_FIELDS = ('StationID', 'X_m', 'Y_m', 'SensorHeight_m', 'Notes')


def load_layout():
    return json.loads(LAYOUT.read_text(encoding='utf-8'))


def template(layout):
    return {'layout_id': layout['layout_id'], 'calibration_id': '', 'group_id': '', 'room_id': '',
            'coordinate_system': {'unit': 'm', 'origin': '', 'x_axis': '', 'y_axis': ''},
            'position_tolerance_m': None, 'tolerance_basis': '',
            'stations': [{**{name: point[name] for name in PLAN_FIELDS},
                          'x_m': None, 'y_m': None, 'sensor_height_m': None, 'evidence_ref': ''}
                         for point in layout['stations']]}


def required_text(value, label):
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f'{label} must be filled in')


def finite(value, name, minimum=None):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f'{name} must be a finite measured number')
    if minimum is not None and value < minimum:
        raise ValueError(f'{name} must be at least {minimum}')


def validate(course_data, layout):
    if not isinstance(course_data, dict) or course_data.get('layout_id') != layout['layout_id']:
        raise ValueError('Calibration layout does not match the repository route')
    for name in ('calibration_id', 'group_id', 'room_id', 'tolerance_basis'):
        required_text(course_data.get(name), name)
    tolerance = course_data.get('position_tolerance_m')
    finite(tolerance, 'position_tolerance_m', 0)
    coordinates = course_data.get('coordinate_system')
    if not isinstance(coordinates, dict) or coordinates.get('unit') != 'm':
        raise ValueError('A measured coordinate system in metres is required')
    for name in ('origin', 'x_axis', 'y_axis'):
        required_text(coordinates.get(name), name)
    surveyed = course_data.get('stations')
    planned = {point['id']: point for point in layout['stations']}
    if not isinstance(surveyed, list) or len(surveyed) != len(planned):
        raise ValueError('Calibration must include all 34 planned stations')
    verified = {}
    for point in surveyed:
        if not isinstance(point, dict) or not isinstance(point.get('id'), str):
            raise ValueError('Invalid station entry')
        sid = point['id']
        if sid not in planned or sid in verified:
            raise ValueError(f'Unknown or duplicate station {sid}')
        if any(type(point.get(name)) is not type(planned[sid][name]) or point[name] != planned[sid][name]
               for name in PLAN_FIELDS):
            raise ValueError(f'Measured station does not match route order, turn or offset: {sid}')
        finite(point.get('x_m'), f'{sid}.x_m')
        finite(point.get('y_m'), f'{sid}.y_m')
        finite(point.get('sensor_height_m'), f'{sid}.sensor_height_m', 0)
        required_text(point.get('evidence_ref'), f'{sid}.evidence_ref')
        verified[sid] = point
    return [verified[sid] for sid in planned]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument('--template', type=Path, help='Write an empty measured-coordinate template')
    operation.add_argument('--validate', type=Path, help='Check a filled calibration JSON')
    parser.add_argument('--stations-csv', type=Path, help='Write an import-ready station table after validation')
    args = parser.parse_args()
    if args.template and args.stations_csv:
        parser.error('--stations-csv requires --validate')
    try:
        layout = load_layout()
        if args.template:
            with args.template.open('x', encoding='utf-8') as target:
                json.dump(template(layout), target, indent=2)
                target.write('\n')
            print(args.template)
            return
        points = validate(json.loads(args.validate.read_text(encoding='utf-8-sig')), layout)
        if args.stations_csv:
            with args.stations_csv.open('x', encoding='utf-8-sig', newline='') as target:
                writer = csv.writer(target)
                writer.writerow(CSV_FIELDS)
                writer.writerows((p['id'], p['x_m'], p['y_m'], p['sensor_height_m'], p['evidence_ref'])
                                 for p in points)
        print(f'{len(points)} stations match {layout["layout_id"]}')
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Calibration failed: {exc}\n')


if __name__ == '__main__':
    main()
