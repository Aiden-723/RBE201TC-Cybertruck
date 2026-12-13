classdef TestWorksheetMaps < matlab.unittest.TestCase
    % All values are synthetic. No acquisition files or field observations.
    properties (Access=private)
        Layout
        Input
        Output
        Rows
    end
    methods (TestMethodSetup)
        function prepare(t)
            folder=fileparts(fileparts(mfilename('fullpath')));
            t.applyFixture(matlab.unittest.fixtures.PathFixture(folder));
            tmp=t.applyFixture(matlab.unittest.fixtures.TemporaryFolderFixture);
            t.Layout=fullfile(tmp.Folder,'layout.json');
            t.Input=fullfile(tmp.Folder,'fixture.csv');
            t.Output=fullfile(tmp.Folder,'maps');
            s.coordinate_system.name='sketch_image_coordinates';
            for k=1:34
                s.stations(k)=struct('id',sprintf('S%02d',k), ...
                    'trace_x',mod(k-1,9),'trace_y',floor((k-1)/9));
            end
            s.traced_route.vertices=s.stations;
            f=fopen(t.Layout,'w');
            fprintf(f,'%s\n',jsonencode(s));
            fclose(f);
            t.Rows=cell(34,1);
            for k=1:34
                t.Rows{k}=sprintf('S%02d,20,55,22,51,2,-4,3600',k);
            end
        end
    end
    methods (Access=private)
        function writeInput(t)
            f=fopen(t.Input,'w');
            fprintf(f,'ID,AM_T_C,AM_RH_pct,PM_T_C,PM_RH_pct,delta_T_C,delta_RH_pp,timestamp_offset_s\r\n');
            for i=1:numel(t.Rows)
                fprintf(f,'%s\r\n',t.Rows{i});
            end
            fclose(f);
        end
        function reject(t)
            t.writeInput();
            rejected=false;
            try
                worksheet_maps(t.Layout,t.Input,t.Output);
            catch err
                rejected=contains(err.identifier,'assertion') || contains(lower(err.message),'assertion');
            end
            t.verifyTrue(rejected);
            t.verifyFalse(isfolder(t.Output));
        end
    end
    methods (Test)
        function pairedMaps(t)
            % An isolated third level in each variable checks shared keys.
            t.Rows{7}='S07,20,55,21,52,1,-3,3600';
            t.Rows=flipud(t.Rows);
            t.writeInput();
            v=worksheet_maps(t.Layout,t.Input,t.Output);
            j=jsondecode(fileread(fullfile(t.Output,'summary.json')));
            t.verifyEqual(v.pairs,34);
            t.verifyEqual(j.scope,'worksheets_only');
            t.verifyEqual(j.deltaT,67/34,'AbsTol',1e-10);
            t.verifyEqual(j.deltaH,-135/34,'AbsTol',1e-10);
            for file={'temperature.svg','humidity.svg'}
                svg=fileread(fullfile(t.Output,file{1}));
                t.verifyEqual(numel(strfind(svg,'34 / 34 entries')),2);
                t.verifyEqual(numel(strfind(svg,'<polyline')),2);
                tokens=regexp(svg,'r="12.4" fill="(#[0-9A-F]+)"[^>]+/><text [^>]+>(\d\d)</text>','tokens');
                t.assertEqual(numel(tokens),68);
                for n=1:68
                    t.verifyEqual(tokens{n}{2},sprintf('%02d',mod(n-1,34)+1));
                end
                t.verifyEqual(tokens{41}{1},'#228979');
                t.verifyNotEqual(tokens{41}{1},tokens{7}{1});
                t.verifyNotEqual(tokens{41}{1},tokens{40}{1});
            end
            fprintf('WORKSHEET_MAP_CHECK synthetic=1 pairs=34 maps=2 markers=136 reordered=1\n');
        end
        function constantLevels(t)
            for k=1:34
                t.Rows{k}=sprintf('S%02d,23,50,23,50,0,0,1800',k);
            end
            t.writeInput();
            v=worksheet_maps(t.Layout,t.Input,t.Output);
            t.verifyEqual([v.deltaT v.deltaH],[0 0]);
            svg=fileread(fullfile(t.Output,'temperature.svg'));
            t.verifyEqual(numel(strfind(svg,'r="7" fill=')),1);
        end
        function manyLevels(t)
            for k=1:34
                t.Rows{k}=sprintf('S%02d,%d,60,%d,61,1,1,3600',k,k,k+1);
            end
            t.writeInput();
            worksheet_maps(t.Layout,t.Input,t.Output);
            svg=fileread(fullfile(t.Output,'temperature.svg'));
            t.verifyEqual(numel(strfind(svg,'r="7" fill=')),7);
            t.verifyTrue(contains(svg,'nearest colour key'));
        end
        function duplicateStation(t)
            t.Rows{4}=t.Rows{5};
            t.reject();
        end
        function inconsistentDifference(t)
            t.Rows{1}='S01,20,55,22,51,9,-4,3600';
            t.reject();
        end
        function invalidHumidity(t)
            t.Rows{1}='S01,20,55,22,101,2,46,3600';
            t.reject();
        end
        function missingStation(t)
            t.Rows(end)=[];
            t.reject();
        end
        function protectOutput(t)
            t.writeInput();
            worksheet_maps(t.Layout,t.Input,t.Output);
            file=fullfile(t.Output,'summary.json');
            before=fileread(file);
            t.Rows{2}='S02,20,55,24,51,4,-4,3600';
            t.writeInput();
            rejected=false;
            try
                worksheet_maps(t.Layout,t.Input,t.Output);
            catch err
                rejected=contains(err.identifier,'assertion') || contains(lower(err.message),'assertion');
            end
            t.verifyTrue(rejected);
            t.verifyEqual(fileread(file),before);
        end
    end
end
