function results = run_timed_fixture_validation(replayDirectory, outputDirectory)
%RUN_TIMED_FIXTURE_VALIDATION Exercise MATLAB on the two labeled map fixtures.
% Accept the committed examples or a report produced by the replay tool.
% A shutdown-only recorder scenario, if also reported, is not a map fixture.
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
root = fileparts(fileparts(mfilename('fullpath')));
layout = jsondecode(fileread(fullfile(root, 'frontend', 'route-layout.json')));
allStations = string({layout.stations.id})';
cases = ["normal","interrupted"];
sources = strings(size(cases));
% Validate the report entries before creating any outputs. Import the exact
% named CSV, never another file found by recursively searching its directory.
for k = 1:numel(cases)
    name = cases(k);
    sources(k) = reported_csv(replayDirectory, name, replay.(name), layout.layout_id);
end
results = struct;
for k = 1:numel(cases)
    name = cases(k);
    if name == "normal"
        accepted = allStations;
        rejected = strings(0,1);
    else
        accepted = ["S03";"S07"];
        rejected = ["S02";"S08"];
    end
    output = fullfile(outputDirectory, name);
    data = map_room(sources(k), output, "timed_fixture");
    assert(data.accepted_count == numel(accepted) && data.excluded_count == numel(rejected) && ...
        isequal(data.summary.StationID, accepted) && all(data.summary.N_events == 1), ...
        'RBE:UnexpectedStations', 'Unexpected accepted or excluded stations for %s.', name);
    assert(all(data.summary.Temperature_mean_C == 23 & data.summary.RH_mean_pct == 51), ...
        'RBE:UnexpectedReadings', 'Expected 23 deg C and 51 %%RH at every accepted %s station.', name);
    if name == "interrupted"
        excluded = readtable(fullfile(output, 'excluded_rows.csv'), 'TextType','string', ...
            'VariableNamingRule','preserve','Delimiter',',');
        assert(isequal(excluded.StationID, rejected) && isequal(excluded.Status, ["timeout";"cancelled"]) && ...
            all(excluded.Exclusion_reason == "non_success_event"), ...
            'RBE:UnexpectedExclusions', 'Expected S02 timeout and S08 cancellation.');
    end
    assert(data.interpolation_used == (name == "normal"), 'RBE:UnexpectedCoverage', ...
        'Unexpected interpolation state for %s.', name);
    for image = ["temperature.png","humidity.png"]
        info = imfinfo(fullfile(output,image));
        assert(info.Width > 0 && info.Height > 0);
    end
    assert(isfile(fullfile(output,'station_summary.csv')) && isfile(fullfile(output,'excluded_rows.csv')));
    results.(name) = struct('accepted', data.accepted_count, 'excluded', data.excluded_count);
end
formal = fullfile(outputDirectory, "fixture_in_formal_mode");
expectedRejection = false;
try
    map_room(sources(1), formal, "room_moving");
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

function source = reported_csv(directory, name, entry, layoutID)
id = string(entry.run_id);
assert(isscalar(id) && ~isempty(regexp(char(id), '^[A-Za-z0-9_-]+$', 'once')), ...
    'RBE:ReplayReport', 'Invalid RunID for %s.', name);
prefix = name + "/room_moving/" + id + "/";
assert(string(entry.csv) == prefix + "temperature_points_" + id + ".csv" && ...
    string(entry.manifest) == prefix + "run_manifest.json", 'RBE:ReplayReport', ...
    'CSV and manifest paths for %s must be relative to the report root and name its RunID.', name);
source = fullfile(directory, string(entry.csv));
manifestFile = fullfile(directory, string(entry.manifest));
assert(isfile(source) && isfile(manifestFile), 'RBE:ReplayReport', 'Missing reported file for %s.', name);
m = jsondecode(fileread(manifestFile));
% map_room independently hashes the CSV bytes and checks every event RunID.
capture = m.timed_capture;
assert(string(entry.layout_id) == string(layoutID) && string(m.RunID) == id && ...
    string(entry.sha256) == string(m.raw_csv_sha256) && entry.recorded == m.row_count && ...
    entry.successful == capture.successful && isequal(entry.missed_station_ids, capture.missed_station_ids), ...
    'RBE:ReplayReport', 'Layout, run identity, digest or counts disagree for %s.', name);
end
