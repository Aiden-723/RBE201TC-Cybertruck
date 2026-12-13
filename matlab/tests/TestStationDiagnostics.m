classdef TestStationDiagnostics < matlab.unittest.TestCase
    % Synthetic contract tests. No field data, no deployment or network calls.
    properties (Access=private)
        Layout
        Input
        Output
        Rows
    end
    methods (TestMethodSetup)
        function makeFixture(t)
            t.applyFixture(matlab.unittest.fixtures.PathFixture(fileparts(fileparts(mfilename('fullpath')))));
            tmp=t.applyFixture(matlab.unittest.fixtures.TemporaryFolderFixture);
            t.Layout=fullfile(tmp.Folder,'trace.json');
            t.Input=fullfile(tmp.Folder,'scheduled.csv');
            t.Output=fullfile(tmp.Folder,'diagnostic');
            trace.coordinate_system.name='sketch_image_coordinates';
            for k=1:4
                trace.stations(k)=struct('id',sprintf('S%02d',k),'trace_x',k,'trace_y',mod(k,2));
            end
            trace.traced_route.vertices=trace.stations;
            f=fopen(t.Layout,'w'); fprintf(f,'%s\n',jsonencode(trace)); fclose(f);
            t.Rows={'pass,station,status,T_C,RH_pct,log_s,publication_s,finalise_s'; ...
              'A,S01,fresh,21,61,1.5,1.4,0.1'; 'A,S02,fresh,21,61,1.6,1.5,0.1'; ...
              'A,S03,unrecorded,,,,,'; 'A,S04,fresh,21,61,1.4,1.3,0.1'; ...
              'B,S01,fresh,22,57,1.1,1,0.1'; 'B,S02,fallback,90,99,2.5,-1,3.5'; ...
              'B,S03,fresh,23,56,1.1,1,0.1'; 'B,S04,fresh,24,55,1.1,1,0.1'};
        end
    end
    methods (Access=private)
        function s=runExample(t)
            f=fopen(t.Input,'w'); fprintf(f,'%s\n',t.Rows{:}); fclose(f);
            s=station_diagnostics(t.Layout,t.Input,t.Output);
        end
    end
    methods (Test)
        function pairedOnly(t)
            s=t.runExample();
            t.verifyEqual(s.fresh,[3 3]);
            t.verifyEqual(s.cached,[0 1]);
            t.verifyEqual(s.missing,[1 0]);
            t.verifyEqual(s.paired,2);
            t.verifyEqual(s.temperatureDelta,2);
            t.verifyEqual(s.humidityDelta,-5);
            t.verifyEqual(s.meanPublicationSeconds,[1.4 1],'AbsTol',1e-8);
            for file={'temperature.svg','humidity.svg'}
                plotText=fileread(fullfile(t.Output,file{1}));
                t.verifyTrue(contains(plotText,'no distance scale'));
                t.verifyEqual(numel(strfind(plotText,'r="12.4"')),8);
            end
            t.verifyEqual(jsondecode(fileread(fullfile(t.Output,'diagnostics.json'))).paired,2);
        end
        function constantField(t)
            for k=2:numel(t.Rows)
                t.Rows{k}=regexprep(t.Rows{k},'fresh,\d+,\d+,','fresh,25,65,');
            end
            s=t.runExample();
            t.verifyEqual(s.temperatureDelta,0);
            t.verifyEqual(s.humidityDelta,0);
        end
        function duplicateID(t)
            t.Rows{3}=t.Rows{2};
            t.verifyError(@() t.runExample(),'RBE:InvalidDiagnostic');
        end
        function negativeLagNotFresh(t)
            t.Rows{7}=strrep(t.Rows{7},'fallback','fresh');
            t.verifyError(@() t.runExample(),'RBE:InvalidDiagnostic');
        end
        function keepMissingBlank(t)
            t.Rows{4}='A,S03,unrecorded,0,0,0,0,0';
            t.verifyError(@() t.runExample(),'RBE:InvalidDiagnostic');
        end
        function noOverwrite(t)
            t.runExample();
            t.verifyError(@() t.runExample(),'RBE:InvalidDiagnostic');
        end
    end
end
