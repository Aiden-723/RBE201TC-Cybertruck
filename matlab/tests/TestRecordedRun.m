classdef TestRecordedRun < matlab.unittest.TestCase
    % Offline tests for analyze_recorded_run using isolated SOFTWARE_FIXTURE CSVs.

    properties (Access = private)
        Temp
        Output
    end

    methods (TestMethodSetup)
        function isolateRun(testCase)
            here = fileparts(mfilename('fullpath'));
            testCase.applyFixture(matlab.unittest.fixtures.PathFixture(fileparts(here)));
            temp = testCase.applyFixture(matlab.unittest.fixtures.TemporaryFolderFixture);
            testCase.Temp = string(temp.Folder);
            testCase.Output = fullfile(testCase.Temp, 'analysis_out');
        end
    end

    methods (Test)
        function uniform34StationRunMapsToSchematicRoute(testCase)
            csvPath = testCase.writeUniform34Fixture();
            before = fileread(csvPath);

            result = analyze_recorded_run(csvPath, testCase.Output);

            testCase.verifyEqual(fileread(csvPath), before);
            testCase.verifyEqual(result.accepted_count, 34);
            testCase.verifyEqual(result.excluded_count, 0);
            testCase.verifyEqual(result.coordinate_mode, "schematic_route_layout");
            testCase.verifyFalse(result.coordinates_are_metric);

            summary = jsondecode(fileread(fullfile(testCase.Output, 'run_summary.json')));
            testCase.verifyEqual(summary.accepted_rows, 34);
            testCase.verifyEqual(summary.excluded_rows, 0);
            testCase.verifyTrue(summary.temperature_C.is_uniform);
            testCase.verifyTrue(summary.humidity_pct.is_uniform);
            testCase.verifyEqual(summary.temperature_C.mean, 16.2, 'AbsTol', 1e-12);
            testCase.verifyEqual(summary.humidity_pct.mean, 43.0, 'AbsTol', 1e-12);
            % Magnus dew point for 16.2 C, 43% RH is ~3.6023 C; Thom DI is ~15.6670 C
            expectedDew = (243.04 * (log(0.43) + 17.625 * 16.2 / (243.04 + 16.2))) / ...
                (17.625 - (log(0.43) + 17.625 * 16.2 / (243.04 + 16.2)));
            expectedDI = 16.2 - 0.55 * (1 - 0.43) * (16.2 - 14.5);
            testCase.verifyEqual(summary.dew_point_C.mean, expectedDew, 'AbsTol', 1e-6);
            testCase.verifyEqual(summary.discomfort_index_C.mean, expectedDI, 'AbsTol', 1e-6);
            testCase.verifyGreaterThan(summary.spatial_support.hull_area, 0);
            testCase.verifyEqual(summary.segment_count, 9);

            for stem = ["temperature_map", "humidity_map", "thermal_indices_map", "sampling_qc_latency"]
                pngPath = fullfile(testCase.Output, stem + ".png");
                figPath = fullfile(testCase.Output, stem + ".fig");
                testCase.verifyTrue(isfile(pngPath));
                testCase.verifyTrue(isfile(figPath));
                img = imread(pngPath);
                testCase.verifyGreaterThan(nnz(any(img ~= img(1,1,:), 3)), 500);
            end
        end

        function varyingReadingsAndExclusionsUseInterpolation(testCase)
            csvPath = fullfile(testCase.Temp, 'varying_fixture.csv');
            lines = [ ...
                "StationID,Temperature_C,RH_pct,Timestamp,RunID,DetectionPoint,Trigger_at,Result_at,Status,RunPurpose,GroupID,RoomID,X_m,Y_m,SensorHeight_m"; ...
                "S01,20.0,50.0,2026-12-11T10:00:02.500000+08:00,FIXTURE_RUN,1,2026-12-11T02:00:01.000+00:00,2026-12-11T10:00:02.550+08:00,success,bench_diagnostic,,,,,"; ...
                "S03,22.0,55.0,2026-12-11T10:00:12.000000+08:00,FIXTURE_RUN,2,2026-12-11T02:00:10.000+00:00,2026-12-11T10:00:12.040+08:00,success,bench_diagnostic,,,,,"; ...
                "S07,24.0,45.0,2026-12-11T10:00:22.000000+08:00,FIXTURE_RUN,3,2026-12-11T02:00:20.000+00:00,2026-12-11T10:00:22.060+08:00,success,bench_diagnostic,,,,,"; ...
                "S15,21.5,52.0,2026-12-11T10:00:32.000000+08:00,FIXTURE_RUN,4,2026-12-11T02:00:30.000+00:00,2026-12-11T10:00:32.080+08:00,success,bench_diagnostic,,,,,"; ...
                "S16,,,2026-12-11T10:00:42.000000+08:00,FIXTURE_RUN,5,2026-12-11T02:00:40.000+00:00,2026-12-11T10:00:42.080+08:00,timeout,bench_diagnostic,,,,,"; ...
                "S17,999,50,2026-12-11T10:00:52.000000+08:00,FIXTURE_RUN,6,2026-12-11T02:00:50.000+00:00,2026-12-11T10:00:52.080+08:00,success,bench_diagnostic,,,,,"];
            testCase.writeLines(csvPath, lines);

            result = analyze_recorded_run(csvPath, testCase.Output);

            testCase.verifyEqual(result.accepted_count, 4);
            testCase.verifyEqual(result.excluded_count, 2);
            testCase.verifyEqual(result.excluded_rows.ExclusionReason, ...
                ["non_success_status"; "invalid_sensor_value"]);
            testCase.verifyEqual(result.station_analysis.PublicationDelay_s(1), 1.5, 'AbsTol', 1e-6);
            testCase.verifyEqual(result.station_analysis.CompletionDelay_s(1), 0.05, 'AbsTol', 1e-6);
            testCase.verifyFalse(result.summary.temperature_C.is_uniform);
        end

        function metricCoordinatesInCsvAreUsedDirectly(testCase)
            csvPath = fullfile(testCase.Temp, 'metric_fixture.csv');
            lines = [ ...
                "StationID,Temperature_C,RH_pct,Timestamp,RunID,DetectionPoint,Trigger_at,Result_at,Status,RunPurpose,GroupID,RoomID,X_m,Y_m,SensorHeight_m"; ...
                "M01,21.0,48.0,2026-12-11T10:00:02.000+08:00,FIXTURE_METRIC,1,2026-12-11T02:00:01.000Z,2026-12-11T10:00:02.050+08:00,success,room_moving,G27,R1,0.0,0.0,0.15"; ...
                "M02,22.0,46.0,2026-12-11T10:00:06.000+08:00,FIXTURE_METRIC,2,2026-12-11T02:00:05.000Z,2026-12-11T10:00:06.050+08:00,success,room_moving,G27,R1,4.0,0.0,0.15"; ...
                "M03,23.0,44.0,2026-12-11T10:00:10.000+08:00,FIXTURE_METRIC,3,2026-12-11T02:00:09.000Z,2026-12-11T10:00:10.050+08:00,success,room_moving,G27,R1,4.0,2.0,0.15"; ...
                "M04,21.5,47.0,2026-12-11T10:00:14.000+08:00,FIXTURE_METRIC,4,2026-12-11T02:00:13.000Z,2026-12-11T10:00:14.050+08:00,success,room_moving,G27,R1,0.0,2.0,0.15"];
            testCase.writeLines(csvPath, lines);

            result = analyze_recorded_run(csvPath, testCase.Output);

            testCase.verifyTrue(result.coordinates_are_metric);
            testCase.verifyEqual(result.coordinate_mode, "metric_csv_coordinates");
            testCase.verifyEqual(result.summary.spatial_support.hull_area, 8.0, 'AbsTol', 1e-10);
        end

        function refusesExistingOutputDirectory(testCase)
            csvPath = testCase.writeUniform34Fixture();
            mkdir(testCase.Output);
            testCase.verifyError(@() analyze_recorded_run(csvPath, testCase.Output), 'RBE:OutputExists');
        end
    end

    methods (Access = private)
        function csvPath = writeUniform34Fixture(testCase)
            csvPath = fullfile(testCase.Temp, 'software_fixture_34.csv');
            header = "StationID,Temperature_C,RH_pct,Timestamp,RunID,DetectionPoint,Trigger_at,Result_at,Status,RunPurpose,GroupID,RoomID,X_m,Y_m,SensorHeight_m";
            lines = strings(35, 1);
            lines(1) = header;
            baseUtc = datetime(2026, 12, 11, 2, 47, 45, 'TimeZone', 'UTC');
            for i = 1:34
                trig = baseUtc + seconds(i * 6);
                pub = trig + seconds(0.5 + mod(i, 4) * 0.5);
                res = pub + seconds(0.04);
                pubLocal = pub; pubLocal.TimeZone = '+08:00';
                resLocal = res; resLocal.TimeZone = '+08:00';
                lines(i + 1) = sprintf('S%02d,16.2,43,%s,SOFTWARE_FIXTURE_34,%d,%s,%s,success,bench_diagnostic,,,,,', ...
                    i, char(pubLocal, 'yyyy-MM-dd''T''HH:mm:ss.SSSSSSXXX'), i, ...
                    char(trig, 'yyyy-MM-dd''T''HH:mm:ss.SSSXXX'), ...
                    char(resLocal, 'yyyy-MM-dd''T''HH:mm:ss.SSSXXX'));
            end
            testCase.writeLines(csvPath, lines);
        end

        function writeLines(~, pathStr, lines)
            fid = fopen(pathStr, 'w');
            assert(fid > 0, 'Failed to open fixture CSV for writing');
            cleanup = onCleanup(@() fclose(fid)); %#ok<NASGU>
            text = strjoin(lines, newline) + newline;
            fwrite(fid, unicode2native(char(text), 'UTF-8'), 'uint8');
        end
    end
end
