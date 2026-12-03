function data = read_timed_map_input(csvFile, reportFile)
% The field reviewer owns both the position rules and the sealed report schema.
root = fileparts(fileparts(fileparts(mfilename('fullpath'))));
if ispc, python = "python"; else, python = "python3"; end
[okCSV, csvInfo] = fileattrib(csvFile);
[okReport, reportInfo] = fileattrib(reportFile);
if ~okCSV || ~okReport
    data = [];
    return
end
args = java.util.ArrayList();
for a = [python, "-B", "-E", "-s", fullfile(string(root),"tools","review_timed_positions.py"), ...
        string(csvInfo.Name), "--map-input", string(reportInfo.Name)]
    args.add(java.lang.String(char(a)));
end
% Pass argv directly: raw data directories can contain quotes or shell metacharacters.
builder = java.lang.ProcessBuilder(args);
builder.redirectErrorStream(true);
try
    proc = builder.start();
catch err
    error('RBE:TimedPositionChecker', 'Cannot start %s for the timed position check: %s', python, err.message);
end
scanner = java.util.Scanner(proc.getInputStream(), 'UTF-8');
cleanup = onCleanup(@() scanner.close()); %#ok<NASGU>
scanner.useDelimiter('\A');
text = '';
if scanner.hasNext(), text = char(scanner.next()); end
if proc.waitFor() ~= 0
    warning('RBE:TimedPositionEvidence', 'Cannot use position evidence for %s: %s', csvFile, strtrim(text));
    data = [];
    return
end
data = jsondecode(text);
end
