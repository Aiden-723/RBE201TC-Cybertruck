function result = analyze_recorded_run(csvPath, outputDirectory, layoutPath)
%ANALYZE_RECORDED_RUN Analyze a recorded station CSV and export MATLAB maps.
%
%   result = analyze_recorded_run(csvPath, outputDirectory)
%   result = analyze_recorded_run(csvPath, outputDirectory, layoutPath)
%
% Supports the course-manual recommended analysis CSV schema:
%   StationID, Temperature_C, RH_pct, Timestamp, RunID, DetectionPoint,
%   Trigger_at, Result_at, Status, [RunPurpose, GroupID, RoomID, X_m, Y_m,
%   SensorHeight_m, Notes]
%
% Coordinate handling:
%   - If all accepted rows contain finite X_m and Y_m values, those metric
%     coordinates (metres) are used directly.
%   - Otherwise, station coordinates are mapped from frontend/route-layout.json
%     (or layoutPath) in schematic route units (explicitly labelled non-metric).
%
% Outputs written to a new outputDirectory (never overwriting existing files):
%   - temperature_map.png / .fig
%   - humidity_map.png / .fig
%   - thermal_indices_map.png / .fig   (Dew Point & Thom Discomfort Index)
%   - sampling_qc_latency.png / .fig   (Trigger-to-publication latency & timeline)
%   - station_analysis.csv
%   - segment_summary.csv
%   - excluded_rows.csv
%   - run_summary.json
%   - analysis.mat

narginchk(2, 3);
csvPath = validate_path_arg(csvPath, 'csvPath');
outputDirectory = validate_path_arg(outputDirectory, 'outputDirectory');
if nargin < 3 || strlength(strtrim(string(layoutPath))) == 0
    here = fileparts(mfilename('fullpath'));
    layoutPath = fullfile(fileparts(here), 'frontend', 'route-layout.json');
else
    layoutPath = validate_path_arg(layoutPath, 'layoutPath');
end

if ~isfile(csvPath)
    error('RBE:MissingInput', 'Input CSV not found: %s', csvPath);
end
if isfolder(outputDirectory) || isfile(outputDirectory)
    error('RBE:OutputExists', 'Output directory already exists: %s', outputDirectory);
end

rawTable = read_csv_strings(csvPath);
requiredCols = ["StationID","Temperature_C","RH_pct","Timestamp","RunID", ...
    "DetectionPoint","Trigger_at","Result_at","Status"];
missingCols = requiredCols(~ismember(requiredCols, string(rawTable.Properties.VariableNames)));
if ~isempty(missingCols)
    error('RBE:Schema', 'Missing required columns: %s', strjoin(missingCols, ', '));
end

layout = [];
if isfile(layoutPath)
    layout = load_route_layout(layoutPath);
end

[accepted, excluded] = qc_and_enrich_rows(rawTable, layout);
[accepted, coordMeta] = resolve_coordinates(accepted, layout);

[ok, msg] = mkdir(outputDirectory);
if ~ok
    error('RBE:OutputCreate', 'Failed to create output directory %s: %s', outputDirectory, msg);
end

writetable(excluded, fullfile(outputDirectory, 'excluded_rows.csv'));
if height(accepted) == 0
    error('RBE:NoValidRoomData', 'No valid accepted rows after QC; excluded_rows.csv written.');
end

support = compute_spatial_support(accepted, layout, coordMeta);
segments = build_segment_summary(accepted, layout);
summary = build_run_summary(csvPath, rawTable, accepted, excluded, coordMeta, support, segments);

writetable(accepted, fullfile(outputDirectory, 'station_analysis.csv'));
writetable(segments, fullfile(outputDirectory, 'segment_summary.csv'));
write_json(fullfile(outputDirectory, 'run_summary.json'), summary);

plot_spatial_map(accepted, accepted.Temperature_C, ...
    'Temperature (°C)', 'temperature_map', outputDirectory, layout, coordMeta, support, 1.0, [-inf inf], ...
    [132 185 243; 51 140 237; 27 100 190; 14 61 126]/255);

plot_spatial_map(accepted, accepted.RH_pct, ...
    'Relative Humidity (%RH)', 'humidity_map', outputDirectory, layout, coordMeta, support, 5.0, [0 100], ...
    [186 232 222; 78 182 162; 16 130 109; 9 77 65]/255);

plot_thermal_indices(accepted, outputDirectory, layout, coordMeta, support);
plot_sampling_qc_latency(accepted, excluded, summary, outputDirectory);

result = struct( ...
    'output_directory', string(outputDirectory), ...
    'accepted_count', height(accepted), ...
    'excluded_count', height(excluded), ...
    'coordinate_mode', string(coordMeta.mode), ...
    'coordinates_are_metric', coordMeta.is_metric, ...
    'summary', summary, ...
    'station_analysis', accepted, ...
    'segment_summary', segments, ...
    'excluded_rows', excluded);

