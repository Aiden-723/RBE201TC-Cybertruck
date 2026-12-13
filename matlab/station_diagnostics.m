function out = station_diagnostics(layoutPath, schedulePath, outputFolder)
%STATION_DIAGNOSTICS Compare two diagnostic passes on a non-metric trace.
% Usage: station_diagnostics('route-layout.json','scheduled.csv','new-dir')
% Input is an audit table, never a replacement for the sealed raw data.
% Required header is shown below. One row for each pass (A,B) and station.
% Layout uses the coordinate-free trace in the console repository.
% Plain UTF-8 CSV, no quotes. Does not qualify, interpolate or re-label
% observations as physical positions. map_room remains the formal workflow.
% Compatible with base MATLAB and GNU Octave. Vector output requires no GUI.

layout = jsondecode(fileread(layoutPath));
require(strcmp(layout.coordinate_system.name,'sketch_image_coordinates'), ...
    'This renderer only accepts a non-metric route sketch.');
ids = {layout.stations.id};
n = numel(ids);
require(n>=2 && numel(unique(ids))==n, 'Station IDs must be unique.');
for k=1:n
    require(~isempty(regexp(ids{k},'^S[0-9][0-9]$','once')), 'Station ID must be S followed by two digits.');
end
xy = [[layout.stations.trace_x]' [layout.stations.trace_y]'];
v = layout.traced_route.vertices;
route = [[v.trace_x]' [v.trace_y]'];
require(all(isfinite([xy(:);route(:)])) && all(max(route)-min(route)>0),'Invalid trace.');
raw = regexp(strtrim(fileread(schedulePath)), '\r\n|\n|\r','split');
require(strcmp(raw{1},'pass,station,status,T_C,RH_pct,log_s,publication_s,finalise_s'), ...
    'Unexpected scheduled data header.');
require(numel(raw)==1+2*n,'Require one record per planned station per pass.');
seen = false(n,2);
valid = false(n,2);
fallback = false(n,2);
T = nan(n,2); H = T; delay = T;
for k=2:numel(raw)
    parts = strsplit(raw{k},',','CollapseDelimiters',false);
    require(numel(parts)==8, 'Wrong field count.');
    i = find(strcmp(ids,parts{2}));
    j = find(strcmp({'A','B'},parts{1}));
    require(isscalar(i) && isscalar(j) && ~seen(i,j), 'Unknown or duplicate station/pass.');
    seen(i,j) = true;
    if strcmp(parts{3},'unrecorded')
        require(all(cellfun(@isempty,parts(4:end))),'Missing stations must have blank numbers.');
        continue
    end
    vals=cellfun(@str2double,parts(4:end));
    require(all(isfinite(vals)) && isreal(vals) && vals(2)>=0 && vals(2)<=100 && ...
        vals(3)>=0 && vals(5)>=0 && abs(vals(3)-vals(4)-vals(5))<=0.002, ...
        'Invalid reading or delay decomposition.');
    if strcmp(parts{3},'fallback')
        require(vals(4)<=0,'Cache flag conflicts with timestamp.');
        fallback(i,j)=true;
        continue
    end
    require(strcmp(parts{3},'fresh') && vals(4)>0,'Fresh publication must follow trigger.');
    valid(i,j)=true;
    T(i,j)=vals(1); H(i,j)=vals(2); delay(i,j)=vals(4);
end
require(all(seen(:)) && all(sum(valid,1)>0),'Need fresh observations in both passes.');
both=all(valid,2);
out.fresh=sum(valid,1);
out.cached=sum(fallback,1);
out.missing=sum(~valid & ~fallback,1);
out.paired=sum(both);
out.temperatureDelta=mean(T(both,2)-T(both,1));
out.humidityDelta=mean(H(both,2)-H(both,1));
out.meanPublicationSeconds=[mean(delay(valid(:,1),1)),mean(delay(valid(:,2),2))];
out.coordinates='sketch_only';
require(~exist(outputFolder,'file') && ~exist(outputFolder,'dir'),'Choose a new output directory.');
[ok,msg]=mkdir(outputFolder);
require(ok,msg);
writeMap(fullfile(outputFolder,'temperature.svg'),xy,route,ids,T,fallback,'Temperature','&#176;C');
writeMap(fullfile(outputFolder,'humidity.svg'),xy,route,ids,H,fallback,'Relative humidity','% RH');
fid=fopen(fullfile(outputFolder,'diagnostics.json'),'w');
require(fid>=0,'Cannot write summary.');
closer = onCleanup(@() fclose(fid)); %#ok<NASGU>
fprintf(fid,'%s\n',jsonencode(out));
end

