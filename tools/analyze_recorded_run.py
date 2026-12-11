"""Analyze a recorded station CSV (course-manual analysis schema) and render maps.

Pure standard-library counterpart to matlab/analyze_recorded_run.m:
- Applies the same QC, Magnus-Tetens dew point, Thom Discomfort Index,
  trigger-to-publication latency, convex-hull spatial support, and segment stats.
- Exports CSV/JSON/Markdown summaries and vector SVG figures (plus optional PNG
  screenshots when Chrome/Edge is available via --browser or auto-detection).
- Never modifies the original CSV and refuses to overwrite an existing output dir.
"""
import argparse
import csv
from datetime import datetime
from html import escape
import json
import math
from pathlib import Path
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LAYOUT = ROOT / 'frontend/route-layout.json'
REQUIRED_COLUMNS = (
    'StationID', 'Temperature_C', 'RH_pct', 'Timestamp', 'RunID',
    'DetectionPoint', 'Trigger_at', 'Result_at', 'Status',
)


def parse_finite_number(text):
    text = (text or '').strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


_ISO_RE = re.compile(r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?([+-]\d{2}:\d{2})$')


def parse_iso_timestamp(text):
    text = (text or '').strip()
    if not text:
        return None
    if text.endswith(('Z', 'z')):
        text = text[:-1] + '+00:00'
    match = _ISO_RE.match(text)
    if not match:
        return None
    head, frac, tz = match.groups()
    if frac is not None:
        frac = (frac + '000000')[:6]
        text = f'{head}.{frac}{tz}'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt


def compute_dew_point(temp_c, rh_pct):
    if rh_pct <= 0:
        return None
    a, b = 17.625, 243.04
    gamma = math.log(rh_pct / 100.0) + (a * temp_c) / (b + temp_c)
    return (b * gamma) / (a - gamma)


def compute_discomfort_index(temp_c, rh_pct):
    return temp_c - 0.55 * (1.0 - 0.01 * rh_pct) * (temp_c - 14.5)


def load_route_layout(layout_path):
    raw = json.loads(Path(layout_path).read_text(encoding='utf-8-sig'))
    stations = raw['stations']
    x0 = min(float(s['trace_x']) for s in stations)
    y0 = max(float(s['trace_y']) for s in stations)

    def xy(item):
        return (float(item['trace_x']) - x0) / 100.0, (y0 - float(item['trace_y'])) / 100.0

    station_map = {}
    for s in stations:
        sx, sy = xy(s)
        station_map[s['id']] = {
            'x': sx,
            'y': sy,
            'route_leg_index': int(s['route_leg_index']),
            'scheduled_offset_s': int(s['scheduled_offset_s']),
        }
    route_xy = [xy(v) for v in raw['traced_route']['vertices']]
    return {
        'layout_id': raw['layout_id'],
        'stations': station_map,
        'route_xy': route_xy,
    }


def convex_hull(points):
    pts = sorted(set((round(x, 12), round(y, 12)) for x, y in points))
    if len(pts) < 3:
        return []

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    if len(hull) < 3 or polygon_area(hull) <= 1e-12:
        return []
    return hull + [hull[0]]


def polygon_area(ring):
    if len(ring) < 3:
        return 0.0
    total = 0.0
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % len(ring)]
        total += x1 * y2 - x2 * y1
    return abs(total) * 0.5


def metric_stats(values):
    clean = [v for v in values if v is not None and math.isfinite(v)]
    if not clean:
        return {'min': None, 'max': None, 'mean': None, 'median': None, 'std': None, 'is_uniform': False}
    lo, hi = min(clean), max(clean)
    sd = statistics.stdev(clean) if len(clean) >= 2 else 0.0
    return {
        'min': lo,
        'max': hi,
        'mean': statistics.mean(clean),
        'median': statistics.median(clean),
        'std': sd,
        'is_uniform': (hi - lo) < 1e-12,
    }