save(fullfile(outputDirectory, 'analysis.mat'), 'result', 'summary', 'accepted', 'segments', 'excluded', 'coordMeta', 'support');
end

function textPath = validate_path_arg(value, name)
if ~(ischar(value) || (isstring(value) && isscalar(value)))
    error('RBE:InvalidArgument', '%s must be a non-empty path string.', name);
end
textPath = strtrim(string(value));
if ismissing(textPath) || strlength(textPath) == 0
    error('RBE:InvalidArgument', '%s must be a non-empty path string.', name);
end
textPath = char(textPath);
end

function T = read_csv_strings(csvPath)
opts = detectImportOptions(csvPath, 'Delimiter', ',', 'VariableNamingRule', 'preserve');
opts.VariableTypes(:) = {'string'};
opts.ExtraColumnsRule = 'ignore';
opts.EmptyLineRule = 'skip';
T = readtable(csvPath, opts);
for idx = 1:width(T)
    col = T.(idx);
    col(ismissing(col)) = "";
    T.(idx) = strtrim(col);
end
end

function layout = load_route_layout(layoutPath)
raw = jsondecode(fileread(layoutPath));
stations = raw.stations;
nStations = numel(stations);
tx = zeros(nStations, 1);
ty = zeros(nStations, 1);
ids = strings(nStations, 1);
legs = zeros(nStations, 1);
offsets = zeros(nStations, 1);
for i = 1:nStations
    tx(i) = double(stations(i).trace_x);
    ty(i) = double(stations(i).trace_y);
    ids(i) = string(stations(i).id);
    legs(i) = double(stations(i).route_leg_index);
    offsets(i) = double(stations(i).scheduled_offset_s);
end
x0 = min(tx);
y0 = max(ty);
sx = (tx - x0) / 100.0;
sy = (y0 - ty) / 100.0;

verts = raw.traced_route.vertices;
rx = zeros(numel(verts), 1);
ry = zeros(numel(verts), 1);
for i = 1:numel(verts)
    rx(i) = (double(verts(i).trace_x) - x0) / 100.0;
    ry(i) = (y0 - double(verts(i).trace_y)) / 100.0;
end

layout = struct( ...
    'layout_id', string(raw.layout_id), ...
    'station_ids', ids, ...
    'station_xy', [sx sy], ...
    'route_leg_index', legs, ...
    'scheduled_offset_s', offsets, ...
    'route_xy', [rx ry]);
end

function [accepted, excluded] = qc_and_enrich_rows(rawTable, layout)
n = height(rawTable);
accIdx = false(n, 1);
reasons = strings(n, 1);

tempVal = nan(n, 1);
rhVal = nan(n, 1);
detPt = nan(n, 1);
xMetric = nan(n, 1);
yMetric = nan(n, 1);
hMetric = nan(n, 1);
pubDelay = nan(n, 1);
compDelay = nan(n, 1);
totDelay = nan(n, 1);
elapsedS = nan(n, 1);
dewPoint = nan(n, 1);
discomfort = nan(n, 1);
legIndex = nan(n, 1);
schedOffset = nan(n, 1);
tsUtc = NaT(n, 1, 'TimeZone', 'UTC');
trigUtc = NaT(n, 1, 'TimeZone', 'UTC');
resUtc = NaT(n, 1, 'TimeZone', 'UTC');

hasCol = @(c) ismember(c, string(rawTable.Properties.VariableNames));
getCol = @(c) get_optional_col(rawTable, c);

runPurpose = getCol("RunPurpose");
groupId = getCol("GroupID");
roomId = getCol("RoomID");
xCol = getCol("X_m");
yCol = getCol("Y_m");
hCol = getCol("SensorHeight_m");

