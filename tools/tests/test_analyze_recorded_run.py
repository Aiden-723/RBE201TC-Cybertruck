import json
from pathlib import Path
import tempfile
import unittest

import analyze_recorded_run as mod


class AnalyzeRecordedRunTests(unittest.TestCase):
    def _write_uniform_34(self, path: Path):
        lines = [
            'StationID,Temperature_C,RH_pct,Timestamp,RunID,DetectionPoint,Trigger_at,Result_at,Status,RunPurpose,GroupID,RoomID,X_m,Y_m,SensorHeight_m'
        ]
        for i in range(1, 35):
            sec = i * 6
            mm, ss = divmod(sec, 60)
            lines.append(
                f'S{i:02d},16.2,43,2026-12-11T10:{mm:02d}:{ss + 1:02d}.500000+08:00,'
                f'SOFTWARE_FIXTURE_34,{i},2026-12-11T02:{mm:02d}:{ss:02d}.000+00:00,'
                f'2026-12-11T10:{mm:02d}:{ss + 1:02d}.550+08:00,success,bench_diagnostic,,,,,'
            )
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def test_uniform_34_station_schematic_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / 'fixture_34.csv'
            out_dir = root / 'out'
            self._write_uniform_34(csv_path)
            before = csv_path.read_bytes()

            res = mod.export_analysis(csv_path, out_dir, render_png=False)
            self.assertEqual(csv_path.read_bytes(), before)
            s = res['summary']
            self.assertEqual(s['accepted_rows'], 34)
            self.assertEqual(s['excluded_rows'], 0)
            self.assertEqual(s['coordinate_mode'], 'schematic_route_layout')
            self.assertFalse(s['coordinates_are_metric'])
            self.assertTrue(s['temperature_C']['is_uniform'])
            self.assertAlmostEqual(s['temperature_C']['mean'], 16.2, places=6)
            self.assertAlmostEqual(s['humidity_pct']['mean'], 43.0, places=6)
            self.assertAlmostEqual(s['dew_point_C']['mean'], 3.602342, places=4)
            self.assertAlmostEqual(s['discomfort_index_C']['mean'], 15.6670, places=3)
            self.assertAlmostEqual(s['publication_delay_s']['mean'], 1.5, places=6)
            self.assertAlmostEqual(s['completion_delay_s']['mean'], 0.05, places=6)
            self.assertEqual(s['segment_count'], 9)
            self.assertGreater(s['spatial_support']['hull_area'], 0)

            for name in (
                'station_analysis.csv', 'segment_summary.csv', 'excluded_rows.csv',
                'run_summary.json', 'SUMMARY.md',
                'temperature_map.svg', 'humidity_map.svg',
                'thermal_indices_map.svg', 'sampling_qc_latency.svg',
            ):
                self.assertTrue((out_dir / name).is_file(), f'Missing {name}')

            saved = json.loads((out_dir / 'run_summary.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['accepted_rows'], 34)

    def test_metric_csv_and_qc_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / 'metric.csv'
            out_dir = root / 'out'
            csv_path.write_text('\n'.join([
                'StationID,Temperature_C,RH_pct,Timestamp,RunID,DetectionPoint,Trigger_at,Result_at,Status,RunPurpose,GroupID,RoomID,X_m,Y_m,SensorHeight_m',
                'M01,21.0,48.0,2026-12-11T10:00:02.000+08:00,FIXTURE_M,1,2026-12-11T02:00:01.000Z,2026-12-11T10:00:02.050+08:00,success,room_moving,G27,R1,0,0,0.15',
                'M02,22.0,46.0,2026-12-11T10:00:06.000+08:00,FIXTURE_M,2,2026-12-11T02:00:05.000Z,2026-12-11T10:00:06.050+08:00,success,room_moving,G27,R1,4,0,0.15',
                'M03,23.0,44.0,2026-12-11T10:00:10.000+08:00,FIXTURE_M,3,2026-12-11T02:00:09.000Z,2026-12-11T10:00:10.050+08:00,success,room_moving,G27,R1,4,2,0.15',
                'M04,21.5,47.0,2026-12-11T10:00:14.000+08:00,FIXTURE_M,4,2026-12-11T02:00:13.000Z,2026-12-11T10:00:14.050+08:00,success,room_moving,G27,R1,0,2,0.15',
                'M05,,,2026-12-11T10:00:18.000+08:00,FIXTURE_M,5,2026-12-11T02:00:17.000Z,2026-12-11T10:00:18.050+08:00,timeout,room_moving,G27,R1,1,1,0.15',
                'M06,999,50,2026-12-11T10:00:22.000+08:00,FIXTURE_M,6,2026-12-11T02:00:21.000Z,2026-12-11T10:00:22.050+08:00,success,room_moving,G27,R1,2,1,0.15',
            ]) + '\n', encoding='utf-8')

            res = mod.export_analysis(csv_path, out_dir, render_png=False)
            s = res['summary']
            self.assertEqual(s['accepted_rows'], 4)
            self.assertEqual(s['excluded_rows'], 2)
            self.assertTrue(s['coordinates_are_metric'])
            self.assertEqual(s['coordinate_mode'], 'metric_csv_coordinates')
            self.assertAlmostEqual(s['spatial_support']['hull_area'], 8.0, places=6)

    def test_refuses_existing_output_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / 'fixture_34.csv'
            out_dir = root / 'out'
            out_dir.mkdir()
            self._write_uniform_34(csv_path)
            with self.assertRaises(FileExistsError):
                mod.export_analysis(csv_path, out_dir, render_png=False)


if __name__ == '__main__':
    unittest.main()
