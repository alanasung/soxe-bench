% NEVER RUN IN MATLAB. Written from the documented behaviour of loadlibrary and
% calllib without a MATLAB licence to try it on. tests/test_abi.py checks only
% that every calllib below names a function in include/soxedaq.h and passes the
% right number of arguments. Expect to fix something on first use.
%
%   d = SoxeDaq('/path/to/soxe-bench', 1);      % build the library first: make
%   in = d.task();
%   d.addInput(in, 0, 0, 10, 1, 0);             % top five cells, volts
%   d.addInput(in, 2, 0, 5, 0.5, 0);            % stack current, amperes
%   d.clock(in, 10, 'SAMPLE_CONTINUOUS', 100);
%   d.start(in);
%   x = d.read(in, 5, 2, 1.0);                  % 5 scans of 2 channels
%   delete(d);
classdef SoxeDaq < handle
    properties (Constant, Access = private)
        Lib = 'libsoxedaq'
    end
    properties (SetAccess = private)
        Device = int32(0)
    end

    methods
        function obj = SoxeDaq(root, seed)
            if ~libisloaded(obj.Lib)
                if ismac, ext = 'dylib'; else, ext = 'so'; end
                loadlibrary(fullfile(root, 'build', [obj.Lib '.' ext]), ...
                    fullfile(root, 'include', 'soxedaq.h'), 'alias', obj.Lib);
            end
            [code, obj.Device] = calllib(obj.Lib, 'sxd_open', int32(seed), int32(0));
            obj.check(code);
        end

        function delete(obj)
            if obj.Device ~= 0
                calllib(obj.Lib, 'sxd_close', obj.Device);
                obj.Device = int32(0);
            end
        end

        function h = task(obj)
            [code, h] = calllib(obj.Lib, 'sxd_task_create', obj.Device, int32(0));
            obj.check(code);
        end

        function addInput(obj, h, line, lo, hi, slope, offset)
            obj.check(calllib(obj.Lib, 'sxd_add_ai', h, int32(line), lo, hi, slope, offset));
        end

        function addOutput(obj, h, line, lo, hi, slope, offset)
            obj.check(calllib(obj.Lib, 'sxd_add_ao', h, int32(line), lo, hi, slope, offset));
        end

        function clock(obj, h, rate, mode, samples)
            obj.check(calllib(obj.Lib, 'sxd_set_clock', h, rate, obj.constant(mode), int32(samples)));
        end

        function readPolicy(obj, h, position, overwrite)
            obj.check(calllib(obj.Lib, 'sxd_set_read_policy', h, obj.constant(position), int32(overwrite)));
        end

        function start(obj, h)
            obj.check(calllib(obj.Lib, 'sxd_task_start', h));
        end

        function stop(obj, h)
            obj.check(calllib(obj.Lib, 'sxd_task_stop', h));
        end

        function x = read(obj, h, scans, channels, timeout)
            % Rows are scans, columns are channels. The C side interleaves
            % channels, which is column-major for a channels-by-scans array.
            room = scans * channels;
            data = libpointer('doublePtr', zeros(1, room));
            [code, ~, got] = calllib(obj.Lib, 'sxd_read', h, int32(scans), timeout, data, int32(room), int32(0));
            obj.check(code);
            flat = data.Value;
            x = reshape(flat(1:double(got) * channels), channels, []).';
        end

        function write(obj, h, values)
            obj.check(calllib(obj.Lib, 'sxd_write', h, double(values(:).'), int32(numel(values))));
        end

        function armWatchdog(obj, timeout, volts, use)
            obj.check(calllib(obj.Lib, 'sxd_watchdog_arm', obj.Device, timeout, double(volts(:).'), ...
                int32(use(:).'), int32(numel(volts))));
        end

        function kick(obj)
            obj.check(calllib(obj.Lib, 'sxd_watchdog_kick', obj.Device));
        end

        function reconnect(obj)
            obj.check(calllib(obj.Lib, 'sxd_reconnect', obj.Device));
        end

        function advance(obj, seconds) % emulator only: real hardware keeps its own time
            obj.check(calllib(obj.Lib, 'sxd_sim_advance', obj.Device, seconds));
        end
    end

    methods (Access = private)
        function value = constant(obj, name)
            [code, ~, value] = calllib(obj.Lib, 'sxd_constant', name, int32(0));
            obj.check(code);
        end

        function check(obj, code)
            if code == 0, return, end
            [~, name] = calllib(obj.Lib, 'sxd_error_name', code, blanks(64), int32(64));
            [~, text] = calllib(obj.Lib, 'sxd_last_error', blanks(256), int32(256));
            id = strrep(strtrim(name), 'ERR_', '');
            error(['SoxeDaq:' id], '%s', strtrim(text));
        end
    end
end
