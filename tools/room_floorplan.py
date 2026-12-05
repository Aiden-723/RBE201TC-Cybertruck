"""Prepare/check a surveyed room outline in the same coordinate frame as the stations.

Geometry and identity preflight only: no run is edited, no room coverage or
vehicle motion is inferred, and software fixture units are never called metres.
"""
import argparse
from decimal import Decimal
from itertools import combinations, product
import hashlib
import json
import math
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))  # Also works with python -I.
from review_timed_positions import calibration_fingerprint, check, load_run
from timed_station_calibration import load_layout, validate
from station_calibration import finite, required_text


IDENTITY = ('group_id', 'room_id', 'layout_id', 'calibration_id')
FRAME = ('unit', 'origin', 'x_axis', 'y_axis')
SCHEMA = 'rbe201tc-room-floorplan-v1'


def identity(calibration):
    return {key: calibration[key] for key in IDENTITY}


def frame(calibration):
    return {key: calibration['coordinate_system'][key] for key in FRAME}


def template(calibration, layout):
    surveyed = validate(calibration, layout)
    return {'schema': SCHEMA, 'evidence_class': 'FIELD_SURVEY', 'floorplan_id': '',
            'calibration': identity(calibration), 'coordinate_system': frame(calibration),
            'calibration_sha256': calibration_fingerprint(calibration, surveyed),
            'input_unit': 'm', 'survey_ref': '', 'reference_tolerance_m': None, 'tolerance_basis': '',
            'wall_boundary': [], 'reachable_boundary': [], 'surveyed_route': None,
            'reference_points': [{'station_id': '', 'xy': [None, None], 'evidence_ref': ''} for _ in range(3)]}


def number(value, label):
    finite(value, label)
    return Decimal(str(value))


def point(value, label, scale=Decimal(1)):
    check(isinstance(value, list) and len(value) == 2, f'{label}: expected an [x,y] pair')
    return tuple(number(v, label) * scale for v in value)


def cross(a, b, c):
    return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])


def on_segment(a, b, p):
    return cross(a, b, p) == 0 and all(min(u, v) <= t <= max(u, v) for u, v, t in zip(a, b, p))


def proper_cross(a, b, c, d):
    ac, ad, ca, cb = cross(a, b, c), cross(a, b, d), cross(c, d, a), cross(c, d, b)
    return ac * ad < 0 and ca * cb < 0


def edges(poly):
    return list(zip(poly, (*poly[1:], poly[0])))


def polygon(raw, label, scale):
    check(isinstance(raw, list) and 3 <= len(raw) <= 128, f'{label}: provide 3–128 vertices')
    vertices = [point(p, f'{label}[{i}]', scale) for i, p in enumerate(raw, 1)]
    check(len(set(vertices)) == len(vertices), f'{label}: duplicate vertex (closure is implicit)')
    sides = edges(vertices)
    for i, (a, b) in enumerate(sides):
        prev = vertices[i-1]
        check(not on_segment(prev, a, b) and not on_segment(a, b, prev), f'{label}: overlapping adjacent edges')
    for i, (a, b) in enumerate(sides):
        for j, (c, d) in enumerate(sides[i+2:], i+2):
            if i == 0 and j == len(sides)-1:
                continue  # These share the first vertex and were checked above.
            check(not (proper_cross(a,b,c,d) or on_segment(a,b,c) or on_segment(a,b,d) or
                       on_segment(c,d,a) or on_segment(c,d,b)), f'{label}: self-intersecting boundary')
    sqm = float(area(vertices))
    check(math.isfinite(sqm) and sqm > 0, f'{label}: boundary must have positive, finite area')
    return vertices


def area(poly):
    return abs(sum(a[0]*b[1]-a[1]*b[0] for a,b in edges(poly))) / 2


def contains(poly, p):
    inside = False
    for a, b in edges(poly):
        if on_segment(a,b,p):
            return True
        if (a[1] > p[1]) != (b[1] > p[1]) and (cross(a,b,p) > 0) == (b[1] > a[1]):
            inside = not inside
    return inside


def path_within(inner, outer, *, closed):
    if not all(contains(outer, p) for p in inner):
        return False
    outer_edges = edges(outer)
    segments = edges(inner) if closed else zip(inner, inner[1:])
    for a, b in segments:
        if any(proper_cross(a,b,c,d) for c,d in outer_edges):
            return False
        # An edge can leave through a concave corner even when its endpoints
        # are inside. Test every interval between contacts with wall vertices.
        contacts = {a, b} | {p for p in outer if on_segment(a,b,p)}
        ordered = sorted(contacts)
        for p, q in zip(ordered, ordered[1:]):
            if not contains(outer, tuple((u+v)/2 for u,v in zip(p,q))):
                return False
    return True


def pairs(points):
    return [[float(x), float(y)] for x,y in points]