def analyze_csv(csv_path, layout_path=DEFAULT_LAYOUT):
    csv_path = Path(csv_path)
    if not csv_path.is_file():
        raise FileNotFoundError(f'Input CSV not found: {csv_path}')

    layout = load_route_layout(layout_path) if layout_path and Path(layout_path).is_file() else None
    with csv_path.open('r', encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError('CSV file has no header row')
        missing = [c for c in REQUIRED_COLUMNS if c not in reader.fieldnames]
        if missing:
            raise ValueError(f'Missing required columns: {", ".join(missing)}')
        raw_rows = list(reader)

    accepted = []
    excluded = []
    for idx, row in enumerate(raw_rows, start=1):
        sid = (row.get('StationID') or '').strip()
        rid = (row.get('RunID') or '').strip()
        status = (row.get('Status') or '').strip().lower()

        def reject(reason):
            excluded.append({
                'StationID': sid,
                'RunID': rid,
                'Status': (row.get('Status') or '').strip(),
                'Temperature_C': (row.get('Temperature_C') or '').strip(),
                'RH_pct': (row.get('RH_pct') or '').strip(),
                'Timestamp': (row.get('Timestamp') or '').strip(),
                'ExclusionReason': reason,
            })

        if not sid or not rid:
            reject('missing_identity')
            continue
        if status != 'success':
            reject('non_success_status')
            continue
        temp_c = parse_finite_number(row.get('Temperature_C'))
        rh_pct = parse_finite_number(row.get('RH_pct'))
        if temp_c is None or rh_pct is None or not (-20.0 <= temp_c <= 80.0) or not (0.0 <= rh_pct <= 100.0):
            reject('invalid_sensor_value')
            continue
        dt_ts = parse_iso_timestamp(row.get('Timestamp'))
        dt_trig = parse_iso_timestamp(row.get('Trigger_at'))
        dt_res = parse_iso_timestamp(row.get('Result_at'))
        if dt_ts is None or dt_trig is None or dt_res is None:
            reject('invalid_timestamp')
            continue
        if dt_res < dt_trig:
            reject('result_before_trigger')
            continue
        height_m = parse_finite_number(row.get('SensorHeight_m'))
        if height_m is not None and height_m < 0:
            reject('negative_sensor_height')
            continue

        det_pt = parse_finite_number(row.get('DetectionPoint'))
        x_m = parse_finite_number(row.get('X_m'))
        y_m = parse_finite_number(row.get('Y_m'))
        leg_idx = None
        sched_off = None
        if layout and sid in layout['stations']:
            leg_idx = layout['stations'][sid]['route_leg_index']
            sched_off = layout['stations'][sid]['scheduled_offset_s']

        accepted.append({
            'StationID': sid,
            'RunID': rid,
            'DetectionPoint': int(det_pt) if det_pt is not None and det_pt.is_integer() else (det_pt if det_pt is not None else idx),
            'RouteLegIndex': leg_idx,
            'ScheduledOffset_s': sched_off,
            'Temperature_C': temp_c,
            'RH_pct': rh_pct,
            'DewPoint_C': compute_dew_point(temp_c, rh_pct),
            'DiscomfortIndex_C': compute_discomfort_index(temp_c, rh_pct),
            'Trigger_at': (row.get('Trigger_at') or '').strip(),
            'Timestamp': (row.get('Timestamp') or '').strip(),
            'Result_at': (row.get('Result_at') or '').strip(),
            '_dt_ts': dt_ts,
            '_dt_trig': dt_trig,
            'PublicationDelay_s': (dt_ts - dt_trig).total_seconds(),
            'CompletionDelay_s': (dt_res - dt_ts).total_seconds(),
            'TotalDelay_s': (dt_res - dt_trig).total_seconds(),
            'RunPurpose': (row.get('RunPurpose') or '').strip(),
            'GroupID': (row.get('GroupID') or '').strip(),
            'RoomID': (row.get('RoomID') or '').strip(),
            'X_m': x_m,
            'Y_m': y_m,
            'SensorHeight_m': height_m,
        })

    if not accepted:
        return {
            'raw_count': len(raw_rows),
            'accepted': [],
            'excluded': excluded,
            'coord_meta': None,
            'support': None,
            'segments': [],
            'summary': None,
            'layout': layout,
        }

    first_trig = min(r['_dt_trig'] for r in accepted)
    for r in accepted:
        r['ElapsedFromFirstTrigger_s'] = (r['_dt_ts'] - first_trig).total_seconds()

    if all(r['X_m'] is not None and r['Y_m'] is not None for r in accepted):
        for r in accepted:
            r['PlotX'] = r['X_m']
            r['PlotY'] = r['Y_m']
            r['CoordinateSource'] = 'metric_csv_coordinates'
        coord_meta = {
            'mode': 'metric_csv_coordinates',
            'is_metric': True,
            'unit_label': 'm',
            'axis_x_label': 'X (m)',
            'axis_y_label': 'Y (m)',
            'layout_id': '',
            'note': 'Measured metric coordinates supplied in CSV.',
        }
    else:
        if layout is None:
            raise ValueError('CSV has missing X_m/Y_m and no route-layout.json is available')
        for r in accepted:
            sid = r['StationID']
            if sid not in layout['stations']:
                raise ValueError(f'StationID {sid} not found in route layout {layout["layout_id"]}')
            r['PlotX'] = layout['stations'][sid]['x']
            r['PlotY'] = layout['stations'][sid]['y']
            r['CoordinateSource'] = 'schematic_route_layout'
        coord_meta = {
            'mode': 'schematic_route_layout',
            'is_metric': False,
            'unit_label': 'schematic units (non-metric)',
            'axis_x_label': 'X (schematic route units, non-metric)',
            'axis_y_label': 'Y (schematic route units, non-metric)',
            'layout_id': layout['layout_id'],
            'note': 'CSV X_m/Y_m are empty; station positions are plotted on the 34-point schematic route layout (non-metric).',
        }

    pts = [(r['PlotX'], r['PlotY']) for r in accepted]
    hull = convex_hull(pts)
    hull_area = polygon_area(hull[:-1]) if hull else 0.0
    ref_xy = layout['route_xy'] if (not coord_meta['is_metric'] and layout) else pts
    bbox_w = max(p[0] for p in ref_xy) - min(p[0] for p in ref_xy)
    bbox_h = max(p[1] for p in ref_xy) - min(p[1] for p in ref_xy)
    bbox_area = max(bbox_w * bbox_h, 0.0)
    steps = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]
    support = {
        'unique_points': len(set((round(x, 12), round(y, 12)) for x, y in pts)),
        'has_convex_hull': bool(hull),
        'hull_xy': hull,
        'hull_area': hull_area,
        'bounding_box_area': bbox_area,
        'hull_to_bbox_percent': (100.0 * hull_area / bbox_area) if bbox_area > 0 else 0.0,
        'adjacent_step_median': statistics.median(steps) if steps else None,
        'adjacent_step_min': min(steps) if steps else None,
        'adjacent_step_max': max(steps) if steps else None,
        'area_unit': f"{coord_meta['unit_label']}^2",
    }

    legs = sorted({r['RouteLegIndex'] for r in accepted if r['RouteLegIndex'] is not None})
    segments = []
    if legs:
        for leg in legs:
            sub = [r for r in accepted if r['RouteLegIndex'] == leg]
            segments.append({
                'RouteLegIndex': leg,
                'ValidStations': len(sub),
                'StationIDs': ','.join(r['StationID'] for r in sub),
                'MeanTemp_C': statistics.mean(r['Temperature_C'] for r in sub),
                'MeanRH_pct': statistics.mean(r['RH_pct'] for r in sub),
                'MeanPubDelay_s': statistics.mean(r['PublicationDelay_s'] for r in sub),
                'MaxPubDelay_s': max(r['PublicationDelay_s'] for r in sub),
            })
    else:
        segments.append({
            'RouteLegIndex': 1,
            'ValidStations': len(accepted),
            'StationIDs': ','.join(r['StationID'] for r in accepted),
            'MeanTemp_C': statistics.mean(r['Temperature_C'] for r in accepted),
            'MeanRH_pct': statistics.mean(r['RH_pct'] for r in accepted),
            'MeanPubDelay_s': statistics.mean(r['PublicationDelay_s'] for r in accepted),
            'MaxPubDelay_s': max(r['PublicationDelay_s'] for r in accepted),
        })

    elapsed_vals = [r['ElapsedFromFirstTrigger_s'] for r in accepted]
    summary = {
        'schema': 'rbe201tc-recorded-run-analysis-v1',
        'source_csv_name': csv_path.name,
        'run_ids': list(dict.fromkeys(r['RunID'] for r in accepted)),
        'run_purposes': list(dict.fromkeys(r['RunPurpose'] for r in accepted if r['RunPurpose'])),
        'total_rows': len(raw_rows),
        'accepted_rows': len(accepted),
        'excluded_rows': len(excluded),
        'completion_rate_percent': 100.0 * len(accepted) / max(len(raw_rows), 1),
        'coordinate_mode': coord_meta['mode'],
        'coordinates_are_metric': coord_meta['is_metric'],
        'coordinate_note': coord_meta['note'],
        'temperature_C': metric_stats([r['Temperature_C'] for r in accepted]),
        'humidity_pct': metric_stats([r['RH_pct'] for r in accepted]),
        'dew_point_C': metric_stats([r['DewPoint_C'] for r in accepted]),
        'discomfort_index_C': metric_stats([r['DiscomfortIndex_C'] for r in accepted]),
        'publication_delay_s': metric_stats([r['PublicationDelay_s'] for r in accepted]),
        'completion_delay_s': metric_stats([r['CompletionDelay_s'] for r in accepted]),
        'total_delay_s': metric_stats([r['TotalDelay_s'] for r in accepted]),
        'elapsed_span_s': max(elapsed_vals) - min(elapsed_vals),
        'spatial_support': {k: v for k, v in support.items() if k != 'hull_xy'} | {
            'note': 'Convex hull area is geometric support only, not measured room area or prediction accuracy.'
        },
        'segment_count': len(segments),
        'limitations': [
            'Single-run capture without multi-run repeatability variance unless additional runs are supplied.',
            'Timed route association depends on sensor publication delay (Timestamp - Trigger_at).',
            coord_meta['note'],
        ],
    }
    return {
        'raw_count': len(raw_rows),
        'accepted': accepted,
        'excluded': excluded,
        'coord_meta': coord_meta,
        'support': support,
        'segments': segments,
        'summary': summary,
        'layout': layout,
    }


