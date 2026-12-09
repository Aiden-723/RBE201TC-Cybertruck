function survey = read_room_floorplan(sourceFile, csvFile, expectedFingerprint)
% Read the original survey against the exact calibration used by the map importer.
[okSource, source] = fileattrib(sourceFile);
[okCSV, csv] = fileattrib(csvFile);
if ~okSource || ~isscalar(source) || source.directory || ~okCSV || ~isscalar(csv)
    error('RBE:FloorplanInput', 'Select the original floorplan JSON and a sealed timed CSV.');
end
[status, text] = run_room_checker("room_floorplan.py", ...
    ["--check", string(source.Name), "--run", string(csv.Name)], 'RBE:FloorplanChecker');
if status ~= 0
    error('RBE:FloorplanInput', '%s', strtrim(text));
end
survey = jsondecode(text);
if string(survey.calibration_sha256) ~= expectedFingerprint
    error('RBE:FloorplanInput', 'Survey calibration does not match the verified timed map inputs.');
end
end
