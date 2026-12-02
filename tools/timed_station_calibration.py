"""Prepare a calibration JSON for formal timed runs; optional CSV is a survey worksheet."""
import argparse
import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from station_calibration import template, validate

LAYOUT = ROOT / 'frontend' / 'route-layout.json'


def load_layout():
    return json.loads(LAYOUT.read_text(encoding='utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument('--template', type=Path, help='Write an empty measured-coordinate template')
    operation.add_argument('--validate', type=Path, help='Check a filled calibration JSON')
    parser.add_argument('--stations-csv', type=Path, help='Optional worksheet; import the JSON for timed runs')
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
        calibration = json.loads(args.validate.read_text(encoding='utf-8-sig'))
        points = validate(calibration, layout)
        if args.stations_csv:
            with args.stations_csv.open('x', encoding='utf-8-sig', newline='') as target:
                writer = csv.writer(target)
                writer.writerow(('StationID', 'X_m', 'Y_m', 'SensorHeight_m', 'Notes',
                                 'CalibrationID', 'LayoutID', 'GroupID', 'RoomID'))
                identity = tuple(calibration[key] for key in ('calibration_id', 'layout_id', 'group_id', 'room_id'))
                writer.writerows((p['id'], p['x_m'], p['y_m'], p['sensor_height_m'], p['evidence_ref'], *identity)
                                 for p in points)
        print(f'{len(points)} stations match {layout["layout_id"]}; import the validated JSON for timed runs')
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Calibration failed: {exc}\n')


if __name__ == '__main__':
    main()