for i = 1:n
    sid = rawTable.StationID(i);
    rid = rawTable.RunID(i);
    st = lower(rawTable.Status(i));
    if strlength(sid) == 0 || strlength(rid) == 0
        reasons(i) = "missing_identity";
        continue;
    end
    if st ~= "success"
        reasons(i) = "non_success_status";
        continue;
    end
    tC = parse_finite_number(rawTable.Temperature_C(i));
    rh = parse_finite_number(rawTable.RH_pct(i));
    if isnan(tC) || isnan(rh) || tC < -20 || tC > 80 || rh < 0 || rh > 100
        reasons(i) = "invalid_sensor_value";
        continue;
    end
    [okTs, dtTs] = parse_iso_datetime(rawTable.Timestamp(i));
    [okTr, dtTr] = parse_iso_datetime(rawTable.Trigger_at(i));
    [okRs, dtRs] = parse_iso_datetime(rawTable.Result_at(i));
    if ~(okTs && okTr && okRs)
        reasons(i) = "invalid_timestamp";
        continue;
    end
    if dtRs < dtTr
        reasons(i) = "result_before_trigger";
        continue;
    end

    dp = parse_finite_number(rawTable.DetectionPoint(i));
    if isnan(dp)
        dp = i;
    end
    xm = parse_finite_number(xCol(i));
    ym = parse_finite_number(yCol(i));
    hm = parse_finite_number(hCol(i));
    if ~isnan(hm) && hm < 0
        reasons(i) = "negative_sensor_height";
        continue;
    end

    accIdx(i) = true;
    tempVal(i) = tC;
    rhVal(i) = rh;
    detPt(i) = dp;
    xMetric(i) = xm;
    yMetric(i) = ym;
    hMetric(i) = hm;
    tsUtc(i) = dtTs;
    trigUtc(i) = dtTr;
    resUtc(i) = dtRs;
    pubDelay(i) = seconds(dtTs - dtTr);
    compDelay(i) = seconds(dtRs - dtTs);
    totDelay(i) = seconds(dtRs - dtTr);
    dewPoint(i) = compute_dew_point(tC, rh);
    discomfort(i) = compute_discomfort_index(tC, rh);

    if ~isempty(layout)
        match = find(layout.station_ids == sid, 1);
        if ~isempty(match)
            legIndex(i) = layout.route_leg_index(match);
            schedOffset(i) = layout.scheduled_offset_s(match);
        end
    end
end

if any(accIdx)
    firstTrig = min(trigUtc(accIdx));
    elapsedS(accIdx) = seconds(tsUtc(accIdx) - firstTrig);
end

excludedMask = ~accIdx;
excluded = table( ...
    rawTable.StationID(excludedMask), ...
    rawTable.RunID(excludedMask), ...
    rawTable.Status(excludedMask), ...
    rawTable.Temperature_C(excludedMask), ...
    rawTable.RH_pct(excludedMask), ...
    rawTable.Timestamp(excludedMask), ...
    reasons(excludedMask), ...
    'VariableNames', {'StationID','RunID','Status','Temperature_C','RH_pct','Timestamp','ExclusionReason'});

accepted = table( ...
    rawTable.StationID(accIdx), ...
    rawTable.RunID(accIdx), ...
    detPt(accIdx), ...
    legIndex(accIdx), ...
    schedOffset(accIdx), ...
    tempVal(accIdx), ...
    rhVal(accIdx), ...
    dewPoint(accIdx), ...
    discomfort(accIdx), ...
    rawTable.Trigger_at(accIdx), ...
    rawTable.Timestamp(accIdx), ...
    rawTable.Result_at(accIdx), ...
    elapsedS(accIdx), ...
    pubDelay(accIdx), ...
    compDelay(accIdx), ...
    totDelay(accIdx), ...
    runPurpose(accIdx), ...
    groupId(accIdx), ...
    roomId(accIdx), ...
    xMetric(accIdx), ...
    yMetric(accIdx), ...
    hMetric(accIdx), ...
    'VariableNames', {'StationID','RunID','DetectionPoint','RouteLegIndex','ScheduledOffset_s', ...
    'Temperature_C','RH_pct','DewPoint_C','DiscomfortIndex_C','Trigger_at','Timestamp','Result_at', ...
    'ElapsedFromFirstTrigger_s','PublicationDelay_s','CompletionDelay_s','TotalDelay_s', ...
    'RunPurpose','GroupID','RoomID','X_m','Y_m','SensorHeight_m'});

if hasCol("Notes")
    notesCol = getCol("Notes");
    accepted.Notes = notesCol(accIdx);
end
end

function col = get_optional_col(T, name)
if ismember(name, string(T.Properties.VariableNames))
    col = T.(name);
else
    col = repmat("", height(T), 1);
end
end

function val = parse_finite_number(text)
if strlength(text) == 0
    val = NaN;
    return;
end
v = str2double(text);
if isempty(v) || ~isscalar(v) || ~isfinite(v) || imag(v) ~= 0
    val = NaN;
else
    val = double(v);
end
end

function [ok, dt] = parse_iso_datetime(text)
ok = false;
dt = NaT('TimeZone', 'UTC');
s = char(strtrim(text));
if isempty(s)
    return;
end
if s(end) == 'Z' || s(end) == 'z'
    s = [s(1:end-1) '+00:00'];
end
hasTz = ~isempty(regexp(s, '[+-]\d{2}:\d{2}$', 'once'));
if ~hasTz
    return;
end
% Normalize fractional seconds to exactly 6 digits when present.
tok = regexp(s, '^(?<head>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(?<frac>\d+))?(?<tz>[+-]\d{2}:\d{2})$', 'names', 'once');
if isempty(tok)
    return;
