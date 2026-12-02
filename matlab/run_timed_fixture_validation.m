function results = run_timed_fixture_validation(replayDirectory, outputDirectory)
%RUN_TIMED_FIXTURE_VALIDATION Exercise MATLAB on both repository-based runs.
% Generate inputs with tools/replay_timed_acquisition.py before running this.
arguments
    replayDirectory (1,1) string
    outputDirectory (1,1) string
end
assert(~ismissing(outputDirectory) && strlength(strip(outputDirectory)) > 0 && ...
    ~isfolder(outputDirectory) && ~isfile(outputDirectory), ...
    'RBE:OutputExists', 'Use a new output directory for validation.');
replay = jsondecode(fileread(fullfile(replayDirectory, 'replay-report.json')));
assert(string(replay.evidence_class) == "SOFTWARE_FIXTURE", 'RBE:EvidenceClass', ...
    'Provide the software replay folder.');
cases = ["normal","interrupted"];
expected = [34 0; 2 2];
results = struct;
for k = 1:numel(cases)
    name = cases(k);
    input = fullfile(replayDirectory, name, "room_moving", string(replay.(name).run_id));
    output = fullfile(outputDirectory, name);
    data = map_room(input, output, "timed_fixture");
    assert(data.accepted_count == expected(k,1) && data.excluded_count == expected(k,2), ...
        'RBE:UnexpectedCounts', 'Unexpected count for %s.', name);
    assert(data.interpolation_used == (k == 1), 'RBE:UnexpectedCoverage', ...
        'Unexpected interpolation state for %s.', name);
    for image = ["temperature.png","humidity.png"]
        info = imfinfo(fullfile(output,image));
        assert(info.Width > 0 && info.Height > 0);
    end
    assert(isfile(fullfile(output,'station_summary.csv')) && isfile(fullfile(output,'excluded_rows.csv')));
    results.(name) = struct('accepted', data.accepted_count, 'excluded', data.excluded_count);
end
normal = fullfile(replayDirectory,"normal","room_moving",string(replay.normal.run_id));
formal = fullfile(outputDirectory, "fixture_in_formal_mode");
expectedRejection = false;
try
    map_room(normal, formal, "room_moving");
catch exception
    if ~strcmp(exception.identifier, 'RBE:NoValidRoomData')
        rethrow(exception);
    end
    expectedRejection = true;
end
assert(expectedRejection && ~isfile(fullfile(formal,'temperature.png')), ...
    'RBE:FixtureAcceptedAsFormal', 'Software fixture passed the formal mode.');
fprintf('Timed fixture validation: %s\n', jsonencode(results));
end
