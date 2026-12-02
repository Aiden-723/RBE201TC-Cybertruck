"""Measured timed-station calibration shared by the recorder and offline checker."""
import json
import math

PLAN_FIELDS = ('id', 'order', 'expected_turn_index', 'scheduled_offset_s')


def template(layout):
    return {'layout_id': layout['layout_id'], 'calibration_id': '', 'group_id': '', 'room_id': '',
            'coordinate_system': {'unit': 'm', 'origin': '', 'x_axis': '', 'y_axis': ''},
            'position_tolerance_m': None, 'tolerance_basis': '',
            'stations': [{**{name: point[name] for name in PLAN_FIELDS},
                          'x_m': None, 'y_m': None, 'sensor_height_m': None, 'evidence_ref': ''}
                         for point in layout['stations']]}


def required_text(value, label, limit=1000):
    if (not isinstance(value, str) or not value or len(value) > limit or
            value.strip() != value or '\x00' in value):
        raise ValueError(f'{label} must be filled in (at most {limit} characters)')


def finite(value, name, minimum=None):
    try:
        valid = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid or (minimum is not None and value < minimum):
        raise ValueError(f'{name} must be a finite measured number' +
                         (f' >= {minimum}' if minimum is not None else ''))


def validate(calibration, layout):
    if not isinstance(calibration, dict) or calibration.get('layout_id') != layout['layout_id']:
        raise ValueError('Calibration layout does not match the active route')
    for name in ('calibration_id', 'group_id', 'room_id'):
        required_text(calibration.get(name), name, 80)
    required_text(calibration.get('tolerance_basis'), 'tolerance_basis')
    finite(calibration.get('position_tolerance_m'), 'position_tolerance_m', 0)
    coordinates = calibration.get('coordinate_system')
    if not isinstance(coordinates, dict) or coordinates.get('unit') != 'm':
        raise ValueError('A measured coordinate system in metres is required')
    for name in ('origin', 'x_axis', 'y_axis'):
        required_text(coordinates.get(name), name)
    surveyed = calibration.get('stations')
    planned = {point['id']: point for point in layout['stations']}
    if not isinstance(surveyed, list) or len(surveyed) != len(planned):
        raise ValueError('Calibration must include all planned stations')
    verified = {}
    for point in surveyed:
        if not isinstance(point, dict) or not isinstance(point.get('id'), str):
            raise ValueError('Invalid station entry')
        sid = point['id']
        if sid not in planned or sid in verified:
            raise ValueError(f'Unknown or duplicate station {sid}')
        if any(type(point.get(name)) not in (int, float) or point[name] != planned[sid][name]
               for name in PLAN_FIELDS[1:]):
            raise ValueError(f'Measured station does not match route order, turn or offset: {sid}')
        finite(point.get('x_m'), f'{sid}.x_m')
        finite(point.get('y_m'), f'{sid}.y_m')
        finite(point.get('sensor_height_m'), f'{sid}.sensor_height_m', 0)
        required_text(point.get('evidence_ref'), f'{sid}.evidence_ref')
        verified[sid] = point
    # Leave room for the run identifiers and notes in the 32 KiB HTTP request.
    if len(json.dumps(calibration, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()) > 24000:
        raise ValueError('Calibration exceeds 24000 UTF-8 bytes; use short evidence references')
    return [verified[sid] for sid in planned]