end
frac = tok.frac;
if isempty(frac)
    sNorm = [tok.head tok.tz];
    fmt = 'yyyy-MM-dd''T''HH:mm:ssXXX';
else
    if numel(frac) < 6
        frac = [frac repmat('0', 1, 6 - numel(frac))];
    else
        frac = frac(1:6);
    end
    sNorm = [tok.head '.' frac tok.tz];
    fmt = 'yyyy-MM-dd''T''HH:mm:ss.SSSSSSXXX';
end
try
    parsed = datetime(sNorm, 'InputFormat', fmt, 'TimeZone', 'UTC');
    if ~isnat(parsed)
        dt = parsed;
        ok = true;
    end
catch
end
end

function td = compute_dew_point(tC, rh)
% Magnus-Tetens approximation (Alduchov & Eskridge 1996 constants).
if rh <= 0
    td = NaN;
    return;
end
a = 17.625;
b = 243.04;
gamma = log(rh / 100.0) + (a * tC) / (b + tC);
td = (b * gamma) / (a - gamma);
end

function di = compute_discomfort_index(tC, rh)
% Thom Discomfort Index (DI, deg C).
di = tC - 0.55 * (1.0 - 0.01 * rh) * (tC - 14.5);
end

function [accepted, meta] = resolve_coordinates(accepted, layout)
n = height(accepted);
if all(isfinite(accepted.X_m) & isfinite(accepted.Y_m))
    accepted.PlotX = accepted.X_m;
    accepted.PlotY = accepted.Y_m;
    accepted.CoordinateSource = repmat("metric_csv_coordinates", n, 1);
    meta = struct( ...
        'mode', 'metric_csv_coordinates', ...
        'is_metric', true, ...
        'unit_label', 'm', ...
        'axis_x_label', 'X (m)', ...
        'axis_y_label', 'Y (m)', ...
        'layout_id', "", ...
        'note', 'Measured metric coordinates supplied in CSV.');
    return;
end

if isempty(layout)
    error('RBE:MissingCoordinates', 'CSV has missing X_m/Y_m and no route-layout.json is available.');
end

px = nan(n, 1);
py = nan(n, 1);
for i = 1:n
    match = find(layout.station_ids == accepted.StationID(i), 1);
    if isempty(match)
        error('RBE:UnknownStation', 'StationID %s not found in route layout %s.', ...
            accepted.StationID(i), layout.layout_id);
    end
    px(i) = layout.station_xy(match, 1);
    py(i) = layout.station_xy(match, 2);
end
accepted.PlotX = px;
accepted.PlotY = py;
accepted.CoordinateSource = repmat("schematic_route_layout", n, 1);
meta = struct( ...
    'mode', 'schematic_route_layout', ...
    'is_metric', false, ...
    'unit_label', 'schematic units (non-metric)', ...
    'axis_x_label', 'X (schematic route units, non-metric)', ...
    'axis_y_label', 'Y (schematic route units, non-metric)', ...
    'layout_id', layout.layout_id, ...
    'note', 'CSV X_m/Y_m are empty; station positions are plotted on the 34-point schematic route layout (non-metric).');
end

function support = compute_spatial_support(accepted, layout, coordMeta)
x = accepted.PlotX;
y = accepted.PlotY;
uniqueXY = unique([x y], 'rows', 'stable');
hullIdx = [];
hullArea = 0;
if size(uniqueXY, 1) >= 3 && rank([uniqueXY(:,1)-uniqueXY(1,1), uniqueXY(:,2)-uniqueXY(1,2)]) >= 2
    k = convhull(uniqueXY(:,1), uniqueXY(:,2));
    hullIdx = k;
    hullArea = polyarea(uniqueXY(k, 1), uniqueXY(k, 2));
end

if ~coordMeta.is_metric && ~isempty(layout)
    refXY = layout.route_xy;
else
    refXY = [x y];
end
bboxW = max(refXY(:,1)) - min(refXY(:,1));
bboxH = max(refXY(:,2)) - min(refXY(:,2));
bboxArea = max(bboxW * bboxH, 0);
ratioPct = 0;
if bboxArea > 0
    ratioPct = 100.0 * hullArea / bboxArea;
end

if height(accepted) >= 2
    stepDist = hypot(diff(x), diff(y));
    medGap = median(stepDist);
    minGap = min(stepDist);
    maxGap = max(stepDist);
else
    medGap = NaN; minGap = NaN; maxGap = NaN;
end