def lerp_color(anchors, t):
    t = max(0.0, min(1.0, t))
    pos = t * (len(anchors) - 1)
    idx = min(int(math.floor(pos)), len(anchors) - 2)
    frac = pos - idx
    c0, c1 = anchors[idx], anchors[idx + 1]
    rgb = tuple(int(round(c0[i] + frac * (c1[i] - c0[i]))) for i in range(3))
    return f'rgb({rgb[0]},{rgb[1]},{rgb[2]})'


def map_bounds(accepted, layout, coord_meta):
    xs = [r['PlotX'] for r in accepted]
    ys = [r['PlotY'] for r in accepted]
    if not coord_meta['is_metric'] and layout:
        xs += [p[0] for p in layout['route_xy']]
        ys += [p[1] for p in layout['route_xy']]
    dx = max(max(xs) - min(xs), 1.0)
    dy = max(max(ys) - min(ys), 1.0)
    pad = 0.08 * max(dx, dy)
    return min(xs) - pad, max(xs) + pad * 1.4, min(ys) - pad, max(ys) + pad


def render_spatial_svg(accepted, field, title_text, unit, layout, coord_meta, support, anchors, uniform_pad, hard_bounds):
    width, height = 1120, 720
    margin_l, margin_t, plot_w, plot_h = 88, 96, 860, 470
    xmin, xmax, ymin, ymax = map_bounds(accepted, layout, coord_meta)
    scale = min(plot_w / (xmax - xmin), plot_h / (ymax - ymin))
    used_w, used_h = scale * (xmax - xmin), scale * (ymax - ymin)
    left = margin_l + (plot_w - used_w) / 2.0
    top = margin_t + (plot_h - used_h) / 2.0

    def px(x, y):
        return left + (x - xmin) * scale, top + (ymax - y) * scale

    vals = [r[field] for r in accepted]
    lo, hi = min(vals), max(vals)
    is_uniform = (hi - lo) < 1e-12
    c_lo, c_hi = (max(hard_bounds[0], lo - uniform_pad), min(hard_bounds[1], hi + uniform_pad)) if is_uniform else (lo, hi)

    def color_of(v):
        t = 0.5 if (c_hi - c_lo) < 1e-12 else (v - c_lo) / (c_hi - c_lo)
        return lerp_color(anchors, t)

    ink, muted, grid = '#1c2430', '#546476', '#dfe6ee'
    grad_id = f'grad_{field}'
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'font-family="Segoe UI, Arial, sans-serif" fill="{ink}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<defs>',
        f'<linearGradient id="{grad_id}" x1="0%" y1="100%" x2="0%" y2="0%">',
    ]
    for i, c in enumerate(anchors):
        pct = 100.0 * i / (len(anchors) - 1)
        svg.append(f'<stop offset="{pct:.1f}%" stop-color="rgb({c[0]},{c[1]},{c[2]})"/>')
    svg.append('</linearGradient></defs>')

    sub = (f'N = {len(accepted)} stations | Uniform observed value: {vals[0]:.2f} {unit} | {coord_meta["mode"]}'
           if is_uniform else
           f'N = {len(accepted)} stations | Range: {lo:.2f}–{hi:.2f} {unit} (mean {statistics.mean(vals):.2f}) | {coord_meta["mode"]}')
    svg.append(f'<text x="{margin_l}" y="42" font-size="24" font-weight="700">{escape(title_text)}</text>')
    svg.append(f'<text x="{margin_l}" y="68" font-size="13.5" fill="{muted}">{escape(sub)}</text>')

    # Grid & frame
    step_x = max(1, round((xmax - xmin) / 8))
    step_y = max(1, round((ymax - ymin) / 5))
    gx = math.ceil(xmin / step_x) * step_x
    while gx <= xmax + 1e-9:
        x_p, _ = px(gx, ymin)
        svg.append(f'<line x1="{x_p:.2f}" y1="{top:.2f}" x2="{x_p:.2f}" y2="{top + used_h:.2f}" stroke="{grid}"/>')
        svg.append(f'<text x="{x_p:.2f}" y="{top + used_h + 20:.2f}" text-anchor="middle" font-size="12" fill="{muted}">{gx:g}</text>')
        gx += step_x
    gy = math.ceil(ymin / step_y) * step_y
    while gy <= ymax + 1e-9:
        _, y_p = px(xmin, gy)
        svg.append(f'<line x1="{left:.2f}" y1="{y_p:.2f}" x2="{left + used_w:.2f}" y2="{y_p:.2f}" stroke="{grid}"/>')
        svg.append(f'<text x="{left - 10:.2f}" y="{y_p + 4:.2f}" text-anchor="end" font-size="12" fill="{muted}">{gy:g}</text>')
        gy += step_y

    svg.append(f'<rect x="{left:.2f}" y="{top:.2f}" width="{used_w:.2f}" height="{used_h:.2f}" fill="none" stroke="#8fa0b2" stroke-width="1.2"/>')

    # Convex hull support
    if support['has_convex_hull']:
        hull_pts = ' '.join(f'{px(x, y)[0]:.2f},{px(x, y)[1]:.2f}' for x, y in support['hull_xy'])
        fill_col = color_of(statistics.mean(vals))
        svg.append(f'<polygon points="{hull_pts}" fill="{fill_col}" fill-opacity="0.34" stroke="#5d6d7e" stroke-dasharray="6 4" stroke-width="1.3"/>')

    # Route polyline
    if not coord_meta['is_metric'] and layout:
        route_pts = ' '.join(f'{px(x, y)[0]:.2f},{px(x, y)[1]:.2f}' for x, y in layout['route_xy'])
        svg.append(f'<polyline points="{route_pts}" fill="none" stroke="#ffffff" stroke-width="3.2"/>')
        svg.append(f'<polyline points="{route_pts}" fill="none" stroke="#303d4d" stroke-width="1.6" stroke-dasharray="3 4"/>')

    # Station points & labels
    for r in accepted:
        sx, sy = px(r['PlotX'], r['PlotY'])
        svg.append(f'<circle cx="{sx:.2f}" cy="{sy:.2f}" r="6" fill="{color_of(r[field])}" stroke="#101820" stroke-width="1.2"/>')
        svg.append(f'<text x="{sx + 9:.2f}" y="{sy + 4:.2f}" font-size="10.5" fill="{ink}">{escape(r["StationID"])}</text>')

    # Colorbar
    cb_x, cb_y, cb_w, cb_h = left + used_w + 34, top, 22, used_h
    svg.append(f'<rect x="{cb_x:.2f}" y="{cb_y:.2f}" width="{cb_w}" height="{cb_h:.2f}" fill="url(#{grad_id})" stroke="#8fa0b2"/>')
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        v = c_lo + frac * (c_hi - c_lo)
        ty = cb_y + (1.0 - frac) * cb_h
        svg.append(f'<line x1="{cb_x + cb_w:.2f}" y1="{ty:.2f}" x2="{cb_x + cb_w + 5:.2f}" y2="{ty:.2f}" stroke="{ink}"/>')
        svg.append(f'<text x="{cb_x + cb_w + 9:.2f}" y="{ty + 4:.2f}" font-size="12" fill="{ink}">{v:.2f}</text>')
    svg.append(f'<text x="{cb_x + 12:.2f}" y="{cb_y - 12:.2f}" text-anchor="middle" font-size="12" font-weight="600">{escape(unit)}</text>')

    # Axis labels & footnotes
    svg.append(f'<text x="{left + used_w / 2:.2f}" y="{top + used_h + 46:.2f}" text-anchor="middle" font-size="13" font-weight="600">{escape(coord_meta["axis_x_label"])}</text>')
    svg.append(f'<text x="26" y="{top + used_h / 2:.2f}" text-anchor="middle" font-size="13" font-weight="600" transform="rotate(-90 26 {top + used_h / 2:.2f})">{escape(coord_meta["axis_y_label"])}</text>')

    note1 = (f'Convex hull support: {support["hull_area"]:.2f} {support["area_unit"]} '
             f'({support["hull_to_bbox_percent"]:.1f}% of route bounding envelope). White exterior = unsampled, no extrapolation.')
    note2 = (f'Observed values are uniform ({vals[0]:.2f} {unit}); colour axis padded for visibility. {coord_meta["note"]}'
             if is_uniform else coord_meta['note'])
    svg.append(f'<text x="{margin_l}" y="{height - 46}" font-size="12" fill="{muted}">{escape(note1)}</text>')
    svg.append(f'<text x="{margin_l}" y="{height - 24}" font-size="12" fill="{muted}">{escape(note2)}</text>')
    svg.append('</svg>')
    return ''.join(svg), width, height