function require(ok,msg)
if ~ok
    error('RBE:InvalidDiagnostic','%s',msg);
end
end

function writeMap(path,xy,route,ids,data,cache,name,unit)
fid=fopen(path,'w');
require(fid>=0,'Cannot write SVG.');
cleanup=onCleanup(@() fclose(fid)); %#ok<NASGU>
% Keep the original display aspect ratio. Centred in a 620 x 254 viewport.
allpts=[xy;route];
lo=min(allpts); hi=max(allpts); midpoint=(lo+hi)/2;
scale=min([592,246]./(hi-lo));
route=(route-midpoint)*scale+[330,123];
xy=(xy-midpoint)*scale+[330,123];
levels=unique(data(isfinite(data)));
binned=numel(levels)>7;
if binned
    levels=linspace(min(levels),max(levels),7);
end
palette={'#253965','#225E84','#137F91','#228979','#667D34','#AC5E16','#A53927'};
keys=round(linspace(1,numel(palette),numel(levels)));
if isscalar(levels), keys=2; end
fprintf(fid,'<svg xmlns="http://www.w3.org/2000/svg" width="660" height="712" viewBox="0 0 660 712">\n');
fprintf(fid,'<rect width="660" height="712" fill="#FFFFFF"/><g font-family="DejaVu Sans,Arial,sans-serif" fill="#192F42">\n');
fprintf(fid,'<text x="9" y="21" font-size="19" font-weight="bold">%s (%s)</text>\n',name,unit);
fprintf(fid,'<text x="650" y="20" text-anchor="end" font-size="14">Planned positions &#183; no distance scale</text>\n');
for k=1:numel(levels)
    x=12+(k-1)*min(88,398/numel(levels));
    fprintf(fid,'<circle cx="%.2f" cy="45" r="7" fill="%s"/><text x="%.2f" y="50" font-size="14">%.3g</text>\n',x,palette{keys(k)},x+11,levels(k));
end
fprintf(fid,'<circle cx="437" cy="45" r="7" stroke="#AC5E16" stroke-width="2" fill="white"/><text x="450" y="50" font-size="14">Cached</text>\n');
fprintf(fid,'<circle cx="541" cy="45" r="7" stroke="#657484" stroke-width="2" stroke-dasharray="4 2" fill="white"/><text x="553" y="50" font-size="14">Unrecorded</text>\n');
labels={'A','B'};
for j=1:2
    base=99+(j-1)*314;
    fprintf(fid,'<rect x="3" y="%d" width="654" height="302" rx="7" fill="#F0F5F8"/>\n',base-34);
    fprintf(fid,'<text x="15" y="%d" font-size="16" font-weight="bold">Pass %s</text>\n',base-13,labels{j});
    fprintf(fid,'<text x="645" y="%d" text-anchor="end" font-size="14">%d / %d fresh</text>\n',base-13,sum(isfinite(data(:,j))),size(data,1));
    fprintf(fid,'<polyline fill="none" stroke="#94ACBA" stroke-linejoin="round" stroke-width="3" points="');
    fprintf(fid,'%.2f,%.2f ',[route(:,1) route(:,2)+base]');
    fprintf(fid,'"/>\n');
    for k=1:numel(ids)
        x=xy(k,1); y=xy(k,2)+base;
        dash='';
        if isfinite(data(k,j))
            [~,idx]=min(abs(levels-data(k,j)));
            fill=palette{keys(idx)}; stroke=fill; ink='white';
        elseif cache(k,j)
            fill='white'; stroke='#AC5E16'; ink=stroke;
        else
            fill='white'; stroke='#657484'; ink=stroke; dash=' stroke-dasharray="4 2"';
        end
        fprintf(fid,'<circle cx="%.2f" cy="%.2f" r="12.4" fill="%s" stroke="%s" stroke-width="1.7"%s/>',x,y,fill,stroke,dash);
        fprintf(fid,'<text x="%.2f" y="%.2f" font-weight="bold" font-size="13" fill="%s" text-anchor="middle">%s</text>\n',x,y+4.6,ink,ids{k}(2:3));
    end
end
note='Numbers indicate station IDs. Colours show fresh readings only. No interpolation.';
if binned, note='Station IDs. Fresh readings assigned to the nearest colour key. No interpolation.'; end
fprintf(fid,'<text x="8" y="703" font-size="13">%s</text></g></svg>\n',note);
end