support = struct( ...
    'unique_points', size(uniqueXY, 1), ...
    'has_hull', ~isempty(hullIdx), ...
    'hull_xy', get_hull_xy(uniqueXY, hullIdx), ...
    'hull_area', hullArea, ...
    'bounding_box_area', bboxArea, ...
    'hull_to_bbox_percent', ratioPct, ...
    'adjacent_step_median', medGap, ...
    'adjacent_step_min', minGap, ...
    'adjacent_step_max', maxGap, ...
    'area_unit', string(coordMeta.unit_label) + "^2");
end

function xy = get_hull_xy(uniqueXY, hullIdx)
if isempty(hullIdx)
    xy = zeros(0, 2);
else
    xy = uniqueXY(hullIdx, :);
end
end

function segTable = build_segment_summary(accepted, layout)
if isempty(layout) || all(isnan(accepted.RouteLegIndex))
    segTable = table(1, height(accepted), mean(accepted.Temperature_C), mean(accepted.RH_pct), ...
        mean(accepted.PublicationDelay_s), max(accepted.PublicationDelay_s), ...
        'VariableNames', {'RouteLegIndex','ValidStations','MeanTemp_C','MeanRH_pct','MeanPubDelay_s','MaxPubDelay_s'});
    return;
end
legs = unique(accepted.RouteLegIndex(~isnan(accepted.RouteLegIndex)));
nLegs = numel(legs);
counts = zeros(nLegs, 1);
mT = zeros(nLegs, 1);
mRH = zeros(nLegs, 1);
mPub = zeros(nLegs, 1);
maxPub = zeros(nLegs, 1);
for i = 1:nLegs
    mask = accepted.RouteLegIndex == legs(i);
    counts(i) = sum(mask);
    mT(i) = mean(accepted.Temperature_C(mask));
    mRH(i) = mean(accepted.RH_pct(mask));
    mPub(i) = mean(accepted.PublicationDelay_s(mask));
    maxPub(i) = max(accepted.PublicationDelay_s(mask));
end
segTable = table(legs, counts, mT, mRH, mPub, maxPub, ...
    'VariableNames', {'RouteLegIndex','ValidStations','MeanTemp_C','MeanRH_pct','MeanPubDelay_s','MaxPubDelay_s'});
end

function summary = build_run_summary(csvPath, rawTable, accepted, excluded, coordMeta, support, segments)
runIds = unique(accepted.RunID, 'stable');
purposes = unique(accepted.RunPurpose(accepted.RunPurpose ~= ""), 'stable');
summary = struct( ...
    'schema', 'rbe201tc-recorded-run-analysis-v1', ...
    'source_csv_name', string(get_basename(csvPath)), ...
    'run_ids', runIds, ...
    'run_purposes', purposes, ...
    'total_rows', height(rawTable), ...
    'accepted_rows', height(accepted), ...
    'excluded_rows', height(excluded), ...
    'completion_rate_percent', 100.0 * height(accepted) / max(height(rawTable), 1), ...
    'coordinate_mode', string(coordMeta.mode), ...
    'coordinates_are_metric', coordMeta.is_metric, ...
    'coordinate_note', string(coordMeta.note), ...
    'temperature_C', metric_stats(accepted.Temperature_C), ...
    'humidity_pct', metric_stats(accepted.RH_pct), ...
    'dew_point_C', metric_stats(accepted.DewPoint_C), ...
    'discomfort_index_C', metric_stats(accepted.DiscomfortIndex_C), ...
    'publication_delay_s', metric_stats(accepted.PublicationDelay_s), ...
    'completion_delay_s', metric_stats(accepted.CompletionDelay_s), ...
    'total_delay_s', metric_stats(accepted.TotalDelay_s), ...
    'elapsed_span_s', max(accepted.ElapsedFromFirstTrigger_s) - min(accepted.ElapsedFromFirstTrigger_s), ...
    'spatial_support', struct( ...
        'unique_points', support.unique_points, ...
        'has_convex_hull', support.has_hull, ...
        'hull_area', support.hull_area, ...
        'bounding_box_area', support.bounding_box_area, ...
        'hull_to_bbox_percent', support.hull_to_bbox_percent, ...
        'adjacent_step_median', support.adjacent_step_median, ...
        'adjacent_step_min', support.adjacent_step_min, ...
        'adjacent_step_max', support.adjacent_step_max, ...
        'note', 'Convex hull area is geometric support only, not measured room area or prediction accuracy.'), ...
    'segment_count', height(segments), ...
    'limitations', [ ...
        "Single-run capture without multi-run repeatability variance unless additional runs are supplied."; ...
        "Timed route association depends on sensor publication delay (Timestamp - Trigger_at)."; ...
        string(coordMeta.note)]);
end

function name = get_basename(pathStr)
[~, f, ext] = fileparts(pathStr);
name = [f ext];
end