def render_thermal_indices_svg(accepted, layout, coord_meta, support):
    width, height = 1240, 560
    ink, muted, grid = '#1c2430', '#546476', '#dfe6ee'
    xmin, xmax, ymin, ymax = map_bounds(accepted, layout, coord_meta)
    panels = [
        ('DewPoint_C', 'Dew Point (°C)', '°C', 62, [(239, 224, 184), (224, 168, 85), (191, 102, 35), (128, 48, 16)]),
        ('DiscomfortIndex_C', 'Thom Discomfort Index (°C)', '°C', 656, [(214, 232, 198), (133, 191, 118), (56, 138, 72), (22, 82, 44)]),
    ]
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'font-family="Segoe UI, Arial, sans-serif" fill="{ink}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<defs>',
    ]
    for field, _, _, _, anchors in panels:
        svg.append(f'<linearGradient id="tgrad_{field}" x1="0%" y1="100%" x2="0%" y2="0%">')
        for i, c in enumerate(anchors):
            svg.append(f'<stop offset="{100.0 * i / (len(anchors) - 1):.1f}%" stop-color="rgb({c[0]},{c[1]},{c[2]})"/>')
        svg.append('</linearGradient>')
    svg.append('</defs>')
    svg.append('<text x="48" y="38" font-size="22" font-weight="700">Derived Thermal Environment Indices (Mapping Extension)</text>')
    svg.append(f'<text x="48" y="62" font-size="13" fill="{muted}">Magnus-Tetens Dew Point &amp; Thom Discomfort Index | {escape(coord_meta["mode"])}</text>')

    plot_w, plot_h = 440, 320
    for field, title_text, unit, ox, anchors in panels:
        vals = [r[field] for r in accepted if r[field] is not None]
        lo, hi = min(vals), max(vals)
        is_uniform = (hi - lo) < 1e-12
        c_lo, c_hi = (lo - 1.0, hi + 1.0) if is_uniform else (lo, hi)

        def col(v):
            t = 0.5 if (c_hi - c_lo) < 1e-12 else (v - c_lo) / (c_hi - c_lo)
            return lerp_color(anchors, t)

        scale = min(plot_w / (xmax - xmin), plot_h / (ymax - ymin))
        used_w, used_h = scale * (xmax - xmin), scale * (ymax - ymin)
        left, top = ox + 22, 128 + (plot_h - used_h) / 2.0

        def px(x, y):
            return left + (x - xmin) * scale, top + (ymax - y) * scale

        svg.append(f'<text x="{left:.2f}" y="106" font-size="15.5" font-weight="700">{escape(title_text)} — mean {statistics.mean(vals):.2f} {unit}</text>')
        step_x = max(1, round((xmax - xmin) / 6))
        step_y = max(1, round((ymax - ymin) / 4))
        gx = math.ceil(xmin / step_x) * step_x
        while gx <= xmax + 1e-9:
            x_p, _ = px(gx, ymin)
            svg.append(f'<line x1="{x_p:.2f}" y1="{top:.2f}" x2="{x_p:.2f}" y2="{top + used_h:.2f}" stroke="{grid}"/>')
            svg.append(f'<text x="{x_p:.2f}" y="{top + used_h + 18:.2f}" text-anchor="middle" font-size="11" fill="{muted}">{gx:g}</text>')
            gx += step_x
        gy = math.ceil(ymin / step_y) * step_y
        while gy <= ymax + 1e-9:
            _, y_p = px(xmin, gy)
            svg.append(f'<line x1="{left:.2f}" y1="{y_p:.2f}" x2="{left + used_w:.2f}" y2="{y_p:.2f}" stroke="{grid}"/>')
            svg.append(f'<text x="{left - 8:.2f}" y="{y_p + 4:.2f}" text-anchor="end" font-size="11" fill="{muted}">{gy:g}</text>')
            gy += step_y

        svg.append(f'<rect x="{left:.2f}" y="{top:.2f}" width="{used_w:.2f}" height="{used_h:.2f}" fill="none" stroke="#8fa0b2"/>')
        if support['has_convex_hull']:
            hull_pts = ' '.join(f'{px(x, y)[0]:.2f},{px(x, y)[1]:.2f}' for x, y in support['hull_xy'])
            svg.append(f'<polygon points="{hull_pts}" fill="{col(statistics.mean(vals))}" fill-opacity="0.34" stroke="#5d6d7e" stroke-dasharray="5 4"/>')
        if not coord_meta['is_metric'] and layout:
            route_pts = ' '.join(f'{px(x, y)[0]:.2f},{px(x, y)[1]:.2f}' for x, y in layout['route_xy'])
            svg.append(f'<polyline points="{route_pts}" fill="none" stroke="#303d4d" stroke-width="1.3" stroke-dasharray="3 4"/>')
        for r in accepted:
            if r[field] is None:
                continue
            sx, sy = px(r['PlotX'], r['PlotY'])
            svg.append(f'<circle cx="{sx:.2f}" cy="{sy:.2f}" r="5" fill="{col(r[field])}" stroke="#101820" stroke-width="1"/>')

        cb_x, cb_y, cb_w, cb_h = left + used_w + 16, top, 14, used_h
        svg.append(f'<rect x="{cb_x:.2f}" y="{cb_y:.2f}" width="{cb_w}" height="{cb_h:.2f}" fill="url(#tgrad_{field})" stroke="#8fa0b2"/>')
        for frac in (0.0, 0.5, 1.0):
            v = c_lo + frac * (c_hi - c_lo)
            ty = cb_y + (1.0 - frac) * cb_h
            svg.append(f'<text x="{cb_x + cb_w + 6:.2f}" y="{ty + 4:.2f}" font-size="11" fill="{ink}">{v:.2f}</text>')
        svg.append(f'<text x="{left + used_w / 2:.2f}" y="{top + used_h + 40:.2f}" text-anchor="middle" font-size="12" fill="{muted}">{escape(coord_meta["axis_x_label"])}</text>')
        svg.append(f'<text x="{ox - 24:.2f}" y="{top + used_h / 2:.2f}" text-anchor="middle" font-size="11.5" fill="{muted}" transform="rotate(-90 {ox - 24:.2f} {top + used_h / 2:.2f})">Y</text>')
    svg.append(f'<text x="48" y="{height - 20}" font-size="12" fill="{muted}">{escape(coord_meta["note"])}</text>')
    svg.append('</svg>')
    return ''.join(svg), width, height


