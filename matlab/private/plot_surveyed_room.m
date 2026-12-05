function plot_surveyed_room(S, values, label, stem, outputDirectory, survey, coverage, stations, mesh, reachable)
% Same metric XY axes, geometry and support for temperature and humidity.
f = figure('Visible','off','Color','w','Position',[100 100 1100 800]);
cleanup = onCleanup(@() close(f)); %#ok<NASGU>
ink = [.12 .12 .12];
ax = axes(f,'Position',[.09 .25 .76 .62],'Color','w','XColor',ink,'YColor',ink, ...
    'Box','on','TickDir','out');
hold(ax,'on');
reachMesh = triangulation(reachable);
patch(ax,'Faces',reachMesh.ConnectivityList,'Vertices',reachMesh.Points, ...
    'FaceColor',[.91 .91 .91],'EdgeColor','none','DisplayName','Reachable; grey = no support');
if ~isempty(mesh.faces)
    patch(ax,'Faces',mesh.faces,'Vertices',mesh.vertices, ...
        'FaceVertexCData',sum(mesh.weights .* values(mesh.parents),2), ...
        'FaceColor','interp','EdgeColor','none','Tag','InterpolationSupport', ...
        'DisplayName','Geometric interpolation support');
end
cloud = survey.wall_boundary_m;
draw_outline(ax, cloud, '-', 'Wall (surveyed)', 'SurveyedWalls');
draw_outline(ax, survey.reachable_boundary_m, '--', 'Reachable boundary (surveyed)', 'SurveyedReach');
route = survey.route_xy_m;
if ~isempty(route)
    plot(ax,route(:,1),route(:,2),'-','Color','w','LineWidth',2.2,'HandleVisibility','off');
    plot(ax,route(:,1),route(:,2),':','Color',[.12 .12 .12],'LineWidth',1.3, ...
        'DisplayName','Surveyed route reference','Tag','SurveyedRoute');
end
missing = stations(stations.MapStatus ~= "accepted",:);
if ~isempty(missing)
    absent = scatter(ax,missing.SurveyX_m,missing.SurveyY_m,42,'x', ...
        'MarkerEdgeColor',[.23 .23 .23],'LineWidth',1.15,'DisplayName','No valid sample (surveyed station)','Tag','MissingStations');
    absent.DataTipTemplate.DataTipRows = [dataTipTextRow('Station',missing.StationID), ...
        dataTipTextRow('Survey X / m',missing.SurveyX_m), dataTipTextRow('Survey Y / m',missing.SurveyY_m)];
end
points = scatter(ax,S.X_m,S.Y_m,64,values,'filled','MarkerEdgeColor','k','LineWidth',.8, ...
    'DisplayName','Accepted mean (observed probe)','Tag','AcceptedStations');
points.DataTipTemplate.DataTipRows = [dataTipTextRow('Station',S.StationID), ...
    dataTipTextRow('Observed X / m',S.X_m), dataTipTextRow('Observed Y / m',S.Y_m), ...
    dataTipTextRow(label,values), dataTipTextRow('Valid runs',S.N_runs)];
axis(ax,'equal'); grid(ax,'on'); ax.GridAlpha = .13;
low = min(cloud,[],1); high = max(cloud,[],1);
margin = .055 * max(high-low);
xlim(ax, [low(1)-margin high(1)+margin]); ylim(ax, [low(2)-margin high(2)+margin]);
xlabel(ax,'X / m'); ylabel(ax,'Y / m');
title(ax,{label; ['Survey: ' survey.floorplan_id]},'Interpreter','none','Color',ink);
legend(ax,'Location','southoutside','NumColumns',2,'Box','off','TextColor',ink);
bar = colorbar(ax); bar.Color = ink; bar.Label.String = label; bar.Label.Interpreter = 'none';
% Monotone blue: validated 250, 400, 550, 700 sequential anchors.
anchors = [132 185 243; 51 140 237; 27 100 190; 14 61 126]/255;
colormap(ax, interp1(0:3, anchors, linspace(0,3,256)));
limits = [min(values) max(values)];
if limits(1) == limits(2), limits = limits + [-.5 .5]; end
caxis(ax, limits);
if isempty(mesh.faces)
    note = 'Points only: fewer than three usable non-collinear station means. No area interpolation.';
else
    note = sprintf('Geometric support: %.3g / %.3g m^2 reachable (%.1f%%). Not measured area or prediction accuracy.', ...
        coverage.interpolation_support_m2, coverage.reachable_area_m2, coverage.support_percent_of_reachable);
end
if isempty(route)
    routeNote = 'No surveyed route supplied. ';
else
    routeNote = '';
end
annotation(f,'textbox',[.085 .028 .86 .10],'String', ...
    {note; [routeNote 'White inside walls = outside surveyed reach. No extrapolation or barrier-aware modelling.']}, ...
    'EdgeColor','none','Interpreter','none','FontSize',10,'Color',ink);
exportgraphics(f,fullfile(outputDirectory,string(stem)+".png"),'Resolution',180);
savefig(f,fullfile(outputDirectory,string(stem)+".fig"));
end

function draw_outline(ax, xy, lineStyle, name, tag)
plot(ax,xy([1:end 1],1),xy([1:end 1],2),lineStyle,'Color',[.13 .13 .13], ...
    'LineWidth',1.2,'DisplayName',name,'Tag',tag);
end