function s = metric_stats(v)
v = v(isfinite(v));
if isempty(v)
    s = struct('min', NaN, 'max', NaN, 'mean', NaN, 'median', NaN, 'std', NaN, 'is_uniform', false);
    return;
end
s = struct( ...
    'min', min(v), ...
    'max', max(v), ...
    'mean', mean(v), ...
    'median', median(v), ...
    'std', std(v), ...
    'is_uniform', (max(v) - min(v)) < 1e-12);
end

function plot_spatial_map(accepted, values, label, stem, outputDirectory, layout, coordMeta, support, uniformPad, hardBounds, anchors)
f = figure('Visible', 'off', 'Color', 'w', 'Position', [100 100 1120 760]);
cleanup = onCleanup(@() close(f)); %#ok<NASGU>
ink = [.12 .14 .18];
ax = axes(f, 'Position', [.08 .22 .78 .66], 'Color', 'w', 'XColor', ink, 'YColor', ink, ...
    'Box', 'on', 'TickDir', 'out');
hold(ax, 'on');

x = accepted.PlotX;
y = accepted.PlotY;
isUniform = (max(values) - min(values)) < 1e-12;

draw_support_surface(ax, x, y, values, support, isUniform);

if ~coordMeta.is_metric && ~isempty(layout)
    plot(ax, layout.route_xy(:,1), layout.route_xy(:,2), '-', 'Color', 'w', 'LineWidth', 2.4, 'HandleVisibility', 'off');
    plot(ax, layout.route_xy(:,1), layout.route_xy(:,2), ':', 'Color', [.20 .25 .32], 'LineWidth', 1.4, ...
        'DisplayName', 'Planned 15-turn route', 'Tag', 'PlannedRoute');
end

pts = scatter(ax, x, y, 68, values, 'filled', 'MarkerEdgeColor', 'k', 'LineWidth', 0.9, ...
    'DisplayName', 'Recorded stations', 'Tag', 'RecordedStations');
pts.DataTipTemplate.DataTipRows = [ ...
    dataTipTextRow('Station', accepted.StationID), ...
    dataTipTextRow('X', x), ...
    dataTipTextRow('Y', y), ...
    dataTipTextRow(label, values), ...
    dataTipTextRow('Pub delay (s)', accepted.PublicationDelay_s)];

% Annotate station IDs cleanly with slight offset
dxOff = 0.012 * max(max(x) - min(x), 1);
for i = 1:height(accepted)
    text(ax, x(i) + dxOff, y(i), char(accepted.StationID(i)), ...
        'FontSize', 7.5, 'Color', [.18 .22 .28], 'VerticalAlignment', 'middle');
end

axis(ax, 'equal');
grid(ax, 'on');
ax.GridAlpha = 0.14;
[xl, yl] = map_limits(x, y, layout, coordMeta);
xlim(ax, xl);
ylim(ax, yl);
xlabel(ax, coordMeta.axis_x_label);
ylabel(ax, coordMeta.axis_y_label);

if isUniform
    sub = sprintf('N = %d stations | Uniform observed value: %.2f | %s', ...
        height(accepted), values(1), coordMeta.mode);
else
    sub = sprintf('N = %d stations | Range: %.2f to %.2f (mean %.2f) | %s', ...
        height(accepted), min(values), max(values), mean(values), coordMeta.mode);
end
title(ax, {label; sub}, 'Interpreter', 'none', 'Color', ink, 'FontSize', 12);

colormap(ax, interp1(0:3, anchors, linspace(0, 3, 256)));
limits = compute_color_limits(values, uniformPad, hardBounds);
caxis(ax, limits);
bar = colorbar(ax);
bar.Color = ink;
bar.Label.String = label;
bar.Label.Interpreter = 'none';

legend(ax, 'Location', 'southoutside', 'NumColumns', 3, 'Box', 'off', 'TextColor', ink);

note1 = sprintf('Convex hull support: %.2f %s (%.1f%% of route bounding envelope). White exterior = unsampled, no extrapolation.', ...
    support.hull_area, support.area_unit, support.hull_to_bbox_percent);
if isUniform
    note2 = sprintf('Observed values are uniform (%.2f); colour axis padded for visibility. %s', values(1), coordMeta.note);
else
    note2 = coordMeta.note;
end
annotation(f, 'textbox', [.07 .02 .86 .095], 'String', {note1; note2}, ...
    'EdgeColor', 'none', 'Interpreter', 'none', 'FontSize', 9.5, 'Color', ink);

exportgraphics(f, fullfile(outputDirectory, string(stem) + ".png"), 'Resolution', 180);
savefig(f, fullfile(outputDirectory, string(stem) + ".fig"));
end

function draw_support_surface(ax, x, y, values, support, isUniform)
if ~support.has_hull
    return;
