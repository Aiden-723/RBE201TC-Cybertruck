"""Render the two documentation PNGs from sealed SOFTWARE_FIXTURE replays."""
import argparse
from html import escape
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / 'docs/examples/timed-acquisition'
LAYOUT = ROOT / 'frontend/route-layout.json'
METRICS = {'temperature': ('Temperature', 'temperature_c', '°C', '#c4571a'),
           'humidity': ('Relative humidity', 'humidity_pct', '%RH', '#00846e')}


def geometry(layout):
    stations = layout['stations']
    x0 = min(p['trace_x'] for p in stations)
    y0 = max(p['trace_y'] for p in stations)

    def xy(p):
        return (p['trace_x'] - x0) / 100, (y0 - p['trace_y']) / 100

    route = list(map(xy, layout['traced_route']['vertices']))
    sites = {p['id']: xy(p) for p in stations}

    def limits(values):
        low, high = min(values), max(values)
        pad = max(0.5, (high - low) * .04)
        return math.floor(low - pad), math.ceil(high + pad)

    xs, ys = zip(*route, *sites.values())
    return route, sites, (*limits(xs), *limits(ys))


def preview(layout, runs, metric):
    title, field, unit, accent = METRICS[metric]
    route, sites, (xmin, xmax, ymin, ymax) = geometry(layout)
    scale = min(1050 / (xmax - xmin), 480 / (ymax - ymin))
    w, h = scale * (xmax - xmin), scale * (ymax - ymin)
    width, height = 1200, math.ceil(310 + 2 * h)
    left = (width - w) / 2
    ink, muted, grid = '#18334a', '#52687a', '#dbe4ec'
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'font-family="Arial, sans-serif" fill="{ink}"><rect width="100%" height="100%" fill="white"/>']

    def text(x, y, value, size=14, anchor='start', color=ink, bold=False):
        svg.append(f'<text x="{x:.2f}" y="{y:.2f}" text-anchor="{anchor}" fill="{color}" '
                   f'font-size="{size}" font-weight="{700 if bold else 400}">{escape(str(value))}</text>')

    def line(x1, y1, x2, y2, color=grid):
        svg.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{color}"/>')

    text(left, 45, f'{title} on the {len(sites)}-point route', 30, bold=True)
    text(left, 73, f'SOFTWARE_FIXTURE   |   {layout["layout_id"]}   |   Simulated DHT readings; coordinates are not metres.', color=muted)
    for i, (name, points) in enumerate(runs.items()):
        top = 145 + i * (h + 95)
        recorded = {p['station_id']: p for p in points}
        values = [p[field] for p in points if p['status'] == 'success']
        reading = ', '.join(f'{v:g}' for v in sorted(set(values))) + ' ' + unit if values else 'none'
        text(left, top - 18, f'{name}   |   {len(values)} valid   ·   {len(recorded)-len(values)} failed   ·   '
             f'{len(sites)-len(recorded)} missed   |   valid reading: {reading}', 18, bold=True)

        def pixel(x, y):
            return left + (x - xmin) * scale, top + (ymax - y) * scale

        for tick in range(2 * math.ceil(xmin / 2), xmax + 1, 2):
            x, _ = pixel(tick, ymin)
            line(x, top, x, top + h)
            text(x, top + h + 20, tick, 13, 'middle', muted)
        for tick in range(2 * math.ceil(ymin / 2), ymax + 1, 2):
            _, y = pixel(xmin, tick)
            line(left, y, left + w, y)
            text(left - 11, y + 4, tick, 13, 'end', muted)
        text(left - 10, top - 3, 'Y', 13, 'end', muted)
        text(left + w, top + h + 40, 'X, Y in fixture units', 13, 'end', muted)
        svg.append(f'<rect class="frame" x="{left:.2f}" y="{top:.2f}" width="{w:.2f}" height="{h:.2f}" fill="none" stroke="#9cabb7"/>')
        vertices = ' '.join('%.2f,%.2f' % pixel(*p) for p in route)
        svg.append(f'<polyline class="route" points="{vertices}" fill="none" stroke="{muted}" '
                   'stroke-width="2" stroke-linecap="round" stroke-dasharray="1 4"/>')
        for sid, pos in sites.items():
            x, y = pixel(*pos)
            status = recorded[sid]['status'] if sid in recorded else 'missed'
            if status == 'success':
                svg.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="5.5" fill="{accent}" stroke="white" stroke-width="1.5"/>')
            elif status == 'missed':
                svg.append(f'<path d="M{x-4},{y-4} l8,8 m0,-8 l-8,8" stroke="#788693" stroke-width="2"/>')
            else:
                svg.append(f'<path d="M{x},{y-6} l6,11 h-12 Z" stroke="#a24a10" fill="white" stroke-width="2"/>')
            if name == 'interrupted' and sid in recorded:
                text(x + 10, y + 4, sid, 13)
    text(left, height - 18, 'Dotted line: schematic route     ●  Valid sample     △  Timeout or cancellation     ×  Missed station', color=muted)
    return ''.join(svg) + '</svg>', width, height


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', help='Path to a local Chrome or Chromium executable')
    parser.add_argument('--output', type=Path, default=EXAMPLES, help='Directory for both PNGs')
    args = parser.parse_args()
    browser = args.browser or next((p for name in ('chromium', 'google-chrome', 'chrome') if (p := shutil.which(name))), None)
    if not browser:
        parser.error('Specify your installed Chrome/Chromium executable with --browser')
    layout = json.loads(LAYOUT.read_bytes())
    report = json.loads((EXAMPLES / 'replay-report.json').read_bytes())
    runs = {}
    for name in ('normal', 'interrupted'):
        entry = report[name]
        manifest = json.loads((EXAMPLES / entry['manifest']).read_bytes())
        if (report['evidence_class'] != 'SOFTWARE_FIXTURE' or entry['layout_id'] != layout['layout_id'] or
                manifest['RoomID'] != 'SOFTWARE_FIXTURE_ROOM' or manifest['RunID'] != entry['run_id']):
            raise ValueError('Preview requires the matching software fixture and route')
        runs[name] = manifest['timed_capture']['points']
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        temp = Path(tmp).resolve()
        for metric in METRICS:
            svg, width, height = preview(layout, runs, metric)
            page = temp / f'{metric}.html'
            page.write_text('<!doctype html><meta charset="utf-8"><style>body{margin:0}svg{display:block}</style>' + svg, encoding='utf-8')
            png = temp / f'{metric}-software-fixture.png'
            subprocess.run([browser, '--headless', '--disable-gpu', '--hide-scrollbars', '--no-first-run',
                            '--disable-background-networking', f'--user-data-dir={temp / "profile"}',
                            '--force-device-scale-factor=1', f'--window-size={width},{height}',
                            f'--screenshot={png}', page.as_uri()], check=True, timeout=60)
            raw = png.read_bytes()
            if raw[:8] != b'\x89PNG\r\n\x1a\n' or struct.unpack('>II', raw[16:24]) != (width, height):
                raise ValueError('Unexpected screenshot size')
            (args.output / png.name).write_bytes(raw)


if __name__ == '__main__':
    main()
