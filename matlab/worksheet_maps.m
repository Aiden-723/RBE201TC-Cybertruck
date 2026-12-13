function out=worksheet_maps(layoutPath, pairPath, outputFolder)
% Compare two labelled workbook series by station. No physical inference.
layout=jsondecode(fileread(layoutPath));
assert(strcmp(layout.coordinate_system.name,'sketch_image_coordinates'));
ids={layout.stations.id};
assert(numel(ids)==34 && numel(unique(ids))==34);
v=layout.traced_route.vertices;
route=[[v.trace_x]' [v.trace_y]'];
xy=[[layout.stations.trace_x]' [layout.stations.trace_y]'];
lines=regexp(strtrim(fileread(pairPath)),'\r\n|\n|\r','split');
assert(numel(lines)==35 && strcmp(lines{1},'ID,AM_T_C,AM_RH_pct,PM_T_C,PM_RH_pct,delta_T_C,delta_RH_pp,timestamp_offset_s'));
T=nan(34,2); H=T;
for k=2:35
    parts=strsplit(lines{k},',','CollapseDelimiters',false);
    i=find(strcmp(ids,parts{1}));
    assert(isscalar(i) && isnan(T(i,1)) && numel(parts)==8);
    vals=cellfun(@str2double,parts(2:end));
    assert(all(isfinite(vals)) && all(vals([2 4])>=0 & vals([2 4])<=100));
    T(i,:)=vals([1 3]); H(i,:)=vals([2 4]);
    assert(abs(diff(T(i,:))-vals(5))<1e-9 && abs(diff(H(i,:))-vals(6))<1e-9);
end
out.pairs=size(T,1);
out.deltaT=mean(T(:,2)-T(:,1));
out.deltaH=mean(H(:,2)-H(:,1));
out.scope='worksheets_only';
assert(~exist(outputFolder,'file') && ~exist(outputFolder,'dir'));
[ok,msg]=mkdir(outputFolder);assert(ok,msg);
writeMap(fullfile(outputFolder,'temperature.svg'),xy,route,ids,T,'Temperature','&#176;C');
writeMap(fullfile(outputFolder,'humidity.svg'),xy,route,ids,H,'Relative humidity','% RH');
fid=fopen(fullfile(outputFolder,'summary.json'),'w');assert(fid>=0);
guard=onCleanup(@()fclose(fid)); %#ok<NASGU>
fprintf(fid,'%s\n',jsonencode(out));
end

function writeMap(path,xy,route,ids,data,name,unit)
fid=fopen(path,'w');
assert(fid>=0,'Cannot write SVG.');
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
labels={'Morning','Afternoon'};
for j=1:2
    base=99+(j-1)*314;
    fprintf(fid,'<rect x="3" y="%d" width="654" height="302" rx="7" fill="#F0F5F8"/>\n',base-34);
    fprintf(fid,'<text x="15" y="%d" font-size="16" font-weight="bold">%s worksheet</text>\n',base-13,labels{j});
    fprintf(fid,'<text x="645" y="%d" text-anchor="end" font-size="14">%d / %d entries</text>\n',base-13,sum(isfinite(data(:,j))),size(data,1));
    fprintf(fid,'<polyline fill="none" stroke="#94ACBA" stroke-linejoin="round" stroke-width="3" points="');
    fprintf(fid,'%.2f,%.2f ',[route(:,1) route(:,2)+base]');
    fprintf(fid,'"/>\n');
    for k=1:numel(ids)
        x=xy(k,1); y=xy(k,2)+base;
        dash='';
        [~,idx]=min(abs(levels-data(k,j)));
        fill=palette{keys(idx)}; stroke=fill; ink='white';
        fprintf(fid,'<circle cx="%.2f" cy="%.2f" r="12.4" fill="%s" stroke="%s" stroke-width="1.7"%s/>',x,y,fill,stroke,dash);
        fprintf(fid,'<text x="%.2f" y="%.2f" font-weight="bold" font-size="13" fill="%s" text-anchor="middle">%s</text>\n',x,y+4.6,ink,ids{k}(2:3));
    end
end
note='Station numbers follow the route. Both panels use the same colour key.';
if binned, note='Station IDs. Entries assigned to the nearest colour key. No interpolation.'; end
fprintf(fid,'<text x="8" y="703" font-size="13">%s</text></g></svg>\n',note);
end
