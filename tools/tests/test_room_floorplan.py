"""Geometry/identity fixtures only; no coordinates here are surveyed room data."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import room_floorplan as floor
from station_calibration import template as calibration_template


class FloorplanTests(unittest.TestCase):
    def setUp(self):
        self.layout = floor.load_layout()
        self.calibration = calibration_template(self.layout)
        self.calibration.update(room_id='UNIT_TEST_ROOM', group_id='UNIT_TEST_GROUP', calibration_id='UNIT_TEST_CAL',
                                position_tolerance_m=.05, tolerance_basis='UNIT_TEST ONLY')
        self.calibration['coordinate_system'].update(origin='UNIT_TEST origin', x_axis='east', y_axis='north')
        for i, station in enumerate(self.calibration['stations']):
            x, y = (i%6)/4, (i//6)/4
            station.update(x_m=x, y_m=y, sensor_height_m=.1, evidence_ref='UNIT_TEST only')
        self.doc = floor.template(self.calibration, self.layout)
        self.doc.update(floorplan_id='UNIT_TEST_FLOORPLAN', input_unit='cm',
                        survey_ref='UNIT_TEST ONLY', reference_tolerance_m=.05,
                        tolerance_basis='UNIT_TEST ONLY',
                        wall_boundary=[[-100,-100],[300,-100],[300,300],[-100,300]],
                        reachable_boundary=[[0,0],[200,0],[200,200],[0,200]],
                        reference_points=[{'station_id':sid, 'xy':xy, 'evidence_ref':'UNIT_TEST only'} for sid,xy in
                                          [('S01',[0,0]),('S02',[25,0]),('S07',[0,25])]])

    def checked(self):
        return floor.validate_floorplan(self.doc, self.calibration, self.layout)

    def test_centimetres_normalize_into_station_metres_without_coverage_claim(self):
        result = self.checked()
        self.assertEqual(result['wall_boundary_m'], [[-1,-1],[3,-1],[3,3],[-1,3]])
        self.assertEqual(result['reachable_area_m2'], 4)
        self.assertEqual(result['room_area_m2'], 16)
        self.assertEqual(result['surveyed_station_count'], 34)
        self.assertEqual([row['error_m'] for row in result['reference_checks']], [0,0,0])
        self.assertFalse(result['interpolation_or_coverage_evaluated'])
        self.assertEqual(self.doc['wall_boundary'][0], [-100,-100])

    def test_mismatched_room_calibration_and_axes_rejected(self):
        for section, key in [('calibration','room_id'),('calibration','calibration_id'),
                             ('coordinate_system','origin'),('coordinate_system','y_axis')]:
            with self.subTest(key=key):
                previous = self.doc[section][key]
                self.doc[section][key] = 'different'
                with self.assertRaisesRegex(ValueError, 'do not match'):
                    self.checked()
                self.doc[section][key] = previous

    def test_floorplan_cannot_use_trace_or_test_fixture_as_survey(self):
        self.doc['evidence_class'] = 'SOFTWARE_FIXTURE'
        with self.assertRaisesRegex(ValueError, 'field-survey'):
            self.checked()
        self.doc['evidence_class'] = 'FIELD_SURVEY'
        self.doc['input_unit'] = 'trace'
        with self.assertRaisesRegex(ValueError, 'm or cm'):
            self.checked()

    def test_anchor_checks_scale_axis_sign_and_accept_exact_tolerance(self):
        self.doc['reference_points'][1]['xy'] = [30,0]
        self.assertEqual(self.checked()['reference_checks'][1]['error_m'], 0.05)
        for wrong in ([30.01,0],[-25,0],[.25,0]):
            self.doc['reference_points'][1]['xy'] = wrong
            with self.assertRaisesRegex(ValueError, 'exceeds reference tolerance'):
                self.checked()

    def test_collinear_or_duplicate_anchor_rejected(self):
        self.doc['reference_points'][-1] = {'station_id':'S03', 'xy':[50,0], 'evidence_ref':'UNIT_TEST'}
        with self.assertRaisesRegex(ValueError, 'non-collinear'):
            self.checked()
        self.doc['reference_points'][-1] = self.doc['reference_points'][0]
        with self.assertRaisesRegex(ValueError, 'duplicated'):
            self.checked()

    def require_separating_reference(self, coords, wrong_axes):
        self.doc['reachable_boundary'] = [[0, 0], [230, 0], [230, 210], [0, 210]]
        for station, (x, y) in zip(self.calibration['stations'], coords):
            station.update(x_m=x, y_m=y)
        self.doc['calibration_sha256'] = floor.template(self.calibration, self.layout)['calibration_sha256']

        def references(points):
            return [{'station_id': f'S{i:02d}', 'xy': [100*x, 100*y], 'evidence_ref': 'UNIT_TEST'}
                    for i, (x, y) in enumerate(points, 1)]

        for description, points in [('declared axes', coords), ('wrong axes', list(map(wrong_axes, coords)))]:
            with self.subTest(reference_orientation=description):
                self.doc['reference_points'] = references(points)
                with self.assertRaisesRegex(ValueError, 'ambiguous axis orientation'):
                    self.checked()
        self.doc['reference_points'] = references(coords) + [
            {'station_id': 'S09', 'xy': [50, 25], 'evidence_ref': 'UNIT_TEST independent reference'},
        ]
        self.assertEqual(len(self.checked()['reference_checks']), 4)

    def test_noncollinear_references_near_diagonal_cannot_certify_swapped_axes(self):
        self.require_separating_reference([(0, 0), (1, 1.001), (2, 2)], lambda xy: xy[::-1])

    def test_noncollinear_references_near_y_axis_cannot_certify_x_direction(self):
        self.require_separating_reference([(0, 0), (.001, 1), (0, 2)], lambda xy: (-xy[0], xy[1]))

    def test_crossing_polygon_and_vertex_duplication_rejected(self):
        for edges, reason in [([[0,0],[200,200],[200,0],[0,200]], 'self-intersecting'),
                              ([[0,0],[200,0],[0,200],[0,0]], 'duplicate vertex'),
                              ([[0,0],[200,0],[100,0],[0,100]], 'overlapping')]:
            with self.subTest(reason=reason):
                self.doc['reachable_boundary'] = edges
                with self.assertRaisesRegex(ValueError, reason):
                    self.checked()

    def test_reachable_edge_must_not_cross_a_wall_notch(self):
        self.doc.update(wall_boundary=[[0,0],[500,0],[500,500],[400,500],[400,100],[100,100],[100,500],[0,500]],
                        reachable_boundary=[[50,200],[450,200],[450,300],[50,300]])
        with self.assertRaisesRegex(ValueError, 'not contained'):
            self.checked()

    def test_missing_or_outside_station_is_not_silently_clipped(self):
        bad = copy.deepcopy(self.calibration)
        bad['stations'][15]['x_m'] = 8
        self.doc['calibration_sha256'] = floor.template(bad, self.layout)['calibration_sha256']
        with self.assertRaisesRegex(ValueError, r'outside reachable probe area: S16'):
            floor.validate_floorplan(self.doc, bad, self.layout)
        bad['stations'][15]['x_m'] = None
        with self.assertRaisesRegex(ValueError, 'finite measured number'):
            floor.validate_floorplan(self.doc, bad, self.layout)

    def test_same_calibration_id_cannot_hide_changed_survey_content(self):
        bad = copy.deepcopy(self.calibration)
        bad['stations'][15]['evidence_ref'] = 'A different revision with the same calibration ID'
        with self.assertRaisesRegex(ValueError, 'fingerprint differs'):
            floor.validate_floorplan(self.doc, bad, self.layout)
        reordered = copy.deepcopy(self.calibration)
        reordered['stations'].reverse()
        result = floor.validate_floorplan(self.doc, reordered, self.layout)
        self.assertEqual(result['station_ids'][:3], ['S01','S02','S03'])

    def test_browser_number_spellings_do_not_change_the_calibration_fingerprint(self):
        source = copy.deepcopy(self.calibration)
        source['stations'][0].update(x_m=-0.0, y_m=0.0)
        source['stations'][4]['x_m'] = 1.0
        survey = floor.template(source, self.layout)
        self.doc['calibration_sha256'] = survey['calibration_sha256']
        source['stations'][0].update(x_m=0, y_m=0)
        source['stations'][4]['x_m'] = 1
        self.assertEqual(floor.validate_floorplan(self.doc, source, self.layout)['calibration_sha256'],
                         survey['calibration_sha256'])

    def test_route_normalizes_without_closing_or_crossing_the_reachable_notch(self):
        self.doc['reachable_boundary'] = [[0,0],[300,0],[300,300],[200,300],[200,150],
                                          [150,150],[150,300],[0,300]]
        route = self.doc['surveyed_route'] = {'vertices': [[100,250],[100,100],[250,100],[250,250]],
                                             'evidence_ref': 'UNIT_TEST route'}
        result = self.checked()
        self.assertEqual(result['route_xy_m'], [[1,2.5],[1,1],[2.5,1],[2.5,2.5]])
        self.assertEqual(result['route_evidence_ref'], 'UNIT_TEST route')
        route['vertices'] = [[100,250],[250,250]]
        with self.assertRaisesRegex(ValueError, 'leaves the reachable'):
            self.checked()
        route['vertices'] = [[100,100],[100,100]]
        with self.assertRaisesRegex(ValueError, 'repeated consecutive'):
            self.checked()

    def test_cli_normalizes_to_a_new_file_without_overwriting_inputs_or_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, calibration, output = (root/name for name in ('floorplan.json','calibration.json','preflight.json'))
            source.write_text(json.dumps(self.doc), encoding='utf-8')
            calibration.write_text(json.dumps(self.calibration), encoding='utf-8')
            before = (source.read_bytes(), calibration.read_bytes())
            cmd = [sys.executable, '-I', '-B', floor.__file__, '--check', str(source), '--calibration',
                   str(calibration), '--output', str(output)]
            subprocess.run(cmd, check=True, capture_output=True)
            saved = output.read_bytes()
            self.assertEqual(json.loads(saved)['evidence_class'], 'FIELD_SURVEY_PREFLIGHT')
            result = subprocess.run(cmd, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((source.read_bytes(), calibration.read_bytes()), before)
            self.assertEqual(output.read_bytes(), saved)

    def test_fixture_transform_preserves_distances_orientation_and_unit_label(self):
        replay = Path(__file__).resolve().parents[2]/'docs/examples/timed-acquisition'
        evidence = floor.fixture_preflight(replay, self.layout)
        self.assertEqual((evidence['evidence_class'], evidence['unit']), ('SOFTWARE_FIXTURE', 'fixture_units_not_metres'))
        coords = evidence['station_xy_fixture_units']
        self.assertEqual(len(coords), 34)
        self.assertEqual(coords['S02'], (0,0))
        self.assertAlmostEqual(coords['S01'][1], 2.27)
        self.assertAlmostEqual(coords['S03'][0], 2.32)
        self.assertFalse(evidence['interpolation_or_coverage_evaluated'])
        self.assertEqual(evidence['wall_boundary_fixture_units'][0], [-1,-1])
        self.assertEqual(evidence['reachable_boundary_fixture_units'][0], [-.5,-.5])
        self.assertNotIn('wall_boundary_m', evidence)


if __name__ == '__main__':
    unittest.main()