def require_distinguishable_axes(expected, measured, tolerance_squared):
    # A nonzero triangle area alone is not enough: a thin triangle near x=y
    # can fit both the declared and swapped axes within the survey tolerance.
    for (ix, iy), sx, sy in product(((0, 1), (1, 0)), (1, -1), (1, -1)):
        if (ix, iy, sx, sy) == (0, 1, 1, 1):
            continue
        check(any((sx*p[ix]-q[0])**2 + (sy*p[iy]-q[1])**2 > tolerance_squared
                  for p, q in zip(measured, expected)),
              'Reference points have ambiguous axis orientation at the declared tolerance; '
              'measure additional references that distinguish swapped or reversed axes')


def validate_floorplan(doc, calibration, layout):
    surveyed = validate(calibration, layout)
    check(isinstance(doc, dict) and doc.get('schema') == SCHEMA and doc.get('evidence_class') == 'FIELD_SURVEY',
          'Expected a field-survey floorplan, not a software fixture or route sketch')
    for key in ('floorplan_id', 'survey_ref', 'tolerance_basis'):
        required_text(doc.get(key), key)
    check(doc.get('calibration') == identity(calibration) and doc.get('coordinate_system') == frame(calibration) and
          not any('SOFTWARE_FIXTURE' in value for value in identity(calibration).values()),
          'Floorplan group, room, layout, calibration or origin/axes do not match the station survey')
    fingerprint = calibration_fingerprint(calibration, surveyed)
    check(doc.get('calibration_sha256') == fingerprint,
          'Floorplan calibration fingerprint differs from the station survey; verify the survey version')
    unit = doc.get('input_unit')
    check(unit in ('m', 'cm'), 'Floorplan input_unit must be m or cm; drawing/trace units are not surveys')
    scale = Decimal(1) if unit == 'm' else Decimal('0.01')
    walls = polygon(doc.get('wall_boundary'), 'wall_boundary', scale)
    reachable = polygon(doc.get('reachable_boundary'), 'reachable_boundary', scale)
    check(path_within(reachable, walls, closed=True), 'Reachable boundary is not contained in the walls')

    stations = {p['id']: point([p['x_m'],p['y_m']], p['id']) for p in surveyed}
    tol = number(doc.get('reference_tolerance_m'), 'reference_tolerance_m')
    check(tol >= 0, 'reference_tolerance_m must be nonnegative')
    tolerance_squared = tol**2
    refs = doc.get('reference_points')
    check(isinstance(refs,list) and 3 <= len(refs) <= len(stations), 'Measure at least three station reference points')
    seen, measured, checks = set(), [], []
    for ref in refs:
        check(isinstance(ref,dict) and isinstance(ref.get('station_id'),str), 'Invalid reference point')
        sid = ref['station_id']
        check(sid in stations and sid not in seen, f'Unknown or duplicated reference: {sid}')
        required_text(ref.get('evidence_ref'), f'{sid}.evidence_ref')
        seen.add(sid)
        xy = point(ref.get('xy'), sid, scale)
        measured.append(xy)
        delta2 = sum((a-b)**2 for a,b in zip(xy,stations[sid]))
        check(delta2 <= tolerance_squared, f'{sid}: exceeds reference tolerance; recheck origin, axes and units')
        checks.append({'station_id':sid, 'floorplan_xy_m':pairs([xy])[0],
                       'station_xy_m':pairs([stations[sid]])[0], 'error_m':float(delta2.sqrt()),
                       'evidence_ref':ref['evidence_ref']})
    expected = [stations[ref['station_id']] for ref in refs]
    check(any(cross(*triple) != 0 for triple in combinations(expected,3)) and
          any(cross(*triple) != 0 for triple in combinations(measured,3)),
          'Use non-collinear station references to check both axes')
    require_distinguishable_axes(expected, measured, tolerance_squared)
    outside = [sid for sid,p in stations.items() if not contains(reachable,p)]
    check(not outside, 'Surveyed station(s) outside reachable probe area: ' + ', '.join(outside))
    route_doc = doc.get('surveyed_route')
    route, route_ref = [], ''
    if route_doc is not None:
        check(isinstance(route_doc, dict), 'surveyed_route must be a surveyed path object or null')
        required_text(route_doc.get('evidence_ref'), 'surveyed_route.evidence_ref')
        route_ref = route_doc['evidence_ref']
        xy = route_doc.get('vertices')
        check(isinstance(xy, list) and 2 <= len(xy) <= 1024, 'surveyed_route: provide 2–1024 path vertices')
        route = [point(p, 'surveyed_route.vertices', scale) for p in xy]
        check(all(a != b for a,b in zip(route, route[1:])), 'surveyed_route: repeated consecutive vertex')
        check(path_within(route, reachable, closed=False), 'Surveyed route leaves the reachable probe area')
    return {'schema':SCHEMA, 'evidence_class':'FIELD_SURVEY_PREFLIGHT', 'floorplan_id':doc['floorplan_id'],
            'calibration':identity(calibration), 'coordinate_system':frame(calibration),
            'calibration_sha256':fingerprint,
            'survey_ref':doc['survey_ref'], 'tolerance_basis':doc['tolerance_basis'],
            'reference_tolerance_m':float(tol), 'reference_checks':checks,
            'wall_boundary_m':pairs(walls), 'reachable_boundary_m':pairs(reachable),
            'room_area_m2':float(area(walls)), 'reachable_area_m2':float(area(reachable)),
            'station_ids':list(stations), 'station_xy_m':pairs(stations.values()),
            'route_xy_m':pairs(route), 'route_evidence_ref':route_ref,
            'surveyed_station_count':len(stations), 'interpolation_or_coverage_evaluated':False}


