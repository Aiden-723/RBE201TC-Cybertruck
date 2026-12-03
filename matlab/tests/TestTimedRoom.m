classdef TestTimedRoom < matlab.unittest.TestCase
    % Cross-language room_moving contract. All generated runs and maps are temporary.
    properties (Access = private)
        Temp
        Output
    end

    properties (TestParameter)
        pointsCase = {'floorplanPoints','floorplanCollinear'};
        surveyFault = {'floorplanMismatch','floorplanPreflight'};
        fault = {'rawBytes','manifestBytes','otherCalibration','falseStatus','wrongError','missingReview'};
    end

    methods (TestMethodSetup)
        function isolateRun(testCase)
            here = fileparts(mfilename('fullpath'));
            testCase.applyFixture(matlab.unittest.fixtures.PathFixture(fileparts(here)));
            temp = testCase.applyFixture(matlab.unittest.fixtures.TemporaryFolderFixture);
            testCase.Temp = string(temp.Folder);
            testCase.Output = fullfile(testCase.Temp, 'analysis');
        end
    end

    methods (Test)
        function mapsOnlyVerifiedPublicationLocations(testCase)
            csv = testCase.prepare('mixed');
            result = map_room(csv, testCase.Output, "room_moving");
            testCase.verifyEqual([result.accepted_count result.excluded_count], [2 4]);

            % Two nonzero survey-to-frame displacements, one exactly on the tolerance boundary.
            ids = ["S03";"S07"];
            surveyed = [3 2; 7 2];
            observed = [3.03 1.96; 6.9 2];
            events = testCase.readOutput('accepted_events.csv');
            testCase.assertEqual(events.StationID, ids);
            testCase.verifyEqual([events.X_m events.Y_m], surveyed);
            testCase.verifyEqual([events.ObservedX_m events.ObservedY_m], observed, 'AbsTol',1e-12);
            testCase.verifyEqual(events.PositionError_m, [.05;.1], 'AbsTol',1e-12);
            testCase.verifyEqual(events.PositionEvidenceRef, ["UNIT_TEST frame S03";"UNIT_TEST frame S07"]);

            summary = testCase.readOutput('station_summary.csv');
            testCase.assertEqual(summary.StationID, ids);
            testCase.verifyEqual([summary.X_m summary.Y_m], observed, 'AbsTol',1e-12);
            testCase.verifyEqual(summary.Temperature_mean_C, [23;27]);
            testCase.verifyEqual(summary.RH_mean_pct, [43;47]);
            testCase.verifyEqual(summary.N_events, [1;1]);
            testCase.verifyEqual(summary.PositionSource, repmat("observed_at_publication", 2, 1));
            testCase.verifyFalse(result.interpolation_used);
            for metric = ["temperature","humidity"]
                image = imread(fullfile(testCase.Output, metric + ".png"));
                testCase.verifyGreaterThan(nnz(any(image ~= image(1,1,:), 3)), 100);
                fig = openfig(fullfile(testCase.Output, metric + ".fig"), 'invisible');
                cleanup = onCleanup(@() close(fig));
                points = findobj(fig, 'Type','scatter');
                testCase.assertNumElements(points, 1);
                testCase.verifyEqual([points.XData(:) points.YData(:)], observed, 'AbsTol',1e-12);
                clear cleanup
            end

            % S02 timed out; S04 lacks a frame reference; S05 is too far away;
            % S06's frame is late. S01 and S08 onward had no recorder row.
            excluded = testCase.readOutput('excluded_rows.csv');
            testCase.verifyEqual(excluded.StationID, ["S02";"S04";"S05";"S06"]);
            testCase.verifyEqual(excluded.Status, ["timeout";"success";"success";"success"]);
            testCase.verifyEqual(excluded.Exclusion_reason, ["non_success_event"; ...
                "timed_position_missing_observation"; "timed_position_outside_tolerance"; "timed_position_time_mismatch"]);
        end

        function surveyedPairSharesClippedMeshAndAudit(testCase)
            csv = testCase.prepare('floorplan');
            source = testCase.floorplan();
            before = fileread(source);
            result = map_room(csv, testCase.Output, "room_moving", source);
            testCase.verifyEqual(fileread(source), before);
            testCase.verifyTrue(result.interpolation_used);
            audit = jsondecode(fileread(fullfile(testCase.Output, 'coverage.json')));
            testCase.verifyEqual(string(audit.metric), "geometric_interpolation_support_not_measured_area");
            testCase.verifyEqual(string(audit.interpolation_mode), "clipped_piecewise_linear");
            testCase.verifyEqual([audit.room_area_m2 audit.reachable_area_m2 audit.unreachable_room_area_m2], [80 42 38]);
            testCase.verifyEqual([audit.interpolation_support_m2 audit.reachable_without_support_m2], [20 22], 'AbsTol',1e-10);
            testCase.verifyEqual(audit.support_percent_of_reachable, 100*20/42, 'AbsTol',1e-10);
            testCase.verifyEqual([audit.accepted_station_count audit.no_accepted_station_count], [4 30]);
            testCase.verifyEqual(audit.max_accepted_position_error_m, .05, 'AbsTol',1e-12);
            survey = testCase.readOutput('floorplan_stations.csv');
            testCase.verifyEqual(survey.MapStatus(1:7), ["no_verified_event";"no_accepted_point";"accepted"; ...
                "accepted";"accepted";"no_accepted_point";"accepted"]);
            testCase.verifyTrue(isnan(survey.ObservedMeanX_m(1)));
            testCase.verifyEqual([survey.SurveyY_m(5) survey.ObservedMeanY_m(5)], [4.95 5], 'AbsTol',1e-12);
            expectedXY = [1 1;7 1;7 5;1 5];
            expectedRoute = [1 5;1 1;7 1;7 5];
            for metric = ["temperature","humidity"]
                image = imread(fullfile(testCase.Output, metric + ".png"));
                testCase.verifyGreaterThan(nnz(any(image ~= image(1,1,:), 3)), 100);
                fig = openfig(fullfile(testCase.Output, metric + ".fig"), 'invisible');
                cleanup = onCleanup(@() close(fig));
                layer = findobj(fig, 'Tag','InterpolationSupport');
                testCase.assertNumElements(layer, 1);
                verts = layer.Vertices;
                if metric == "temperature"
                    firstVertices = verts;
                    firstFaces = layer.Faces;
                    expectedColor = 20 + .5*verts(:,1) + .25*verts(:,2);
                    [points,~,row] = unique(verts(:,1:2),'rows');
                    faces = reshape(row(layer.Faces), size(layer.Faces));
                    tri = triangulation(faces, points);
                    where = pointLocation(tri,[4 4; .5 1.5; 2 2]);
                    testCase.verifyTrue(all(isnan(where(1:2))), 'Notch and outside hull must be blank');
                    testCase.verifyTrue(isfinite(where(3)), 'Interior of valid support must be shaded');
                else
                    testCase.verifyEqual(verts, firstVertices);
                    testCase.verifyEqual(layer.Faces, firstFaces);
                    expectedColor = 40 + verts(:,1) + 2*verts(:,2);
                end
                testCase.verifyEqual(layer.FaceVertexCData, expectedColor, 'AbsTol',1e-10);
                accepted = findobj(fig, 'Tag','AcceptedStations');
                testCase.verifyEqual([accepted.XData(:) accepted.YData(:)], expectedXY, 'AbsTol',1e-12);
                route = findobj(fig, 'Tag','SurveyedRoute');
                testCase.verifyEqual([route.XData(:) route.YData(:)], expectedRoute);
                missing = findobj(fig, 'Tag','MissingStations');
                testCase.verifyNumElements(missing.XData, 30);
                ax = ancestor(accepted, 'axes');
                testCase.verifyEqual(string(ax.XLabel.String), "X / m");
                testCase.verifyEqual(string(ax.YLabel.String), "Y / m");
                clear cleanup
            end
        end

        function surveyedPairCanBePointsOnlyWithoutRoute(testCase, pointsCase)
            csv = testCase.prepare(pointsCase);
            result = map_room(csv, testCase.Output, "room_moving", testCase.floorplan());
            testCase.verifyFalse(result.interpolation_used);
            testCase.verifyEqual(result.coverage.accepted_station_count, 2 + strcmp(pointsCase, 'floorplanCollinear'));
            testCase.verifyEqual(result.coverage.interpolation_mode, "points_only");
            testCase.verifyEqual(result.coverage.interpolation_support_m2, 0);
            testCase.verifyEqual(result.coverage.reachable_without_support_m2, 42);
            for metric = ["temperature","humidity"]
                fig = openfig(fullfile(testCase.Output, metric + ".fig"), 'invisible');
                cleanup = onCleanup(@() close(fig));
                testCase.verifyEmpty(findobj(fig, 'Tag','InterpolationSupport'));
                testCase.verifyEmpty(findobj(fig, 'Tag','SurveyedRoute'));
                testCase.verifyNumElements(findobj(fig, 'Tag','SurveyedWalls'), 1);
                clear cleanup
            end
        end

        function surveyMustBeOriginalAndMatchSealedCalibration(testCase, surveyFault)
            csv = testCase.prepare(surveyFault);
            testCase.verifyError(@() map_room(csv, testCase.Output, "room_moving", testCase.floorplan()), ...
                'RBE:FloorplanInput');
            testCase.verifyEmpty(dir(fullfile(testCase.Output, '*.png')));
        end

        function outsideObservedPointIsNotClipped(testCase)
            csv = testCase.prepare('floorplanOutside');
            testCase.verifyError(@() map_room(csv, testCase.Output, "room_moving", testCase.floorplan()), ...
                'RBE:FloorplanPosition');
            testCase.verifyEmpty(dir(fullfile(testCase.Output, '*.png')));
        end

        function surveyArgumentRejectsFixtureMode(testCase)
            csv = testCase.prepare('repoReplay');
            testCase.verifyError(@() map_room(csv, testCase.Output, "timed_fixture", testCase.floorplan()), ...
                'RBE:FloorplanMode');
            testCase.verifyFalse(isfolder(testCase.Output));
        end

        function invalidEvidenceRejectsEvenOtherwiseGoodStations(testCase, fault)
            csv = testCase.prepare(fault);
            testCase.verifyNoFormalMap(csv);
        end

        function reviewedRepositoryReplayCannotProduceFormalMaps(testCase)
            % A genuine #3 review of the *unmodified*, copied interrupted replay,
            % with populated synthetic frame observations, is still fixture-only.
            csv = testCase.prepare('repoReplay');
            review = jsondecode(fileread(fullfile(fileparts(csv), 'position-review.json')));
            testCase.assertEqual(string(review.run.evidence_class), "SOFTWARE_FIXTURE");
            testCase.assertEqual(review.counts.software_fixture_only, 2);
            testCase.verifyNoFormalMap(csv);
        end
    end

    methods (Access = private)
        function csv = prepare(testCase, scenario)
            helper = fullfile(fileparts(mfilename('fullpath')), 'prepare_timed_room.py');
            source = fullfile(testCase.Temp, 'SYNTHETIC_UNIT_TEST_ONLY');
            python = 'python3';
            if ispc
                python = 'python';
            end
            [status, detail] = system(sprintf('%s -I -B "%s" "%s" %s', python, helper, source, scenario));
            testCase.assertEqual(status, 0, detail);
            raw = dir(fullfile(source, '**', 'temperature_points_*.csv'));
            testCase.assertNumElements(raw, 1, 'Expected one isolated raw run');
            csv = fullfile(raw.folder, raw.name);
        end

        function path = floorplan(testCase)
            path = fullfile(testCase.Temp, 'SYNTHETIC_UNIT_TEST_ONLY', 'room survey & test.json');
        end

        function rows = readOutput(testCase, name)
            rows = readtable(fullfile(testCase.Output, name), 'TextType','string', ...
                'VariableNamingRule','preserve','Delimiter',',');
            rows = sortrows(rows, 'StationID');
        end

        function verifyNoFormalMap(testCase, csv)
            testCase.verifyError(@() map_room(csv, testCase.Output, "room_moving"), 'RBE:NoValidRoomData');
            testCase.verifyTrue(isfile(fullfile(testCase.Output, 'excluded_rows.csv')));
            testCase.verifyEmpty(dir(fullfile(testCase.Output, '*.png')));
        end
    end
end