end
hull = support.hull_xy;
if isUniform
    patch(ax, 'XData', hull(:,1), 'YData', hull(:,2), 'CData', values(1), ...
        'FaceColor', 'flat', 'FaceAlpha', 0.45, 'EdgeColor', [.45 .50 .58], ...
        'LineStyle', '--', 'LineWidth', 1.0, ...
        'DisplayName', 'Convex hull support (uniform)', 'Tag', 'InterpolationSupport');
    return;
end
[uXY, ~, ic] = unique([x y], 'rows', 'stable');
uVal = accumarray(ic, values, [], @mean);
F = scatteredInterpolant(uXY(:,1), uXY(:,2), uVal, 'linear', 'none');
gx = linspace(min(hull(:,1)), max(hull(:,1)), 120);
gy = linspace(min(hull(:,2)), max(hull(:,2)), 120);
[GX, GY] = meshgrid(gx, gy);
GZ = F(GX, GY);
inHull = inpolygon(GX, GY, hull(:,1), hull(:,2));
GZ(~inHull) = NaN;
s = surf(ax, GX, GY, zeros(size(GZ)), GZ, 'EdgeColor', 'none', 'FaceAlpha', 0.72, ...
    'DisplayName', 'Linear interpolation (convex hull)', 'Tag', 'InterpolationSupport');
view(ax, 2);
uistack(s, 'bottom');
plot(ax, hull(:,1), hull(:,2), '--', 'Color', [.35 .40 .48], 'LineWidth', 1.0, 'HandleVisibility', 'off');
end

function [xl, yl] = map_limits(x, y, layout, coordMeta)
if ~coordMeta.is_metric && ~isempty(layout)
    allX = [x; layout.route_xy(:,1)];
    allY = [y; layout.route_xy(:,2)];
else
    allX = x;
    allY = y;
end
dx = max(max(allX) - min(allX), 1.0);
dy = max(max(allY) - min(allY), 1.0);
pad = 0.08 * max(dx, dy);
xl = [min(allX) - pad, max(allX) + pad * 1.4];
yl = [min(allY) - pad, max(allY) + pad];
end

function limits = compute_color_limits(values, uniformPad, hardBounds)
lo = min(values);
hi = max(values);
if (hi - lo) < 1e-12
    lo = max(hardBounds(1), lo - uniformPad);
    hi = min(hardBounds(2), hi + uniformPad);
end
limits = [lo hi];
end

function plot_thermal_indices(accepted, outputDirectory, layout, coordMeta, support)
f = figure('Visible', 'off', 'Color', 'w', 'Position', [100 100 1240 580]);
cleanup = onCleanup(@() close(f)); %#ok<NASGU>
ink = [.12 .14 .18];
t = tiledlayout(f, 1, 2, 'TileSpacing', 'compact', 'Padding', 'compact');
title(t, 'Derived Thermal Environment Indices (Mapping Extension)', 'Color', ink, 'FontWeight', 'bold');
subtitle(t, sprintf('Magnus-Tetens Dew Point & Thom Discomfort Index | %s', coordMeta.mode), 'Interpreter', 'none');

panels = { ...
    accepted.DewPoint_C, 'Dew Point (°C)', 1.0, [-inf inf], [239 224 184; 224 168 85; 191 102 35; 128 48 16]/255; ...
    accepted.DiscomfortIndex_C, 'Thom Discomfort Index (°C)', 1.0, [-inf inf], [214 232 198; 133 191 118; 56 138 72; 22 82 44]/255};

for p = 1:2
    ax = nexttile(t);
    hold(ax, 'on');
    vals = panels{p, 1};
    lbl = panels{p, 2};
    isUniform = (max(vals) - min(vals)) < 1e-12;
    draw_support_surface(ax, accepted.PlotX, accepted.PlotY, vals, support, isUniform);
    if ~coordMeta.is_metric && ~isempty(layout)
        plot(ax, layout.route_xy(:,1), layout.route_xy(:,2), ':', 'Color', [.25 .30 .38], 'LineWidth', 1.2);
    end
    scatter(ax, accepted.PlotX, accepted.PlotY, 54, vals, 'filled', 'MarkerEdgeColor', 'k', 'LineWidth', 0.8);
    axis(ax, 'equal'); grid(ax, 'on'); ax.GridAlpha = 0.14;
    [xl, yl] = map_limits(accepted.PlotX, accepted.PlotY, layout, coordMeta);
    xlim(ax, xl); ylim(ax, yl);
    xlabel(ax, coordMeta.axis_x_label); ylabel(ax, coordMeta.axis_y_label);
    title(ax, sprintf('%s (mean %.2f)', lbl, mean(vals, 'omitnan')), 'Interpreter', 'none', 'Color', ink);
    colormap(ax, interp1(0:3, panels{p, 5}, linspace(0, 3, 256)));
    caxis(ax, compute_color_limits(vals, panels{p, 3}, panels{p, 4}));
    cb = colorbar(ax); cb.Label.String = lbl; cb.Label.Interpreter = 'none';
