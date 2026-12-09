function result = map_room(csvFiles, outputDirectory, runPurpose, floorplanFile)
%MAP_ROOM Map stationary, marker or position-reviewed timed runs, or explicit fixtures.
% MATLAB R2020b+. csvFiles: string array of raw CSVs or a raw-run directory.
% Output directory must not already exist. Raw inputs are never modified.
% Bench diagnostics, failures and invalid rows are saved as exclusions.
% One mean per RunID/StationID is calculated before equal-weight run averages.
% Optional source floorplan JSON clips formal automatic_timed maps to surveyed reach.
% Without a floorplan, interpolation is confined to the measured-point convex hull.
% For room_moving, keep each run_manifest.json next to its raw CSV.

arguments
    csvFiles
    outputDirectory (1,1) string
    runPurpose (1,1) string {mustBeMember(runPurpose,["room_stationary","room_moving","timed_fixture"])} = "room_stationary"
    floorplanFile (1,1) string = ""
end
% Empty fullfile prefixes refer to the current directory, not a new output tree.
% Reject them before reading inputs or attempting any filesystem write.
if ismissing(outputDirectory) || strlength(strip(outputDirectory)) == 0
    error('RBE:OutputPath', 'Specify a nonempty new analysis output directory.');
end
if ismissing(floorplanFile) || (floorplanFile ~= "" && strlength(strip(floorplanFile)) == 0)
    error('RBE:FloorplanInput', 'Specify the original measured floorplan JSON, or omit the fourth argument.');
end
withFloorplan = floorplanFile ~= "";
if withFloorplan && runPurpose ~= "room_moving"
    error('RBE:FloorplanMode', 'A measured floorplan requires formal automatic_timed room data.');
end
if isfolder(outputDirectory) || isfile(outputDirectory)
    error('RBE:OutputExists', 'Use a new analysis output directory; no existing analysis is overwritten.');
end
files = string(csvFiles);
if isscalar(files) && isfolder(files)
    entries = dir(fullfile(files, '**', 'temperature_points_*.csv'));
    files = string(fullfile({entries.folder}, {entries.name}));
end
files = files(:);
if isempty(files)
    error('RBE:NoData', 'No raw CSVs found. No map was generated.');
end
required = ["RunID","Detection point","Trigger time","Result time", ...
    "Humidity_%RH","Temperature_°C","Status","Explanation","RunPurpose", ...
    "GroupID","RoomID","StationID","X_m","Y_m","SensorHeight_m","Delay_seconds"];
fixture = runPurpose == "timed_fixture";
moving = runPurpose ~= "room_stationary";
layout = [];
if fixture
    root = fileparts(fileparts(mfilename('fullpath')));
    layout = jsondecode(fileread(fullfile(root, 'frontend', 'route-layout.json')));
end
if moving
    required = [required, "Sampled_at", "Trigger_source", "Motion_evidence"];
end
if fixture
    required = [required, "Sampler_monotonic", "Sampler_successes", "Sampler_failures", "Notes"];
end
allRows = table();
movingReasons = strings(0,1);
positions = table();
for k = 1:numel(files)
    options = detectImportOptions(files(k), 'VariableNamingRule','preserve','Delimiter',',');
    if ~all(ismember(required, string(options.VariableNames)))
        error('RBE:Schema', 'Missing coordinates/purpose/schema in %s. Do not guess locations for legacy logs.', files(k));
    end
    % TextType alone does not disable datetime/numeric type inference. Preserve
    % source spellings so ISO timestamps and event identifiers can be validated.
    options = setvartype(options, cellstr(required), 'string');
    options = setvaropts(options, cellstr(required), 'WhitespaceRule','preserve');
    raw = readtable(files(k), options);
    raw = raw(:, cellstr(required));
    for field = required
        raw.(field) = string(raw.(field));
        raw.(field)(ismissing(raw.(field))) = "";
    end
    if moving
        [raw.Marker_plan_matched, rejected, position] = moving_plan_status(files(k), raw, layout);
        movingReasons = [movingReasons; rejected]; %#ok<AGROW>
        if ~fixture
            positions = [positions; position]; %#ok<AGROW>
        end
    end
    raw.SourceFile = repmat(files(k), height(raw), 1);
    allRows = [allRows; raw]; %#ok<AGROW>
