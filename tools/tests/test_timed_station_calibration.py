import copy
import unittest

from timed_station_calibration import load_layout, template, validate


class TimedCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.layout = load_layout()
        self.fixture = template(self.layout)
        self.fixture.update(calibration_id='SOFTWARE_FIXTURE_CALIBRATION',
                            group_id='SOFTWARE_FIXTURE_GROUP', room_id='SOFTWARE_FIXTURE_ROOM',
                            position_tolerance_m=.1, tolerance_basis='SOFTWARE_FIXTURE only')
        self.fixture['coordinate_system'].update(origin='reference', x_axis='test east', y_axis='test north')
        for i, point in enumerate(self.fixture['stations']):
            point.update(x_m=i, y_m=i / 10, sensor_height_m=.1, evidence_ref='SOFTWARE_FIXTURE')

    def test_template_keeps_physical_coordinates_empty(self):
        with self.assertRaisesRegex(ValueError, 'calibration_id'):
            validate(template(self.layout), self.layout)
        self.assertTrue(all(p['x_m'] is None for p in template(self.layout)['stations']))

    def test_links_positions_by_id_and_produces_route_order(self):
        self.fixture['stations'].reverse()
        verified = validate(self.fixture, self.layout)
        self.assertEqual([p['id'] for p in verified], [p['id'] for p in self.layout['stations']])
        self.assertEqual(verified[6]['x_m'], 6)

    def test_rejects_wrong_layout_duplicate_wrong_turn_and_missing_coordinate(self):
        cases = (('layout', lambda f: f.update(layout_id='other')),
                 ('duplicate', lambda f: f['stations'][1].update(id='S01')),
                 ('route order', lambda f: f['stations'][2].update(expected_turn_index=4)),
                 ('finite measured number', lambda f: f['stations'][0].update(x_m=None)))
        for expected, change in cases:
            with self.subTest(expected=expected):
                fixture = copy.deepcopy(self.fixture)
                change(fixture)
                with self.assertRaisesRegex(ValueError, expected):
                    validate(fixture, self.layout)
