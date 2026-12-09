function data = read_timed_map_input(csvFile, reportFile)
% The field reviewer owns both the position rules and the sealed report schema.
[okCSV, csvInfo] = fileattrib(csvFile);
[okReport, reportInfo] = fileattrib(reportFile);
if ~okCSV || ~okReport
    data = [];
    return
end
[status, text] = run_room_checker("review_timed_positions.py", ...
    [string(csvInfo.Name), "--map-input", string(reportInfo.Name)], 'RBE:TimedPositionChecker');
if status ~= 0
    warning('RBE:TimedPositionEvidence', 'Cannot use position evidence for %s: %s', csvFile, strtrim(text));
    data = [];
    return
end
data = jsondecode(text);
end