def render_qc_latency_svg(accepted, excluded, summary):
    width, height = 1180, 740
    ink, muted, grid = '#1c2430', '#546476', '#e2e8f0'
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'font-family="Segoe UI, Arial, sans-serif" fill="{ink}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="72" y="40" font-size="22" font-weight="700">Sampling QC &amp; DHT11 Publication Latency ({len(accepted)} accepted / {len(excluded)} excluded)</text>',
        f'<text x="72" y="64" font-size="13" fill="{muted}">Publication delay (Timestamp − Trigger_at): min {summary["publication_delay_s"]["min"]:.3f} s, '
        f'median {summary["publication_delay_s"]["median"]:.3f} s, mean {summary["publication_delay_s"]["mean"]:.3f} s, '
        f'max {summary["publication_delay_s"]["max"]:.3f} s</text>',
    ]

    # Panel 1: stacked bar chart of publication + completion latency
    p1_l, p1_t, p1_w, p1_h = 76, 98, 1040, 250
    max_tot = max(max(r['TotalDelay_s'] for r in accepted), 1.0) * 1.15
    svg.append(f'<rect x="{p1_l}" y="{p1_t}" width="{p1_w}" height="{p1_h}" fill="none" stroke="#8fa0b2"/>')
    for k in range(5):
        val = max_tot * k / 4.0
        y = p1_t + p1_h - (val / max_tot) * p1_h
        svg.append(f'<line x1="{p1_l}" y1="{y:.2f}" x2="{p1_l + p1_w}" y2="{y:.2f}" stroke="{grid}"/>')
        svg.append(f'<text x="{p1_l - 8}" y="{y + 4:.2f}" text-anchor="end" font-size="11.5" fill="{muted}">{val:.2f}</text>')

    n = len(accepted)
    slot = p1_w / max(n, 1)
    bar_w = max(4.0, slot * 0.68)
    for i, r in enumerate(accepted):
        bx = p1_l + i * slot + (slot - bar_w) / 2.0
        h_pub = (r['PublicationDelay_s'] / max_tot) * p1_h
        h_cmp = (r['CompletionDelay_s'] / max_tot) * p1_h
        y_pub = p1_t + p1_h - h_pub
        y_cmp = y_pub - h_cmp
        svg.append(f'<rect x="{bx:.2f}" y="{y_pub:.2f}" width="{bar_w:.2f}" height="{max(h_pub, 0.5):.2f}" fill="#337dc7"/>')
        svg.append(f'<rect x="{bx:.2f}" y="{y_cmp:.2f}" width="{bar_w:.2f}" height="{max(h_cmp, 0.5):.2f}" fill="#d9732e"/>')
        tx = bx + bar_w / 2.0
        svg.append(f'<text x="{tx:.2f}" y="{p1_t + p1_h + 15}" text-anchor="middle" font-size="9.5" fill="{muted}">{escape(r["StationID"])}</text>')

    mean_y = p1_t + p1_h - (summary['publication_delay_s']['mean'] / max_tot) * p1_h
    svg.append(f'<line x1="{p1_l}" y1="{mean_y:.2f}" x2="{p1_l + p1_w}" y2="{mean_y:.2f}" stroke="#1a4d8c" stroke-dasharray="6 4" stroke-width="1.4"/>')
    svg.append(f'<rect x="{p1_l + 8}" y="{p1_t + 8}" width="168" height="20" rx="3" fill="#ffffff" fill-opacity="0.92" stroke="#c8d6e5"/>')
    svg.append(f'<text x="{p1_l + 15}" y="{p1_t + 22}" font-size="11.5" font-weight="600" fill="#1a4d8c">Mean pub delay = {summary["publication_delay_s"]["mean"]:.2f} s</text>')
    svg.append(f'<text x="24" y="{p1_t + p1_h / 2:.2f}" text-anchor="middle" font-size="12.5" font-weight="600" transform="rotate(-90 24 {p1_t + p1_h / 2:.2f})">Latency (s)</text>')
    svg.append(f'<rect x="{p1_l + p1_w - 360}" y="{p1_t + 10}" width="12" height="12" fill="#337dc7"/>'
               f'<text x="{p1_l + p1_w - 342}" y="{p1_t + 20}" font-size="11.5">Trigger → Publication</text>'
               f'<rect x="{p1_l + p1_w - 190}" y="{p1_t + 10}" width="12" height="12" fill="#d9732e"/>'
               f'<text x="{p1_l + p1_w - 172}" y="{p1_t + 20}" font-size="11.5">Publication → Record</text>')

    # Panel 2: timeline of Temperature and RH
    p2_l, p2_t, p2_w, p2_h = 76, 424, 1040, 236
    svg.append(f'<text x="{p2_l}" y="408" font-size="15.5" font-weight="700">Mission Timeline (Span {summary["elapsed_span_s"]:.1f} s | '
               f'Temp {summary["temperature_C"]["mean"]:.1f} °C | RH {summary["humidity_pct"]["mean"]:.1f} %RH)</text>')
    svg.append(f'<rect x="{p2_l}" y="{p2_t}" width="{p2_w}" height="{p2_h}" fill="none" stroke="#8fa0b2"/>')
    t_vals = [r['ElapsedFromFirstTrigger_s'] for r in accepted]
    t_min, t_max = min(t_vals), max(max(t_vals), min(t_vals) + 1.0)
    temp_lo, temp_hi = summary['temperature_C']['min'] - 1.5, summary['temperature_C']['max'] + 1.5
    rh_lo, rh_hi = max(0.0, summary['humidity_pct']['min'] - 5.0), min(100.0, summary['humidity_pct']['max'] + 5.0)

    def tx_px(t):
        return p2_l + (t - t_min) / (t_max - t_min) * p2_w

    def temp_py(v):
        return p2_t + p2_h - (v - temp_lo) / max(temp_hi - temp_lo, 1e-6) * p2_h

    def rh_py(v):
        return p2_t + p2_h - (v - rh_lo) / max(rh_hi - rh_lo, 1e-6) * p2_h

    for k in range(5):
        frac = k / 4.0
        y = p2_t + p2_h - frac * p2_h
        svg.append(f'<line x1="{p2_l}" y1="{y:.2f}" x2="{p2_l + p2_w}" y2="{y:.2f}" stroke="{grid}"/>')
        svg.append(f'<text x="{p2_l - 8}" y="{y + 4:.2f}" text-anchor="end" font-size="11.5" fill="#c44d24">{temp_lo + frac * (temp_hi - temp_lo):.1f}</text>')
        svg.append(f'<text x="{p2_l + p2_w + 8}" y="{y + 4:.2f}" text-anchor="start" font-size="11.5" fill="#0a846e">{rh_lo + frac * (rh_hi - rh_lo):.1f}</text>')
    for k in range(6):
        tv = t_min + k * (t_max - t_min) / 5.0
        x = tx_px(tv)
        svg.append(f'<line x1="{x:.2f}" y1="{p2_t}" x2="{x:.2f}" y2="{p2_t + p2_h}" stroke="{grid}"/>')
        svg.append(f'<text x="{x:.2f}" y="{p2_t + p2_h + 18}" text-anchor="middle" font-size="11.5" fill="{muted}">{tv:.0f} s</text>')

    t_pts = ' '.join(f'{tx_px(r["ElapsedFromFirstTrigger_s"]):.2f},{temp_py(r["Temperature_C"]):.2f}' for r in accepted)
    rh_pts = ' '.join(f'{tx_px(r["ElapsedFromFirstTrigger_s"]):.2f},{rh_py(r["RH_pct"]):.2f}' for r in accepted)
    svg.append(f'<polyline points="{t_pts}" fill="none" stroke="#c44d24" stroke-width="2"/>')
    svg.append(f'<polyline points="{rh_pts}" fill="none" stroke="#0a846e" stroke-width="2" stroke-dasharray="6 3"/>')
    for r in accepted:
        x = tx_px(r['ElapsedFromFirstTrigger_s'])
        svg.append(f'<circle cx="{x:.2f}" cy="{temp_py(r["Temperature_C"]):.2f}" r="3.6" fill="#c44d24"/>')
        svg.append(f'<rect x="{x - 3.2:.2f}" y="{rh_py(r["RH_pct"]) - 3.2:.2f}" width="6.4" height="6.4" fill="#0a846e"/>')

    svg.append(f'<text x="24" y="{p2_t + p2_h / 2:.2f}" text-anchor="middle" font-size="12.5" font-weight="600" fill="#c44d24" transform="rotate(-90 24 {p2_t + p2_h / 2:.2f})">Temperature (°C)</text>')
    svg.append(f'<text x="{width - 20}" y="{p2_t + p2_h / 2:.2f}" text-anchor="middle" font-size="12.5" font-weight="600" fill="#0a846e" transform="rotate(90 {width - 20} {p2_t + p2_h / 2:.2f})">Relative Humidity (%RH)</text>')
    svg.append(f'<text x="{p2_l + p2_w / 2:.2f}" y="{p2_t + p2_h + 44}" text-anchor="middle" font-size="13" font-weight="600">Elapsed Time from First Trigger (s)</text>')
    svg.append('</svg>')
    return ''.join(svg), width, height


