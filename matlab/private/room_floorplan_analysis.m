function [coverage, stations, mesh, reachable] = room_floorplan_analysis(survey, D, allRows, S)
% Use the surveyed geometry for both maps; never move positions to fit it.
xy = survey.reachable_boundary_m;
reachable = polyshape(xy);
in = inpolygon(D.ObservedX_m, D.ObservedY_m, xy(:,1), xy(:,2));
if any(~in)
    row = find(~in, 1);
    error('RBE:FloorplanPosition', ['Accepted observation %s/%s is outside surveyed reach. ' ...
        'Resolve the survey and position evidence; coordinates were not clipped.'], D.RunID(row), D.StationID(row));
end
in = inpolygon(S.X_m, S.Y_m, xy(:,1), xy(:,2));
if any(~in)
    error('RBE:FloorplanPosition', ['The mean position for %s falls outside surveyed reach. ' ...
        'Analyze the runs separately; coordinates were not clipped.'], S.StationID(find(~in, 1)));
end
[mesh, supportArea] = clipped_station_mesh(reachable, [S.X_m S.Y_m]);
reachableArea = survey.reachable_area_m2;
if supportArea > reachableArea * (1 + 1e-8)
    error('RBE:CoverageGeometry', 'Clipped support exceeds surveyed reachable area. Check geometry and units.');
end
supportArea = min(supportArea, reachableArea); % Only possible discrepancy is geometric roundoff.
ids = string(survey.station_ids(:));
stationXY = survey.station_xy_m;
[accepted, match] = ismember(ids, S.StationID);
verified = allRows.CalibrationSHA256 == D.CalibrationSHA256(1);
counts = zeros(numel(ids), 1);
for k = 1:numel(ids)
    counts(k) = nnz(verified & allRows.StationID == ids(k));
end
status = repmat("no_verified_event", numel(ids), 1);
status(counts > 0) = "no_accepted_point";
status(accepted) = "accepted";
ox = nan(numel(ids), 1); oy = ox; runs = zeros(numel(ids), 1); events = runs;
ox(accepted) = S.X_m(match(accepted)); oy(accepted) = S.Y_m(match(accepted));
runs(accepted) = S.N_runs(match(accepted)); events(accepted) = S.N_events(match(accepted));
stations = table(ids, stationXY(:,1), stationXY(:,2), ox, oy, counts, runs, events, status, ...
    'VariableNames', {'StationID','SurveyX_m','SurveyY_m','ObservedMeanX_m','ObservedMeanY_m', ...
    'N_verified_events','N_accepted_runs','N_accepted_events','MapStatus'});
mode = "points_only";
if ~isempty(mesh.faces)
    mode = "clipped_piecewise_linear";
end
coverage = struct('schema', 'rbe201tc-room-coverage-v1', ...
    'metric', 'geometric_interpolation_support_not_measured_area', ...
    'floorplan_id', survey.floorplan_id, 'floorplan_sha256', survey.floorplan_sha256, ...
    'survey_ref', survey.survey_ref, 'calibration', survey.calibration, ...
    'calibration_sha256', survey.calibration_sha256, 'coordinate_system', survey.coordinate_system, ...
    'route_evidence_ref', survey.route_evidence_ref, ...
    'accepted_run_ids', {cellstr(unique(D.RunID))}, 'interpolation_mode', mode, ...
    'room_area_m2', survey.room_area_m2, 'reachable_area_m2', reachableArea, ...
    'unreachable_room_area_m2', survey.room_area_m2 - reachableArea, ...
    'interpolation_support_m2', supportArea, 'reachable_without_support_m2', reachableArea - supportArea, ...
    'support_percent_of_reachable', 100 * supportArea / reachableArea, ...
    'accepted_station_count', height(S), 'surveyed_station_count', numel(ids), ...
    'no_accepted_station_count', nnz(~accepted), 'no_verified_event_station_count', nnz(counts == 0), ...
    'max_accepted_position_error_m', max(D.PositionError_m), ...
    'max_accepted_frame_offset_s', max(abs(D.FrameOffset_s)), ...
    'max_accepted_publication_delay_s', max(D.PublicationDelay_s), ...
    'sensor_height_m', mean(S.SensorHeight_m));
end

function [mesh, supportArea] = clipped_station_mesh(reachable, xy)
% Triangulate accepted station means, clip each triangle to surveyed reach,
% then retain barycentric weights for both metrics. No shaded cell can straddle
% the mask boundary. This is still not an obstacle-aware field model.
mesh = struct('vertices', zeros(0,2), 'faces', zeros(0,3), ...
    'parents', zeros(0,3), 'weights', zeros(0,3));
supportArea = 0;
if size(xy,1) < 3 || rank(xy-mean(xy,1)) < 2
    return
end
source = delaunayTriangulation(xy);
for k = 1:size(source.ConnectivityList,1)
    parents = source.ConnectivityList(k,:);
    part = intersect(reachable, polyshape(source.Points(parents,:)));
    a = area(part);
    if a <= 0
        continue
    end
    tri = triangulation(part);
    if isempty(tri.ConnectivityList)
        error('RBE:CoverageGeometry', 'Could not triangulate a positive-area clipped polygon.');
    end
    nv = size(tri.Points,1);
    w = cartesianToBarycentric(source, repmat(k,nv,1), tri.Points);
    % Intersections are within their source triangles; clamp roundoff at edges.
    w = min(1, max(0, w));
    w = w ./ sum(w,2);
    mesh.faces = [mesh.faces; tri.ConnectivityList+size(mesh.vertices,1)];
    mesh.vertices = [mesh.vertices; tri.Points];
    mesh.parents = [mesh.parents; repmat(parents,nv,1)];
    mesh.weights = [mesh.weights; w];
    supportArea = supportArea + a;
end
end
