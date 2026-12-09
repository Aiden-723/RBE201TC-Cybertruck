function [status, text] = run_room_checker(script, scriptArgs, errorID)
% Pass argv directly: Windows and Unix paths can contain shell metacharacters.
root = fileparts(fileparts(fileparts(mfilename('fullpath'))));
if ispc, python = "python"; else, python = "python3"; end
args = java.util.ArrayList();
for a = [python, "-I", "-B", "-X", "utf8", fullfile(string(root),"tools",script), scriptArgs]
    args.add(java.lang.String(char(a)));
end
builder = java.lang.ProcessBuilder(args);
builder.redirectErrorStream(true);
try
    proc = builder.start();
catch err
    error(errorID, 'Cannot start %s for %s: %s', python, script, err.message);
end
scanner = java.util.Scanner(proc.getInputStream(), 'UTF-8');
cleanup = onCleanup(@() scanner.close()); %#ok<NASGU>
scanner.useDelimiter('\A');
text = '';
if scanner.hasNext(), text = char(scanner.next()); end
status = proc.waitFor();
end