end
if isempty(allRows)
    error('RBE:NoEvents', 'Input files contain no events.');
end
hasTimed = moving && ~fixture && any(positions.AssociationMode == "automatic_timed");
if hasTimed
    allRows = [allRows positions];
end
% Validate decimal integer text before binary64 conversion can erase fractions.
pointNumbers = parse_event_numbers(allRows.("Detection point"));
badIdentity = empty_or_padded(allRows.RunID) | ~isfinite(pointNumbers);
% Compare numeric event identities: "1", "01" and "1.0" are the same event.
% Invalid identities are exclusions, not artificial duplicate missing keys.
keys = table(allRows.RunID(~badIdentity), pointNumbers(~badIdentity));
if height(unique(keys)) ~= height(keys)
    error('RBE:DuplicateEvent', 'Duplicate RunID/Detection point. Remove duplicate input copies; never count the same event twice.');
end
x = parse_real_numbers(allRows.X_m);
y = parse_real_numbers(allRows.Y_m);
h = parse_real_numbers(allRows.SensorHeight_m);
t = parse_real_numbers(allRows.("Temperature_°C"));
rh = parse_real_numbers(allRows.("Humidity_%RH"));
delay = parse_real_numbers(allRows.Delay_seconds);
reason = strings(height(allRows), 1);
reason(badIdentity) = "invalid_run_or_event_identifier";
known = ismember(allRows.Status, ["pending","success","sensor_failure","request_failure","timeout","cancelled"]);
reason(~known & reason=="") = "unknown_status";
reason(known & allRows.Status ~= "success" & reason=="") = "non_success_event";
if moving
    reason(allRows.RunPurpose ~= "room_moving" & reason=="") = "not_a_formal_moving_room_run";
    unclassified = reason=="";
    reason(unclassified) = movingReasons(unclassified);
else
    reason(allRows.RunPurpose ~= runPurpose & reason=="") = "not_a_formal_stationary_room_run";
end
badLocation = empty_or_padded(allRows.StationID) | empty_or_padded(allRows.GroupID) | ...
    empty_or_padded(allRows.RoomID) | ~isfinite(x) | ~isfinite(y) | ~isfinite(h) | h<0;
reason(badLocation & reason=="") = "missing_or_invalid_measured_location";
badValue = ~isfinite(t) | t < -20 | t > 80 | ~isfinite(rh) | rh < 0 | rh > 100;
reason(badValue & reason=="") = "invalid_sensor_value";
trigger = parse_times(allRows.("Trigger time"));
finished = parse_times(allRows.("Result time"));
% Include the stated 20 ms boundary despite floating subtraction roundoff.
% The 1 ns numerical margin is not a timing accuracy/response-time claim.
badTime = isnat(trigger) | isnat(finished) | finished < trigger | ...
    ~isfinite(delay) | delay < 0 | abs(seconds(finished-trigger)-delay)>0.02+1e-9;
reason(badTime & reason=="") = "invalid_or_backwards_timestamp";
valid = reason=="";
excluded = allRows(~valid, :);
excluded.Exclusion_reason = reason(~valid);
if fixture
    excluded = label_fixture_table(excluded);
end
try
    [created, message, messageID] = mkdir(outputDirectory);
catch creationError
    error('RBE:OutputCreate', 'Cannot create analysis output directory: %s', creationError.message);
end
if strcmp(messageID, 'MATLAB:MKDIR:DirectoryExists')
    error('RBE:OutputExists', 'Output appeared while inputs were being read; refusing to reuse it.');
elseif ~created || ~isempty(messageID)
    error('RBE:OutputCreate', 'Cannot create analysis output directory: %s', message);
end
writetable(excluded, fullfile(outputDirectory, 'excluded_rows.csv'));
if ~any(valid)
    error('RBE:NoValidRoomData', 'No valid coordinate-linked room data. Exclusions saved; no map generated. Bench readings cannot make a room map.');