def find_browser(explicit=None):
    if explicit:
        return explicit
    candidates = [
        shutil.which('chrome'),
        shutil.which('google-chrome'),
        shutil.which('chromium'),
        shutil.which('msedge'),
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    return None


def rasterize_svg(browser, svg_text, width, height, png_path):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp).resolve()
        html = tmp_dir / 'figure.html'
        html.write_text('<!doctype html><meta charset="utf-8"><style>body{margin:0}svg{display:block}</style>' + svg_text, encoding='utf-8')
        subprocess.run(
            [browser, '--headless', '--disable-gpu', '--hide-scrollbars', '--no-first-run',
             '--disable-background-networking', f'--user-data-dir={tmp_dir / "profile"}',
             '--force-device-scale-factor=1', f'--window-size={width},{height}',
             f'--screenshot={png_path}', html.as_uri()],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
        )
        raw = Path(png_path).read_bytes()
        if raw[:8] != b'\x89PNG\r\n\x1a\n' or struct.unpack('>II', raw[16:24]) != (width, height):
            raise ValueError(f'Unexpected PNG output dimensions for {png_path}')


def write_summary_markdown(out_dir, analysis):
    s = analysis['summary']
    lines = [
        f'# Recorded Run Analysis Summary ({s["source_csv_name"]})',
        '',
        f'- **RunID**: `{", ".join(s["run_ids"])}`',
        f'- **RunPurpose**: `{", ".join(s["run_purposes"]) or "unspecified"}`',
        f'- **QC Result**: {s["accepted_rows"]} / {s["total_rows"]} accepted ({s["completion_rate_percent"]:.1f}%), {s["excluded_rows"]} excluded',
        f'- **Coordinate Mode**: `{s["coordinate_mode"]}` (metric = `{s["coordinates_are_metric"]}`)',
        f'- **Mission Span**: {s["elapsed_span_s"]:.2f} s across {s["segment_count"]} sampling segments',
        '',
        '## Key Metrics',
        '',
        '| Metric | Min | Median | Mean | Max | Std | Notes |',
        '|---|---:|---:|---:|---:|---:|---|',
        f'| Temperature (°C) | {s["temperature_C"]["min"]:.2f} | {s["temperature_C"]["median"]:.2f} | {s["temperature_C"]["mean"]:.2f} | {s["temperature_C"]["max"]:.2f} | {s["temperature_C"]["std"]:.3f} | {"Uniform" if s["temperature_C"]["is_uniform"] else "Varying"} |',
        f'| Relative Humidity (%RH) | {s["humidity_pct"]["min"]:.2f} | {s["humidity_pct"]["median"]:.2f} | {s["humidity_pct"]["mean"]:.2f} | {s["humidity_pct"]["max"]:.2f} | {s["humidity_pct"]["std"]:.3f} | {"Uniform" if s["humidity_pct"]["is_uniform"] else "Varying"} |',
        f'| Dew Point (°C, Magnus) | {s["dew_point_C"]["min"]:.2f} | {s["dew_point_C"]["median"]:.2f} | {s["dew_point_C"]["mean"]:.2f} | {s["dew_point_C"]["max"]:.2f} | {s["dew_point_C"]["std"]:.3f} | Derived |',
        f'| Thom Discomfort Index (°C) | {s["discomfort_index_C"]["min"]:.2f} | {s["discomfort_index_C"]["median"]:.2f} | {s["discomfort_index_C"]["mean"]:.2f} | {s["discomfort_index_C"]["max"]:.2f} | {s["discomfort_index_C"]["std"]:.3f} | Derived |',
        f'| Publication Delay (s) | {s["publication_delay_s"]["min"]:.3f} | {s["publication_delay_s"]["median"]:.3f} | {s["publication_delay_s"]["mean"]:.3f} | {s["publication_delay_s"]["max"]:.3f} | {s["publication_delay_s"]["std"]:.3f} | `Timestamp - Trigger_at` |',
        f'| Completion Delay (s) | {s["completion_delay_s"]["min"]:.3f} | {s["completion_delay_s"]["median"]:.3f} | {s["completion_delay_s"]["mean"]:.3f} | {s["completion_delay_s"]["max"]:.3f} | {s["completion_delay_s"]["std"]:.3f} | `Result_at - Timestamp` |',
        '',
        '## Spatial Support (Geometric Only)',
        '',
        f'- Unique points: {s["spatial_support"]["unique_points"]}',
        f'- Convex hull area: {s["spatial_support"]["hull_area"]:.3f} {s["spatial_support"]["area_unit"]} '
        f'({s["spatial_support"]["hull_to_bbox_percent"]:.1f}% of route bounding envelope)',
        f'- Adjacent station spacing: median {s["spatial_support"]["adjacent_step_median"]:.3f}, '
        f'range {s["spatial_support"]["adjacent_step_min"]:.3f}–{s["spatial_support"]["adjacent_step_max"]:.3f}',
        '',
        '## Limitations',
        '',
        *[f'- {item}' for item in s['limitations']],
        '',
    ]
    (out_dir / 'SUMMARY.md').write_text('\n'.join(lines), encoding='utf-8')