def fixture_preflight(replay, layout):
    """Recompute a known sketch->fixture transform from a sealed #4 normal replay."""
    report = read_json(replay/'replay-report.json')
    check(report.get('evidence_class') == 'SOFTWARE_FIXTURE', 'Expected #4 software replay')
    entry = report['normal']
    run_id = entry['run_id']
    check(isinstance(run_id,str) and re.fullmatch(r'[A-Za-z0-9_-]+',run_id), 'Invalid fixture RunID')
    relative = Path('normal', 'room_moving', run_id, f'temperature_points_{run_id}.csv')
    check(entry['csv'] == relative.as_posix(), 'Fixture report does not name its normal run')
    run, cal, plan, rows = load_run(replay/relative, layout)
    check(cal is None and run['evidence_class'] == 'SOFTWARE_FIXTURE' and run['RunID'] == run_id and
          run['raw_csv_sha256'] == entry['sha256'] and entry['layout_id'] == layout['layout_id'] and
          set(rows) == set(plan) and all(row['Status'] == 'success' for row in rows.values()),
          'Expected all 34 verified fixture successes')
    x0 = min(p['trace_x'] for p in plan.values())
    y0 = max(p['trace_y'] for p in plan.values())
    transform = lambda x,y: ((x-x0)/100, (y0-y)/100)
    references = {}
    for sid,p in plan.items():
        xy = transform(p['trace_x'],p['trace_y'])
        check(all(math.isclose(float(rows[sid][key]), v, rel_tol=0, abs_tol=1e-9)
                  for key,v in zip(('X_m','Y_m'),xy)), f'{sid}: wrong fixture origin, axis or scale')
        references[sid] = xy
    check(any(cross(*triple) != 0 for triple in combinations(references.values(),3)), 'No non-collinear fixture points')
    xs, ys = zip(*references.values())
    def example_outline(margin):
        # Arbitrary margins around the fixture points, never a surveyed wall.
        x0, x1 = min(xs)-margin, max(xs)+margin
        y0, y1 = min(ys)-margin, max(ys)+margin
        return [[x0,y0],[x1,y0],[x1,y1],[x0,y1]]
    return {'schema':SCHEMA, 'evidence_class':'SOFTWARE_FIXTURE', 'layout_id':layout['layout_id'],
            'RunID':run_id, 'raw_csv_sha256':run['raw_csv_sha256'], 'unit':'fixture_units_not_metres',
            'trace_origin':[x0,y0], 'trace_units_per_fixture_unit':100, 'trace_y_sign':-1,
            'wall_boundary_fixture_units':example_outline(1), 'reachable_boundary_fixture_units':example_outline(.5),
            'station_xy_fixture_units':references, 'interpolation_or_coverage_evaluated':False}


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--template', type=Path, help='Validated station calibration JSON used to seed a blank floorplan')
    mode.add_argument('--check', type=Path, help='Filled floorplan survey JSON')
    mode.add_argument('--fixture', type=Path, help='Regenerated or committed #4 replay folder, not a room survey')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--calibration', type=Path, help='Original station survey used with --check')
    source.add_argument('--run', type=Path, help='Sealed timed CSV providing calibration for --check')
    parser.add_argument('--output', type=Path, help='New JSON output (default: stdout)')
    args = parser.parse_args()
    if bool(args.check) != bool(args.calibration or args.run):
        parser.error('--calibration or --run is required with --check only')
    try:
        layout = load_layout()
        if args.template:
            result = template(read_json(args.template), layout)
        elif args.check:
            if args.run:
                _, calibration, _, _ = load_run(args.run, layout)
                check(calibration is not None, 'A software fixture cannot supply a measured survey')
            else:
                calibration = read_json(args.calibration)
            raw = args.check.read_bytes()
            result = validate_floorplan(json.loads(raw.decode('utf-8-sig')), calibration, layout)
            result['floorplan_sha256'] = hashlib.sha256(raw).hexdigest()
        else:
            result = fixture_preflight(args.fixture, layout)
        text = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(text+'\n')
        else:
            sys.stdout.buffer.write((text + chr(10)).encode('utf-8'))
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
        parser.exit(1, f'Floorplan preflight failed: {exc}\n')


if __name__ == '__main__':
    main()
