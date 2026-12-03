classdef TestTimedFixture < matlab.unittest.TestCase
    % Replay software evidence only. Never edit the committed exports.
    properties (Access = private)
        Replay
        Report
        Output
    end

    properties (TestParameter)
        pointFault = {'manifestTemperature','manifestHumidity','bothWrongValue', ...
            'statusMismatch','timeoutReading','cancelledPublication','sampleMismatch', ...
            'naive','stale','atTrigger','afterResult','afterDeadline','reusedCounter','reusedMonotonic'};
        reportFault = {'csvPath','manifestPath','layout','sha256','runID'};
    end

    methods (TestMethodSetup)
        function copyReplay(testCase)
            source = fileparts(fileparts(mfilename('fullpath')));
            testCase.applyFixture(matlab.unittest.fixtures.PathFixture(source));
            temp = testCase.applyFixture(matlab.unittest.fixtures.TemporaryFolderFixture);
            testCase.Replay = fullfile(string(temp.Folder), "SOFTWARE_FIXTURE");
            testCase.Output = fullfile(string(temp.Folder), "analysis");
            mkdir(testCase.Replay);
            examples = fullfile(fileparts(source), 'docs', 'examples', 'timed-acquisition');
            for name = ["replay-report.json","normal","interrupted"]
                copyfile(fullfile(examples, name), fullfile(testCase.Replay, name));
            end
            testCase.Report = jsondecode(fileread(fullfile(testCase.Replay, 'replay-report.json')));
        end
    end

    methods (Test)
        function committedScenariosProduceLabeledTablesAndPlots(testCase)
            result = run_timed_fixture_validation(testCase.Replay, testCase.Output);
            testCase.verifyEqual([result.normal.accepted result.normal.excluded], [34 0]);
            testCase.verifyEqual([result.interrupted.accepted result.interrupted.excluded], [2 2]);
            for name = ["normal","interrupted"]
                for file = ["accepted_events.csv","excluded_rows.csv","run_station_means.csv","station_summary.csv"]
                    rows = read_strings(fullfile(testCase.Output, name, file));
                    columns = string(rows.Properties.VariableNames);
                    testCase.verifyFalse(any(ismember(["X_m","Y_m","SensorHeight_m"], columns)));
                    testCase.assertTrue(all(ismember(["X_fixture_units","Y_fixture_units", ...
                        "SensorHeight_fixture_units","EvidenceClass"], columns)));
                    testCase.verifyEqual(rows.EvidenceClass, repmat("SOFTWARE_FIXTURE", height(rows), 1));
                end
            end
        end

        function freshlyGeneratedScenariosUseTheSameImporter(testCase)
            % Exercise both halves from a new report, rather than only the checked-in CSVs.
            root = fileparts(fileparts(fileparts(mfilename('fullpath'))));
            replay = testCase.Replay + "_regenerated";
            if ispc, python = "python"; else, python = "python3"; end
            args = java.util.ArrayList();
            for arg = [python, "-I", "-B", fullfile(string(root), "tools", ...
                    "replay_timed_acquisition.py"), "--output", replay]
                args.add(java.lang.String(char(arg)));
            end
            builder = java.lang.ProcessBuilder(args);
            builder.redirectErrorStream(true);
            child = builder.start();
            scanner = java.util.Scanner(child.getInputStream(), 'UTF-8');
            cleanup = onCleanup(@() scanner.close()); %#ok<NASGU>
            scanner.useDelimiter('\A');
            text = '';
            if scanner.hasNext(), text = char(scanner.next()); end
            testCase.assertEqual(double(child.waitFor()), 0, text);
            result = run_timed_fixture_validation(replay, testCase.Output);
            testCase.verifyEqual([result.normal.accepted result.normal.excluded], [34 0]);
            testCase.verifyEqual([result.interrupted.accepted result.interrupted.excluded], [2 2]);
        end

        function invalidReportRejectedBeforePlotting(testCase, reportFault)
            r = testCase.Report;
            e = r.interrupted;
            switch reportFault
                case 'csvPath'
                    e.csv = erase(string(e.csv), "interrupted/"); % Former scenario-relative path.
                case 'manifestPath'
                    e.manifest = r.normal.manifest;
                case 'layout'
                    e.layout_id = 'another-layout';
                case 'sha256'
                    e.sha256 = repmat('0', 1, 64);
                case 'runID'
                    path = fullfile(testCase.Replay, e.manifest);
                    m = jsondecode(fileread(path));
                    m.RunID = r.normal.run_id;
                    write_json(path, m);
            end
            r.interrupted = e;
            write_json(fullfile(testCase.Replay, 'replay-report.json'), r);
            testCase.verifyError(@() run_timed_fixture_validation(testCase.Replay, testCase.Output), ...
                'RBE:ReplayReport');
            testCase.verifyFalse(isfolder(testCase.Output));
        end

        function rejectsResealedInconsistentEvidence(testCase, pointFault)
            [rows, m, csv, manifest] = testCase.interrupted();
            % S02 timeout, S03 success, S07 success, S08 cancelled. Rehash the
            % modified CSV so integrity alone cannot make the test pass.
            points = m.timed_capture.points;
            sampled = "";
            switch pointFault
                case 'manifestTemperature'
                    points(2).temperature_c = 24;
                case 'manifestHumidity'
                    points(2).humidity_pct = 50;
                case 'bothWrongValue'
                    points(2).temperature_c = 24;
                    rows.("Temperature_°C")(2) = "24";
                case 'statusMismatch'
                    points(1).status = 'cancelled';
                case 'timeoutReading'
                    points(1).humidity_pct = 51;
                    rows.("Humidity_%RH")(1) = "51";
                case 'cancelledPublication'
                    rows.Sampler_monotonic(4) = "22.3";
                case 'sampleMismatch'
                    points(2).sampled_at = '2026-12-02T00:00:13.759999Z';
                case 'naive'
                    sampled = "2026-12-02T00:00:13.760000";
                case 'stale'
                    sampled = "2026-12-02T00:00:13.499999Z";
                    rows.Sampler_monotonic(2) = "13.499999";
                case 'atTrigger'
                    sampled = "2026-12-02T00:00:13.500000Z";
                    rows.Sampler_monotonic(2) = "13.5";
                case 'afterResult'
                    sampled = "2026-12-02T00:00:13.760001Z";
                    rows.Sampler_monotonic(2) = "13.760001";
                case 'afterDeadline'
                    sampled = "2026-12-02T00:00:16.500001Z";
                    rows.Sampler_monotonic(2) = "16.500001";
                    rows.("Result time")(2) = "2026-12-02T00:00:16.501Z";
                    rows.Delay_seconds(2) = "3.001";
                case 'reusedCounter'
                    rows.Sampler_successes(3) = rows.Sampler_successes(2);
                case 'reusedMonotonic'
                    rows.Sampler_monotonic(3) = rows.Sampler_monotonic(2);
            end
            if strlength(sampled) > 0
                points(2).sampled_at = char(sampled);
                rows.Sampled_at(2) = sampled;
            end
            m.timed_capture.points = points;
            reseal(rows, m, csv, manifest);
            testCase.verifyError(@() map_room(csv, testCase.Output, "timed_fixture"), 'RBE:NoValidRoomData');
            excluded = read_strings(fullfile(testCase.Output, 'excluded_rows.csv'));
            testCase.verifyTrue(all(excluded.Exclusion_reason(excluded.Status == "success") == ...
                "timed_fixture_manifest_or_schedule_unverified"));
            testCase.verifyFalse(isfile(fullfile(testCase.Output, 'temperature.png')));
        end

        function acceptsFreshMicrosecondAndInclusiveDeadline(testCase)
            [rows, m, csv, manifest] = testCase.interrupted();
            % One microsecond after trigger (with an explicit offset), and a
            % publication exactly at the allowed three-second deadline.
            sampled = ["2026-12-02T08:00:13.500001+08:00"; "2026-12-02T00:00:21.300000Z"];
            rows.Sampled_at(2:3) = sampled;
            rows.Sampler_monotonic(2:3) = ["13.500001"; "21.3"];
            rows.("Result time")(3) = "2026-12-02T00:00:21.300Z";
            rows.Delay_seconds(3) = "3";
            for k = 2:3
                m.timed_capture.points(k).sampled_at = char(rows.Sampled_at(k));
            end
            reseal(rows, m, csv, manifest);
            result = map_room(csv, testCase.Output, "timed_fixture");
            testCase.verifyEqual(result.summary.StationID, ["S03";"S07"]);
            testCase.verifyEqual(result.summary.Temperature_mean_C, [23;23]);
            testCase.verifyEqual(result.summary.RH_mean_pct, [51;51]);
        end
    end

    methods (Access = private)
        function [rows, m, csv, manifest] = interrupted(testCase)
            entry = testCase.Report.interrupted;
            csv = fullfile(testCase.Replay, entry.csv);
            manifest = fullfile(testCase.Replay, entry.manifest);
            rows = read_strings(csv);
            m = jsondecode(fileread(manifest));
        end
    end
end

function rows = read_strings(path)
opts = detectImportOptions(path, 'VariableNamingRule','preserve','Delimiter',',');
opts = setvartype(opts, opts.VariableNames, 'string');
rows = readtable(path, opts);
end

function reseal(rows, m, csv, manifest)
writetable(rows, csv, 'Encoding','UTF-8');
fid = fopen(csv, 'rb');
closeFile = onCleanup(@() fclose(fid)); %#ok<NASGU>
digest = javaMethod('getInstance', 'java.security.MessageDigest', 'SHA-256');
digest.update(typecast(fread(fid, Inf, '*uint8'), 'int8'));
m.raw_csv_sha256 = lower(reshape(dec2hex(typecast(digest.digest(), 'uint8'), 2).', 1, []));
write_json(manifest, m);
end

function write_json(path, value)
fid = fopen(path, 'w', 'n', 'UTF-8');
cleanup = onCleanup(@() fclose(fid)); %#ok<NASGU>
fprintf(fid, '%s', jsonencode(value));
end