end
D = allRows(valid, :);
D.X_m = x(valid); D.Y_m = y(valid); D.SensorHeight_m = h(valid);
D.Temperature_C = t(valid); D.RH_pct = rh(valid); D.Delay_s = delay(valid);
if numel(unique(D.GroupID)) ~= 1 || numel(unique(D.RoomID)) ~= 1
    error('RBE:MixedRooms', 'Analyze one GroupID/RoomID at a time.');
end
timedMap = hasTimed && any(D.AssociationMode == "automatic_timed");
if timedMap && (any(D.AssociationMode ~= "automatic_timed") || numel(unique(D.CalibrationID)) ~= 1 || ...
        numel(unique(D.CalibrationSHA256)) ~= 1 || numel(unique(D.LayoutID)) ~= 1)
    error('RBE:MixedCalibration', 'Analyze timed data with one surveyed calibration; keep marker runs separate.');
end
if withFloorplan && ~timedMap
    error('RBE:FloorplanMode', 'Marker data cannot be used with a measured timed floorplan.');
end
if exceeds_location_tolerance(D.SensorHeight_m)
    error('RBE:MixedHeights', 'Sensor heights differ by more than 1 mm; analyze each measured plane separately.');
end
% Stable output order independent of CSV argument order / event row order.
stationIDs = unique(D.StationID);
for s = 1:numel(stationIDs)
    rows = D(D.StationID == stationIDs(s), :);
    if exceeds_location_tolerance(rows.X_m) || exceeds_location_tolerance(rows.Y_m)
        error('RBE:StationMoved', 'Station %s has inconsistent coordinates. Correct the association separately, never edit original observations.', stationIDs(s));
    end
end
[g, runIDs, runStations] = findgroups(D.RunID, D.StationID);
n = max(g);
rx = zeros(n,1); ry = rx; rheight = rx; rt = rx; rrh = rx; rn = rx; rd = rx;
for k = 1:n
    rows = D(g==k, :);
    if timedMap
        rx(k) = mean(rows.ObservedX_m); ry(k) = mean(rows.ObservedY_m);
    else
        rx(k) = mean(rows.X_m); ry(k) = mean(rows.Y_m);
    end
    rheight(k) = mean(rows.SensorHeight_m);
    rt(k) = mean(rows.Temperature_C); rrh(k) = mean(rows.RH_pct);
    rn(k) = height(rows); rd(k) = mean(rows.Delay_s);
end
runMeans = table(runIDs, runStations, rx, ry, rheight, rt, rrh, rn, rd, ...
    'VariableNames', {'RunID','StationID','X_m','Y_m','SensorHeight_m', ...
    'Temperature_C','RH_pct','N_events','Mean_delay_s'});
ns = numel(stationIDs);
sx = zeros(ns,1); sy = sx; sh = sx; st = sx; srh = sx; sn = sx; se = sx; sd = sx;
ts = nan(ns,1); rhs = ts;
for k = 1:ns
    rows = runMeans(runMeans.StationID == stationIDs(k), :);
    sx(k)=mean(rows.X_m); sy(k)=mean(rows.Y_m); sh(k)=mean(rows.SensorHeight_m);
    st(k)=mean(rows.Temperature_C); srh(k)=mean(rows.RH_pct);
    sn(k)=height(rows); se(k)=sum(rows.N_events); sd(k)=mean(rows.Mean_delay_s);
    if height(rows)>=2
        ts(k)=std(rows.Temperature_C,0); rhs(k)=std(rows.RH_pct,0);
    end
end
summary = table(stationIDs,sx,sy,sh,sn,se,st,ts,srh,rhs,sd, ...
    'VariableNames', {'StationID','X_m','Y_m','SensorHeight_m','N_runs','N_events', ...
    'Temperature_mean_C','Temperature_sd_C','RH_mean_pct','RH_sd_pct','Mean_delay_s'});
if size(unique([sx sy], 'rows'),1) ~= ns
    error('RBE:DuplicateLocation', 'Different StationIDs share coordinates. Resolve measured station identities before interpolation.');
