import json
import unittest
from xml.etree import ElementTree as ET

from render_timed_previews import EXAMPLES, LAYOUT, METRICS, geometry, preview


class PreviewFrameTests(unittest.TestCase):
    def test_all_route_vertices_have_clearance_in_each_rendered_panel(self):
        layout = json.loads(LAYOUT.read_bytes())
        report = json.loads((EXAMPLES / 'replay-report.json').read_bytes())
        runs = {s: json.loads((EXAMPLES / report[s]['manifest']).read_bytes())['timed_capture']['points']
                for s in ('normal', 'interrupted')}
        for metric in METRICS:
            with self.subTest(metric=metric):
                svg, _, _ = preview(layout, runs, metric)
                root = ET.fromstring(svg)
                frames = root.findall(".//{*}rect[@class='frame']")
                routes = root.findall(".//{*}polyline[@class='route']")
                self.assertEqual((len(frames), len(routes)), (2, 2))
                for frame, route in zip(frames, routes):
                    l, t, w, h = (float(frame.attrib[k]) for k in ('x', 'y', 'width', 'height'))
                    points = route.attrib['points'].split()
                    self.assertEqual(len(points), len(layout['traced_route']['vertices']))
                    for point in points:
                        x, y = map(float, point.split(','))
                        self.assertGreater(min(x-l, l+w-x, y-t, t+h-y), 8)

    def test_frame_uses_both_station_and_route_extrema(self):
        layout = {'stations': [{'id':'A', 'trace_x':0, 'trace_y':0},
                               {'id':'B', 'trace_x':2000, 'trace_y':-2000}],
                  'traced_route': {'vertices':[{'trace_x':-350, 'trace_y':700}]}}
        route, stations, (xmin, xmax, ymin, ymax) = geometry(layout)
        for x, y in [*route, *stations.values()]:
            self.assertTrue(xmin < x < xmax and ymin < y < ymax)
