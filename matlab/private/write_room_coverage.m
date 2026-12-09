function write_room_coverage(path, coverage)
[fid, message] = fopen(path, 'w');
if fid == -1
    error('RBE:CoverageWrite', 'Cannot write coverage JSON: %s', message);
end
cleanup = onCleanup(@() fclose(fid)); %#ok<NASGU>
bytes = unicode2native([jsonencode(coverage) newline], 'UTF-8');
if fwrite(fid, bytes, 'uint8') ~= numel(bytes)
    error('RBE:CoverageWrite', 'Could not write the complete coverage JSON.');
end
end