end
% Keep the input schema internal to the shared plotter. No schematic coordinate
% is exported under a metric name, including the tables returned in analysis.mat.
plotSummary = summary;
plotPurpose = runPurpose;
if timedMap
    plotPurpose = "timed_field";
    runMeans.PositionSource = repmat("observed_at_publication", height(runMeans), 1);
    summary.PositionSource = repmat("observed_at_publication", height(summary), 1);
end
if fixture
    D = label_fixture_table(D);
    runMeans = label_fixture_table(runMeans);
    summary = label_fixture_table(summary);
end
if withFloorplan
    floorplan = read_room_floorplan(floorplanFile, D.SourceFile(1), D.CalibrationSHA256(1));
    [coverage, surveyStations, mesh, reachable] = room_floorplan_analysis(floorplan, D, allRows, summary);
    writetable(surveyStations, fullfile(outputDirectory, 'floorplan_stations.csv'));
    write_room_coverage(fullfile(outputDirectory, 'coverage.json'), coverage);
end
writetable(D, fullfile(outputDirectory, 'accepted_events.csv'));
writetable(runMeans, fullfile(outputDirectory, 'run_station_means.csv'));
writetable(summary, fullfile(outputDirectory, 'station_summary.csv'));
if withFloorplan
    canInterpolate = ~isempty(mesh.faces);
    plot_surveyed_room(summary, st, 'Temperature / °C', 'temperature', outputDirectory, ...
        floorplan, coverage, surveyStations, mesh, reachable);
    plot_surveyed_room(summary, srh, 'Relative humidity / %RH', 'humidity', outputDirectory, ...
        floorplan, coverage, surveyStations, mesh, reachable);
else
    canInterpolate = ns>=3 && rank([sx-mean(sx), sy-mean(sy)])==2;
    plot_field(plotSummary, st, 'Temperature / deg C', 'temperature', outputDirectory, canInterpolate, plotPurpose, layout);
    plot_field(plotSummary, srh, 'Relative humidity / %RH', 'humidity', outputDirectory, canInterpolate, plotPurpose, layout);
end
result = struct('summary',summary,'run_station_means',runMeans, ...
    'accepted_count',height(D),'excluded_count',height(excluded), ...
    'interpolation_used',canInterpolate,'RoomID',D.RoomID(1), ...
    'GroupID',D.GroupID(1),'run_purpose',runPurpose,'output_directory',outputDirectory);
if withFloorplan
    result.coverage = coverage;
    result.floorplan = rmfield(floorplan, 'interpolation_or_coverage_evaluated');
    result.floorplan_stations = surveyStations;
end
save(fullfile(outputDirectory, 'analysis.mat'), 'result');
fprintf('Accepted %d events; excluded %d; %d stations. Interpolation: %d.\n', ...
    height(D), height(excluded), ns, canInterpolate);
end

function T = label_fixture_table(T)
T = renamevars(T, ["X_m","Y_m","SensorHeight_m"], ...
    ["X_fixture_units","Y_fixture_units","SensorHeight_fixture_units"]);
T.EvidenceClass = repmat("SOFTWARE_FIXTURE", height(T), 1);
end

function [marker, rejected, pos] = moving_plan_status(csvFile, rows, layout)
n = height(rows);
marker = false(n,1);
s = strings(n,1); v = nan(n,1);
pos = table(s,s,s,s,s,s,s,v,v,v,v,v, 'VariableNames', ...
    {'AssociationMode','LayoutID','CalibrationID','CalibrationSHA256','PositionReviewSHA256','PositionStatus', ...
     'PositionEvidenceRef','ObservedX_m','ObservedY_m','PositionError_m','PublicationDelay_s','FrameOffset_s'});
rejected = repmat("marker_count_or_order_unverified",n,1);
timed = any(rows.Trigger_source == "timed_route/passive_next_result");
if ~isempty(layout)
    rejected(:) = "timed_fixture_manifest_or_schedule_unverified";
elseif timed
    pos.AssociationMode(:) = "automatic_timed";
    rejected(:) = "timed_position_evidence_unverified";
end
manifestFile = fullfile(fileparts(csvFile), "run_manifest.json");
if isempty(rows) || ~isfile(manifestFile)
    return