def export_analysis(csv_path, out_dir, layout_path=DEFAULT_LAYOUT, browser=None, render_png=True):
    out_dir = Path(out_dir)
    if out_dir.exists():
        raise FileExistsError(f'Output directory already exists: {out_dir}')
    analysis = analyze_csv(csv_path, layout_path=layout_path)
    out_dir.mkdir(parents=True, exist_ok=False)

    excl_fields = ['StationID', 'RunID', 'Status', 'Temperature_C', 'RH_pct', 'Timestamp', 'ExclusionReason']
    with (out_dir / 'excluded_rows.csv').open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=excl_fields)
        writer.writeheader()
        writer.writerows(analysis['excluded'])

    if not analysis['accepted']:
        raise ValueError('No valid accepted rows after QC; excluded_rows.csv written.')

    acc_fields = [
        'StationID', 'RunID', 'DetectionPoint', 'RouteLegIndex', 'ScheduledOffset_s',
        'Temperature_C', 'RH_pct', 'DewPoint_C', 'DiscomfortIndex_C',
        'Trigger_at', 'Timestamp', 'Result_at', 'ElapsedFromFirstTrigger_s',
        'PublicationDelay_s', 'CompletionDelay_s', 'TotalDelay_s',
        'RunPurpose', 'GroupID', 'RoomID', 'X_m', 'Y_m', 'SensorHeight_m',
        'PlotX', 'PlotY', 'CoordinateSource',
    ]
    with (out_dir / 'station_analysis.csv').open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=acc_fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(analysis['accepted'])

    seg_fields = ['RouteLegIndex', 'ValidStations', 'StationIDs', 'MeanTemp_C', 'MeanRH_pct', 'MeanPubDelay_s', 'MaxPubDelay_s']
    with (out_dir / 'segment_summary.csv').open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=seg_fields)
        writer.writeheader()
        writer.writerows(analysis['segments'])

    (out_dir / 'run_summary.json').write_text(
        json.dumps(analysis['summary'], ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
    )
    write_summary_markdown(out_dir, analysis)

    figs = {
        'temperature_map': render_spatial_svg(
            analysis['accepted'], 'Temperature_C', 'Temperature (°C)', '°C',
            analysis['layout'], analysis['coord_meta'], analysis['support'],
            [(132, 185, 243), (51, 140, 237), (27, 100, 190), (14, 61, 126)], 1.0, (-math.inf, math.inf),
        ),
        'humidity_map': render_spatial_svg(
            analysis['accepted'], 'RH_pct', 'Relative Humidity (%RH)', '%RH',
            analysis['layout'], analysis['coord_meta'], analysis['support'],
            [(186, 232, 222), (78, 182, 162), (16, 130, 109), (9, 77, 65)], 5.0, (0.0, 100.0),
        ),
        'thermal_indices_map': render_thermal_indices_svg(
            analysis['accepted'], analysis['layout'], analysis['coord_meta'], analysis['support'],
        ),
        'sampling_qc_latency': render_qc_latency_svg(
            analysis['accepted'], analysis['excluded'], analysis['summary'],
        ),
    }
    chosen_browser = find_browser(browser) if render_png else None
    rendered_pngs = []
    for stem, (svg_text, w, h) in figs.items():
        (out_dir / f'{stem}.svg').write_text(svg_text, encoding='utf-8')
        if chosen_browser:
            png_path = out_dir / f'{stem}.png'
            rasterize_svg(chosen_browser, svg_text, w, h, png_path)
            rendered_pngs.append(png_path.name)

    return {'summary': analysis['summary'], 'rendered_pngs': rendered_pngs}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path, help='Recorded station CSV file')
    parser.add_argument('--output', type=Path, required=True, help='New output directory')
    parser.add_argument('--layout', type=Path, default=DEFAULT_LAYOUT, help='Route layout JSON for schematic coordinates')
    parser.add_argument('--browser', help='Optional Chrome/Edge path for PNG rendering')
    parser.add_argument('--no-png', action='store_true', help='Skip PNG rasterization and write SVG only')
    args = parser.parse_args(argv)
    result = export_analysis(args.csv, args.output, layout_path=args.layout, browser=args.browser, render_png=not args.no_png)
    print(json.dumps({'output': str(args.output), 'accepted_rows': result['summary']['accepted_rows'],
                      'excluded_rows': result['summary']['excluded_rows'],
                      'coordinate_mode': result['summary']['coordinate_mode'],
                      'pngs': result['rendered_pngs']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