end

exportgraphics(f, fullfile(outputDirectory, 'thermal_indices_map.png'), 'Resolution', 180);
savefig(f, fullfile(outputDirectory, 'thermal_indices_map.fig'));
end

function plot_sampling_qc_latency(accepted, excluded, summary, outputDirectory)
f = figure('Visible', 'off', 'Color', 'w', 'Position', [100 100 1180 740]);
cleanup = onCleanup(@() close(f)); %#ok<NASGU>
ink = [.12 .14 .18];
t = tiledlayout(f, 2, 1, 'TileSpacing', 'compact', 'Padding', 'compact');
title(t, sprintf('Sampling QC & Publication Latency (%d accepted / %d excluded)', ...
    height(accepted), height(excluded)), 'Color', ink, 'FontWeight', 'bold');

% Top panel: per-station publication and completion delay
ax1 = nexttile(t);
hold(ax1, 'on');
idx = 1:height(accepted);
b = bar(ax1, idx, [accepted.PublicationDelay_s, accepted.CompletionDelay_s], 'stacked', 'BarWidth', 0.72);
b(1).FaceColor = [0.20 0.49 0.78];
b(2).FaceColor = [0.85 0.45 0.18];
yline(ax1, summary.publication_delay_s.mean, '--', ...
    sprintf('Mean pub delay = %.2f s', summary.publication_delay_s.mean), ...
    'Color', [0.10 0.30 0.55], 'LineWidth', 1.2, 'LabelHorizontalAlignment', 'left');
yline(ax1, summary.publication_delay_s.median, ':', ...
    sprintf('Median = %.2f s', summary.publication_delay_s.median), ...
    'Color', [0.35 0.35 0.35], 'LineWidth', 1.1, 'LabelHorizontalAlignment', 'right');
xticks(ax1, idx);
xticklabels(ax1, accepted.StationID);
xtickangle(ax1, 45);
ylabel(ax1, 'Latency (s)');
xlabel(ax1, 'Station ID');
grid(ax1, 'on'); ax1.GridAlpha = 0.14;
legend(ax1, {'Trigger -> Publication (Timestamp - Trigger_at)', 'Publication -> Record (Result_at - Timestamp)'}, ...
    'Location', 'northwest', 'Box', 'off');
title(ax1, sprintf('DHT11 Publication Latency Range: %.3f – %.3f s', ...
    summary.publication_delay_s.min, summary.publication_delay_s.max), 'Color', ink);

% Bottom panel: elapsed timeline of Temperature and RH
ax2 = nexttile(t);
yyaxis(ax2, 'left');
plot(ax2, accepted.ElapsedFromFirstTrigger_s, accepted.Temperature_C, '-o', ...
    'Color', [0.78 0.30 0.14], 'MarkerFaceColor', [0.78 0.30 0.14], 'LineWidth', 1.4, 'MarkerSize', 5);
ylabel(ax2, 'Temperature (°C)');
ylim(ax2, compute_color_limits(accepted.Temperature_C, 1.5, [-20 80]));

yyaxis(ax2, 'right');
plot(ax2, accepted.ElapsedFromFirstTrigger_s, accepted.RH_pct, '-s', ...
    'Color', [0.04 0.52 0.43], 'MarkerFaceColor', [0.04 0.52 0.43], 'LineWidth', 1.4, 'MarkerSize', 5);
ylabel(ax2, 'Relative Humidity (%RH)');
ylim(ax2, compute_color_limits(accepted.RH_pct, 5.0, [0 100]));

xlabel(ax2, 'Elapsed Time from First Trigger (s)');
grid(ax2, 'on'); ax2.GridAlpha = 0.14;
title(ax2, sprintf('Mission Timeline (Span %.1f s | Temp %.1f °C | RH %.1f %%RH)', ...
    summary.elapsed_span_s, summary.temperature_C.mean, summary.humidity_pct.mean), 'Color', ink);

exportgraphics(f, fullfile(outputDirectory, 'sampling_qc_latency.png'), 'Resolution', 180);
savefig(f, fullfile(outputDirectory, 'sampling_qc_latency.fig'));
end

function write_json(pathStr, payload)
fid = fopen(pathStr, 'w');
if fid < 0
    error('RBE:WriteError', 'Could not write JSON: %s', pathStr);
end
cleanup = onCleanup(@() fclose(fid)); %#ok<NASGU>
bytes = unicode2native([jsonencode(payload, 'PrettyPrint', true) newline], 'UTF-8');
fwrite(fid, bytes, 'uint8');
end