end
try
    manifest = jsondecode(fileread(manifestFile));
    mode = string(manifest.association_mode);
    if ~isempty(layout)
        if timed_fixture_matches(csvFile, manifest, rows, layout)
            rejected(:) = "";
        end
        return
    elseif mode ~= "automatic_timed" && ~timed
        if marker_plan_matches(manifest, rows)
            marker(:) = true;
            rejected(:) = "";
            pos.AssociationMode(:) = "automatic_marker";
        end
        return
    end
catch
    return
end
pos.AssociationMode(:) = "automatic_timed";
rejected(:) = "timed_position_evidence_unverified";
reportFile = fullfile(fileparts(csvFile), "position-review.json");
if mode ~= "automatic_timed" || ~isfile(reportFile)
    return
end
input = read_timed_map_input(csvFile, reportFile);
if isempty(input)
    return
end
events = input.events;
if numel(events) ~= n || ~isequal(string({events.station_id})', rows.StationID) || ...
        ~isequal(string({events.event})', rows.("Detection point")) || ...
        ~isequal(string({events.capture_status})', rows.Status) || any(rows.RunID ~= string(input.run.RunID)) || ...
        string(input.run.raw_csv_sha256) ~= file_sha256(csvFile) || string(input.run.manifest_sha256) ~= file_sha256(manifestFile)
    return
end
pos.LayoutID(:) = string(input.run.layout_id);
pos.CalibrationID(:) = string(input.run.calibration_id);
pos.CalibrationSHA256(:) = string(input.calibration_sha256);
pos.PositionReviewSHA256(:) = string(input.report_sha256);
for k = 1:n
    e = events(k);
    pos.PositionStatus(k) = string(e.position_status);
    pos.PositionEvidenceRef(k) = string(e.evidence_ref);
    if ~isempty(e.publication_delay_s), pos.PublicationDelay_s(k) = e.publication_delay_s; end
    if ~isempty(e.frame_offset_s), pos.FrameOffset_s(k) = e.frame_offset_s; end
    if ~isempty(e.error_m)
        pos.ObservedX_m(k) = e.observed_x_m;
        pos.ObservedY_m(k) = e.observed_y_m;
        pos.PositionError_m(k) = e.error_m;
    end
end
rejected = "timed_position_" + pos.PositionStatus;
rejected(pos.PositionStatus == "within_tolerance") = "";
end

function matched = marker_plan_matches(manifest, rows)
% Marker positions are assigned in route order. Keep incomplete runs for audit.
marker = manifest.marker_capture;
plan = manifest.metadata.stations;
count = height(rows);
ids = string({plan.station_id})';
matched = string(manifest.purpose) == "room_moving" && ...
    string(manifest.association_mode) == "automatic_marker" && ...
    ~isempty(manifest.closed_at) && all(rows.RunID == string(manifest.RunID)) && ...
    all(rows.Trigger_source == "transverse_marker/passive_next_result") && ...
    marker.station_count_matched && marker.detected == count && marker.expected == count && ...
    manifest.row_count == count && isequal(rows.StationID, ids) && ...
    isequal(rows.("Detection point"), string((1:count)'));
end

function matches = timed_fixture_matches(csvFile, manifest, rows, layout)
matches = false;
if string(manifest.association_mode) ~= "automatic_timed" || ...
        string(manifest.purpose) ~= "room_moving" || ...
        string(manifest.GroupID) ~= "SOFTWARE_FIXTURE_GROUP" || ...
        string(manifest.RoomID) ~= "SOFTWARE_FIXTURE_ROOM" || ...
        ~startsWith(string(manifest.metadata.notes), "SOFTWARE_FIXTURE;") || ...
        isempty(manifest.closed_at) || manifest.row_count ~= height(rows)
    return
end
if any(rows.RunID ~= string(manifest.RunID) | rows.RunPurpose ~= string(manifest.purpose) | ...
        rows.GroupID ~= string(manifest.GroupID) | rows.RoomID ~= string(manifest.RoomID) | ...
        rows.Notes ~= "SOFTWARE_FIXTURE" | rows.Trigger_source ~= "timed_route/passive_next_result" | ...
        rows.Status == "pending") || string(manifest.raw_csv_sha256) ~= file_sha256(csvFile)
    return
end
capture = manifest.timed_capture;
ids = string({layout.stations.id})';
[recognized, order] = ismember(rows.StationID, ids);
if ~all(recognized) || any(diff(order) <= 0) || capture.expected ~= numel(ids) || ...
        capture.recorded ~= height(rows) || ~isequal(string(capture.station_ids(:)), ids) || ...
        ~isequal(rows.("Detection point"), string((1:height(rows))'))
    return
end
points = capture.points;
planned = layout.stations(order);
missing = ids(~ismember(ids, rows.StationID));
if ~isequal(reshape(string(capture.missed_station_ids),[],1), missing) || ...
        ~isequal(reshape(string(capture.scheduler_missed_station_ids),[],1), missing) || ...
        ~isequal(string({points.station_id})', rows.StationID) || ...
        ~isequal(string({points.status})', rows.Status) || ...
        ~isequal(string({points.triggered_at})', rows.("Trigger time")) || ...
        ~isequal([points.turn_index], [planned.expected_turn_index]) || ...
        ~isequal([points.offset_s], [planned.scheduled_offset_s])
    return
end
fixtureX = ([planned.trace_x]' - min([layout.stations.trace_x])) / 100;
fixtureY = (max([layout.stations.trace_y]) - [planned.trace_y]') / 100;
if any(~(abs(parse_real_numbers(rows.X_m)-fixtureX) <= 1e-9)) || ...
        any(~(abs(parse_real_numbers(rows.Y_m)-fixtureY) <= 1e-9)) || ...
        any(~(abs(parse_real_numbers(rows.SensorHeight_m)-.1) <= 1e-9))
    return
end
matches = fixture_publications_match(rows, capture, string(manifest.started_at));
end

function matches = fixture_publications_match(rows, capture, startedAt)
matches = false;
points = capture.points;
success = rows.Status == "success";
if capture.successful ~= nnz(success) || ~isequal(capture.sample_timeout_s, 3)
    return
end
temperature = parse_real_numbers(rows.("Temperature_°C"));
humidity = parse_real_numbers(rows.("Humidity_%RH"));
if any(temperature(success) ~= 23 | humidity(success) ~= 51)
    return % This replay's simulated publisher always produces 23 deg C / 51 %RH.
end
for k = 1:height(rows)
    p = points(k);
    sampledText = ""; % JSON null on points without a publication.
    if ~isempty(p.sampled_at)
        if ~ischar(p.sampled_at)
            return
        end
        sampledText = string(p.sampled_at);
    end
    if sampledText ~= rows.Sampled_at(k)
        return
    end
    if success(k)
        if ~isequal(p.temperature_c, temperature(k)) || ~isequal(p.humidity_pct, humidity(k))
            return
        end
    elseif ~isempty(p.temperature_c) || ~isempty(p.humidity_pct) || ...
            rows.("Temperature_°C")(k) ~= "" || rows.("Humidity_%RH")(k) ~= "" || ...
            strlength(strip(rows.Explanation(k))) == 0
        return
    end
end
noPublication = ismember(rows.Status, ["timeout","cancelled"]);
if any(rows.Sampled_at(noPublication) ~= "" | rows.Sampler_monotonic(noPublication) ~= "" | ...
        rows.Sampler_successes(noPublication) ~= "" | rows.Sampler_failures(noPublication) ~= "")
    return
end
% Sampled_at comes from the publisher, not the millisecond Result time. Parse
% fractions and offsets before comparison (two spellings can be one instant).
trigger = parse_times(rows.("Trigger time"));
finished = parse_times(rows.("Result time"));
sampled = parse_times(rows.Sampled_at(success), true);
mono = parse_real_numbers(rows.Sampler_monotonic(success));
sequence = parse_event_numbers(rows.Sampler_successes(success));
deadline = trigger + seconds(capture.sample_timeout_s);
% A subsequent scheduled trigger also closes the previous publication window.
if numel(trigger) > 1
    deadline(1:end-1) = min(deadline(1:end-1), trigger(2:end));
end
% Only the software replay starts its monotonic clock at zero at started_at.
% The publisher renders that clock to microseconds (up to 1 us of roundoff).
origin = parse_times(startedAt);
matches = ~isnat(origin) && ~any(isnat(trigger) | isnat(finished) | finished < trigger) && ...
    ~any(diff(trigger) <= seconds(0)) && ~any(isnat(sampled) | sampled <= trigger(success) | ...
    sampled > finished(success) | sampled > deadline(success)) && ~any(diff(sampled) <= seconds(0)) && ...
    all(isfinite(mono) & mono > seconds(trigger(success)-origin)) && all(diff(mono) > 0) && ...
    all(abs(mono-seconds(sampled-origin)) <= 1e-6) && ...
    isequal(sequence, (1:nnz(success))') && all(rows.Sampler_failures(success) == "0");
end

function hash = file_sha256(filename)
file = fopen(filename, 'rb');
if file < 0
    error('RBE:CannotReadRaw', 'Cannot read original CSV bytes.');
end
closeFile = onCleanup(@() fclose(file)); %#ok<NASGU>
digest = javaMethod('getInstance', 'java.security.MessageDigest', 'SHA-256');
digest.update(typecast(fread(file, Inf, '*uint8'), 'int8'));
bytes = typecast(digest.digest(), 'uint8');
hash = string(lower(reshape(dec2hex(bytes,2).', 1, [])));
end

function numbers = parse_event_numbers(values)
% Exact positive decimal/scientific integers below flintmax, before conversion.
% Never materialize a huge 10^exponent or a long zero-padded integer.
numbers = nan(size(values));
limit = '9007199254740992'; % flintmax itself is excluded.
pattern = '^\+?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$';
for k = 1:numel(values)
    text = strtrim(char(values(k)));
    if isempty(regexp(text, pattern, 'once'))
        continue;
    end
    if text(1) == '+'
        text = text(2:end);
    end
    exponentAt = find(text == 'e' | text == 'E', 1);
    exponent = 0;
    mantissa = text;
    if ~isempty(exponentAt)
        mantissa = text(1:exponentAt-1);
        exponent = str2double(text(exponentAt+1:end));
        % A valid result cannot need an exponent beyond the source length.
        if ~isfinite(exponent) || abs(exponent) > numel(text) + 32
            continue;
        end
    end
    decimalAt = find(mantissa == '.', 1);
    fractionDigits = 0;
    if ~isempty(decimalAt)
        fractionDigits = numel(mantissa) - decimalAt;
    end
    digits = mantissa(mantissa ~= '.');
    first = find(digits ~= '0', 1);
    if isempty(first)
        continue; % Zero is not a valid event identifier, regardless of exponent.
    end
    digits = digits(first:end);
    last = find(digits ~= '0', 1, 'last');
    trailingZeros = numel(digits) - last;
    core = digits(1:last);
    power = exponent - fractionDigits + trailingZeros;
    if power < 0 || numel(core) + power > numel(limit)
        continue; % Noninteger, or necessarily outside the exact identifier range.
    end
    canonical = [core repmat('0', 1, power)]; % At most 16 characters.
    if numel(canonical) == numel(limit)
        different = find(canonical ~= limit, 1);
        if isempty(different) || canonical(different) > limit(different)
            continue;
        end
    end
    numbers(k) = str2double(canonical);
end
end

function numbers = parse_real_numbers(values)
% str2double also accepts complex text; finite complex values are not physical
% coordinates, sensor readings or delays. Exclude, do not coerce.
numbers = str2double(values);
numbers(imag(numbers)~=0) = NaN;
numbers = real(numbers);
end

function invalid = empty_or_padded(values)
% Do not silently repair identifiers or merge whitespace-only identities.
trimmed = strip(values);
invalid = strlength(trimmed)==0 | values~=trimmed;
end

function exceeded = exceeds_location_tolerance(values)
% Permit the stated 1 mm boundary despite subtraction roundoff (e.g. .501-.5).
roundoff = 8 * eps(max(1, max(abs(values))));
exceeded = max(values)-min(values) > 0.001 + roundoff;
end

function parsed = parse_times(values, publication)
% Trigger and result times keep the logger's strict millisecond format.
% Python's publisher ISO format can also have microseconds or whole seconds.
if nargin < 2
    publication = false;
end
parsed = NaT(numel(values),1,'TimeZone','UTC');
fraction = '\.\d{3}';
if publication
    fraction = '(?:\.\d{1,6})?';
end
pattern = ['^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}' fraction '(Z|[+-]\d{2}:\d{2})$'];
for k=1:numel(values)
    text = char(values(k));
    if isempty(regexp(text, pattern, 'once'))
        continue;
    end
    digits = regexp(text, '\.\d+', 'match', 'once');
    subsecond = '';
    if ~isempty(digits)
        subsecond = ['.' repmat('S', 1, numel(digits)-1)];
    end
    try
        parsed(k)=datetime(text,'InputFormat',['yyyy-MM-dd''T''HH:mm:ss' subsecond 'XXX'],'TimeZone','UTC');
    catch
        % Invalid timestamps remain NaT and are excluded, never repaired silently.
    end
end
end

function plot_field(S, values, label, stem, outputDirectory, interpolate, purpose, layout)
f = figure('Visible','off','Color','w','Position',[100 100 1000 760]);
cleanup = onCleanup(@() close(f)); %#ok<NASGU>
ax = axes(f); hold(ax,'on');
if interpolate
    gx = linspace(min(S.X_m),max(S.X_m),150);
    gy = linspace(min(S.Y_m),max(S.Y_m),150);
    [X,Y] = meshgrid(gx,gy);
    F = scatteredInterpolant(S.X_m,S.Y_m,values,'natural','none');
    Z = F(X,Y);
    image = imagesc(ax,gx,gy,Z);
    image.AlphaData = isfinite(Z);
    ax.YDir='normal';
    hull = convhull(S.X_m,S.Y_m);
    plot(ax,S.X_m(hull),S.Y_m(hull),'k--','LineWidth',1);
    note = 'Shading = interpolation within measured-point convex hull only; walls/obstacles not modelled. Blank = no interpolation.';
else
    note = 'Measured points only: fewer than 3 non-collinear stations. No spatial interpolation.';
end
if purpose == "timed_fixture"
    vertices = layout.traced_route.vertices;
    stations = layout.stations;
    x0 = min([stations.trace_x]);
    y0 = max([stations.trace_y]);
    plot(ax,([vertices.trace_x]-x0)/100,(y0-[vertices.trace_y])/100,':', ...
        'Color',[.35 .35 .35],'DisplayName','GitHub route sketch');
    absent = stations(~ismember(string({stations.id}), S.StationID));
    if ~isempty(absent)
        plot(ax,([absent.trace_x]-x0)/100,(y0-[absent.trace_y])/100,'x', ...
            'Color',[.45 .45 .45],'DisplayName','No valid sample');
    end
    note = 'Software fixture. Shading, when shown, stays inside the valid fixture sample hull.';
end
scatter(ax,S.X_m,S.Y_m,90,values,'filled','MarkerEdgeColor','k');
text(ax,S.X_m,S.Y_m,"  "+S.StationID,'Interpreter','none','VerticalAlignment','bottom');
axis(ax,'equal'); grid(ax,'on');
xlabel(ax,'X / m'); ylabel(ax,'Y / m');
if purpose == "timed_fixture"
    caption = 'Software fixture | scaled GitHub route schematic';
    xlabel(ax,'X / fixture units'); ylabel(ax,'Y / fixture units');
elseif purpose == "timed_field"
    caption = 'Dots = mean observed probe positions at DHT publication (not scheduled station coordinates)';
elseif purpose == "room_moving"
    caption = 'Dots = means assigned to marker locations; readings follow the crossing';
else
    caption = 'Dots = measured station means (equal weight per run)';
end
title(ax,{label; caption},'Interpreter','none');
bar = colorbar(ax); bar.Label.String=label; bar.Label.Interpreter='none';
colormap(ax,parula);
annotation(f,'textbox',[0.05 0.005 0.9 0.08],'String',note,'EdgeColor','none','Interpreter','none');
exportgraphics(f,fullfile(outputDirectory,string(stem)+".png"),'Resolution',180);
savefig(f,fullfile(outputDirectory,string(stem)+".fig"));
end
