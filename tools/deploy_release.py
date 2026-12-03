#!/usr/bin/env python3
"""Build a commit-pinned monitor package, or operate it on the existing RDK.

No SSH configuration, device I/O, HTTP writes, or systemd unit installation.
Run board modes locally on the board as the existing monitor user.
"""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import http.client
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile


RDK_ROOT = Path('/home/sunrise/rbe201tc-sensor-studio')
SENSOR_STATE = '/dev/shm/rbe201tc-sensor-studio'
MONITOR = 'rbe201tc-monitor.service'
SENSORS = 'rbe201tc-sensors.service'
RECONNECT = 'rbe201tc-motor-reconnect.service'
PYTHON = '/usr/bin/python3'
SYSTEMCTL = '/usr/bin/systemctl'
MANIFEST = 'release-manifest.json'
NATIVE = 'backend/native/dht11_server'
WORKER = 'backend/hardware_worker.py'
ROUTE = 'deploy/imu_route.json'
LAYOUT = 'frontend/route-layout.json'
LAUNCHER = 'deploy/start_monitor.py'
WEB = 'frontend/index.html'
REQUIRED = {WORKER, ROUTE, LAYOUT, LAUNCHER, WEB, 'backend/server.py',
            'backend/station_calibration.py', 'backend/timed_acquisition.py',
            'frontend/acquisition.js', 'frontend/route-map.js'}
STATIONS = [f'S{i:02d}' for i in range(1, 35)]
TURNS = ['left', 'left', 'right', 'right'] * 3 + ['left', 'left', 'right']
HEX = re.compile(r'[0-9a-f]{40}')
SHA = re.compile(r'[0-9a-f]{64}')
RELEASE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
MAX_PACKAGE = 32 * 1024 * 1024
MAX_FILE = 8 * 1024 * 1024
SCHEMA = 'rbe201tc-monitor-release-v1'


class DeployError(RuntimeError):
    pass


class NotIdle(DeployError):
    pass


@dataclass(frozen=True)
class Inspection:
    release: Path
    monitor_id: str
    sensors_id: str
    drive_commands: int


def require(condition, message, error=DeployError):
    if not condition:
        raise error(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True) + '\n').encode('utf-8')


def object_json(data):
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError('duplicate JSON key')
        return result

    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=pairs)
    except (UnicodeError, ValueError, RecursionError):
        raise DeployError('expected a valid UTF-8 JSON object') from None
    require(isinstance(value, dict), 'expected a JSON object')
    return value


def allowed(name):
    return (name in (ROUTE, LAUNCHER) or
            re.fullmatch(r'backend/[A-Za-z0-9_]+\.py', name) is not None or
            re.fullmatch(r'frontend/[A-Za-z0-9_-]+\.(html|js|css|json|jpg|jpeg|png|svg|webp)', name) is not None)


def check_manifest(manifest):
    require(set(manifest) == {'schema', 'commit', 'files'} and manifest['schema'] == SCHEMA,
            'invalid release manifest schema')
    commit, hashes = manifest['commit'], manifest['files']
    require(isinstance(commit, str) and HEX.fullmatch(commit), 'invalid manifest commit')
    require(isinstance(hashes, dict) and REQUIRED <= hashes.keys() and len(hashes) <= 256 and
            all(allowed(name) and isinstance(sha, str) and SHA.fullmatch(sha) for name, sha in hashes.items()),
            'invalid or incomplete runtime file list')


def release_contract(files):
    route, layout = object_json(files[ROUTE]), object_json(files[LAYOUT])
    require(route.get('controller') == 'track_imu' and route.get('turns') == TURNS and
            route.get('final_sharp_right') is True, 'release does not contain the approved 15-turn track_imu route')
    stations = layout.get('stations')
    require(layout.get('sampling_method') == 'timed_route' and isinstance(layout.get('layout_id'), str) and
            layout['layout_id'] and isinstance(stations, list) and
            [p.get('id') if isinstance(p, dict) else None for p in stations] == STATIONS,
            'release does not contain the ordered 34-station timed layout')
    return layout['layout_id']


def git(repo, *args):
    try:
        return subprocess.run(['git', '--no-replace-objects', '-C', str(repo), *args], check=True,
                              capture_output=True, timeout=30).stdout
    except (subprocess.SubprocessError, OSError):
        raise DeployError(f'git {args[0]} failed; use a local checkout with the requested commit') from None


def build(repo, ref, output):
    commit = git(repo, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}').decode('ascii').strip()
    files = {}
    for entry in git(repo, 'ls-tree', '-rz', '--full-tree', commit, 'backend', 'frontend', 'deploy').split(b'\0'):
        if not entry:
            continue
        info, raw = entry.split(b'\t', 1)
        name = raw.decode('utf-8', errors='replace')
        if allowed(name):
            mode, kind, oid = info.decode('ascii').split()
            require(kind == 'blob' and mode in ('100644', '100755'), f'not a tracked regular file: {name}')
            files[name] = git(repo, 'cat-file', 'blob', oid)
    manifest = {'schema': SCHEMA, 'commit': commit, 'files': {name: digest(data) for name, data in files.items()}}
    check_manifest(manifest)
    release_contract(files)
    require(all(len(data) <= MAX_FILE for data in files.values()), 'runtime file is too large')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, data in sorted({**files, MANIFEST: json_bytes(manifest)}.items()):
            item = zipfile.ZipInfo(name)  # Fixed 1980 timestamp, no platform-dependent permissions.
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(item, data)
    data = buffer.getvalue()
    require(len(data) <= MAX_PACKAGE, 'release package is too large')
    with output.open('xb') as stream:
        stream.write(data)
    return {'commit': commit, 'sha256': digest(data), 'file_count': len(files), 'package': str(output)}


def read_package(path, expected_sha):
    require(isinstance(expected_sha, str) and SHA.fullmatch(expected_sha), 'supply the 64-character package SHA-256')
    with path.open('rb') as stream:
        data = stream.read(MAX_PACKAGE + 1)
    require(len(data) <= MAX_PACKAGE and digest(data) == expected_sha, 'package size or SHA-256 mismatch')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            names = {item.filename for item in entries}
            require(len(names) == len(entries) <= 257 and MANIFEST in names and
                    sum(item.file_size for item in entries) <= MAX_PACKAGE and
                    all(not item.is_dir() and item.orig_filename == item.filename and
                        stat.S_ISREG(item.external_attr >> 16) and item.compress_type == zipfile.ZIP_STORED and
                        item.file_size == item.compress_size <= MAX_FILE for item in entries), 'invalid ZIP members')
            manifest = object_json(archive.read(MANIFEST))
            check_manifest(manifest)
            require(names == manifest['files'].keys() | {MANIFEST}, 'ZIP contents differ from manifest')
            files = {name: archive.read(name) for name in manifest['files']}
    except (zipfile.BadZipFile, RuntimeError, EOFError, NotImplementedError) as exc:
        if isinstance(exc, DeployError):
            raise
        raise DeployError('invalid or unreadable release ZIP') from None
    for name, sha in manifest['files'].items():
        require(digest(files[name]) == sha, f'file SHA-256 mismatch: {name}')
    release_contract(files)
    return manifest, files


def idle(control, capture):
    def zero(values):
        return isinstance(values, list) and len(values) == 4 and all(type(v) is int and v == 0 for v in values)

    autonomy = control.get('autonomy')
    require(control.get('enabled') is True and control.get('armed') is False and
            control.get('state') == 'stopped' and 'fault' in control and control['fault'] is None and
            zero(control.get('outputs')) and zero(control.get('requested_outputs')) and
            isinstance(autonomy, dict) and autonomy.get('running') is False,
            'control is not explicitly disarmed and at zero output', NotIdle)
    flags = ('busy', 'committing', 'closing', 'marker_running', 'timed_preparing', 'timed_running')
    ids = ('active_run_id', 'timed_prepared_run_id', 'operation')
    require(capture.get('enabled') is True and all(capture.get(key) is False for key in flags) and
            all(key in capture and capture[key] is None for key in ids),
            'capture is open, busy, or its state is unknown', NotIdle)
    drive = control.get('drive_commands_sent')
    require(type(drive) is int and drive >= 0, 'control drive counter is unknown', NotIdle)
    return drive


def switch(ops, before, target, require_release):
    require(ops.inspect() == before, 'monitor, sampler, release, or drive counter changed; nothing switched')
    ops.stop()  # Deliberately outside recovery: no pointer change unless inactivity was confirmed.
    try:
        ops.activate(target)
        ops.start()
        return ops.verify(target, before.sensors_id, require_release)
    except (DeployError, OSError, KeyboardInterrupt) as exc:
        try:
            ops.recover_stop()
            ops.activate(before.release)
            ops.start()
            ops.verify(before.release, before.sensors_id, False)
        except (DeployError, OSError, KeyboardInterrupt) as recovery:
            raise DeployError(f'switch failed ({exc}); recovery not verified ({recovery}); '
                              f'manual inspection required; previous directory: {before.release}') from None
        raise DeployError(f'switch failed ({exc}); previous release restored and verified: {before.release}') from None


def apply_release(ops, manifest, files):
    before = ops.inspect()
    target = ops.stage(manifest, files, before.release)
    require(target != before.release, 'this release is already selected; use --check to inspect it')
    return switch(ops, before, target, True)


def regular(path):
    require(stat.S_ISREG(path.lstat().st_mode) and path.parent.resolve() == path.parent,
            f'not a regular release file: {path.name}')
    with path.open('rb') as stream:
        data = stream.read(MAX_FILE + 1)
    require(len(data) <= MAX_FILE, f'release file too large: {path.name}')
    return data


def native_binary(release):
    path = release / NATIVE
    data = regular(path)
    require(data.startswith(b'\x7fELF') and os.access(path, os.X_OK), 'missing executable board-local DHT helper')
    return data


def check_python(files):
    for name, source in files.items():
        if name.endswith('.py'):
            try:
                compile(source, name, 'exec')  # Parse only; never import or execute package code.
            except (ValueError, SyntaxError) as exc:
                raise DeployError(f'incompatible Python source: {name}') from exc


class Rdk:
    """Adapter for the existing board layout, not a first-install provisioning tool."""

    def __init__(self, root=RDK_ROOT):
        self.root = root
        self.releases = root / 'releases'
        self.current = root / 'readonly-current'
        self.experiments = root / 'experiments'
        self.sensors_id = None
        self.attempted = None
        self.started_id = None
        self.last = None
        self.report = None

    def check_host(self):
        if sys.platform != 'linux':
            raise DeployError('board operations must run directly on the RDK X5')
        import pwd
        require(os.geteuid() != 0 and pwd.getpwuid(os.geteuid()).pw_name == 'sunrise',
                'run the script as sunrise, not with sudo')
        model = Path('/proc/device-tree/model')
        require(model.is_file() and b'RDK X5' in model.read_bytes(), 'board model is not RDK X5')
        require(self.releases.resolve() == self.releases and self.releases.is_dir(),
                'expected a real releases directory')
        for path in (self.experiments, self.root / 'line-trials'):
            require(path.is_dir() and not path.resolve().is_relative_to(self.releases),
                    f'expected persistent {path.name} outside the release directories')

    @contextmanager
    def exclusive(self):
        import fcntl
        # Lock the existing directory inode: an unsafe/active preflight creates no files.
        fd = os.open(self.releases, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise DeployError('another release operation is running') from None
            yield
        finally:
            os.close(fd)

    def target(self, name):
        require(RELEASE_NAME.fullmatch(name), 'choose a retained release directory name, not a path')
        target = self.releases / name
        require(target.is_dir() and not target.is_symlink() and target.resolve() == target,
                'release target is not a direct real directory under releases')
        return target

    def selected(self):
        require(self.current.is_symlink(), 'readonly-current must be a release symlink')
        linked = self.current.readlink()
        if not linked.is_absolute():
            linked = self.root / linked
        require(linked.parent == self.releases, 'readonly-current must point directly into releases')
        return self.target(linked.name)

    def release_info(self, release):
        manifest_path = release / MANIFEST
        if not manifest_path.exists() and not manifest_path.is_symlink() and not release.name.startswith('git-'):
            return {'kind': 'legacy', 'directory': release.name, 'commit': None}
        saved = object_json(regular(manifest_path))
        native_sha = saved.pop('board_dht_helper_sha256', None)
        check_manifest(saved)
        require(release.name == 'git-' + saved['commit'], 'installed directory and commit do not match')
        paths = {*saved['files'], MANIFEST, NATIVE}
        dirs = {p.as_posix() for name in paths for p in Path(name).parents if p != Path('.')}
        found = set()
        for parent, subdirs, names in os.walk(release):
            for dirname in subdirs:
                directory = Path(parent) / dirname
                require(not directory.is_symlink() and directory.relative_to(release).as_posix() in dirs,
                        'unexpected directory in installed release')
            for name in names:
                path = Path(parent) / name
                rel = path.relative_to(release).as_posix()
                require(rel in paths, 'unexpected file in installed release')
                found.add(rel)
        require(found == paths, 'installed runtime file list is incomplete')
        for name, expected in saved['files'].items():
            require(digest(regular(release / name)) == expected, f'installed file SHA-256 mismatch: {name}')
        require(native_sha == digest(native_binary(release)), 'installed DHT helper SHA-256 mismatch')
        return {'kind': 'packaged', 'directory': release.name, 'commit': saved['commit'],
                'board_dht_helper_sha256': native_sha}

    def compatible(self, previous, worker):
        require(regular(previous / WORKER) == worker,
                'sampler source differs; this tool cannot change the running sampler or its future restart')
        return native_binary(previous)

    def candidate(self, manifest, files, previous):
        check_python(files)
        binary = self.compatible(previous, files[WORKER])
        name = 'git-' + manifest['commit']
        target = self.releases / name
        installed = {**manifest, 'board_dht_helper_sha256': digest(binary)}
        if target.exists() or target.is_symlink():
            self.release_info(self.target(name))
            require(object_json(regular(target / MANIFEST)) == installed,
                    'existing release differs; no files were overwritten')
        return target, installed, binary

    def stage(self, manifest, files, previous):
        target, expected, binary = self.candidate(manifest, files, previous)
        if target.exists():
            return target
        temporary = Path(tempfile.mkdtemp(prefix='.stage-', dir=self.releases))
        try:
            for path, data in {**files, MANIFEST: json_bytes(expected), NATIVE: binary}.items():
                destination = temporary / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
                destination.chmod(0o755 if path == NATIVE else 0o644)
            temporary.chmod(0o755)  # The root-owned sampler can resolve the future helper.
            os.rename(temporary, target)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        self.release_info(target)
        return target

    @staticmethod
    def systemctl(*args, privileged=False):
        command = ['/usr/bin/sudo', '-n'] if privileged else []
        command += [SYSTEMCTL, '--system', '--no-pager', *args]
        try:
            return subprocess.run(command, check=True, capture_output=True, encoding='utf-8',
                                  env={**os.environ, 'LC_ALL': 'C'}, timeout=25).stdout
        except (OSError, ValueError, subprocess.SubprocessError):
            raise DeployError(f'systemctl {args[0]} failed or timed out; check the unit state locally') from None

    def unit(self, name, fields):
        text = self.systemctl('show', '--all', '--property=' + ','.join(fields), name)
        return dict(line.split('=', 1) for line in text.splitlines() if '=' in line)

    def check_jobs(self, *, recovery=False):
        jobs = {row.split()[1] for row in self.systemctl('list-jobs', '--no-legend').splitlines()
                if len(row.split()) >= 2}
        monitored = {RECONNECT, SENSORS} if recovery else {RECONNECT, SENSORS, MONITOR}
        require(not jobs & monitored and self.unit(RECONNECT, ('ActiveState',)).get('ActiveState') == 'inactive',
                'systemd has a competing monitor, reconnect, or sensor operation')

    def service(self, name):
        unexpected = ('ExecStartPre', 'ExecStartPost', 'ExecStop', 'ExecStopPost', 'ExecCondition',
                      'RootDirectory', 'RootImage')
        fields = ('LoadState', 'ActiveState', 'SubState', 'MainPID', 'InvocationID', 'User',
                  'WorkingDirectory', 'ExecStart', 'KillMode', *unexpected)
        data = self.unit(name, fields)
        if name == MONITOR:
            user = 'sunrise'
            argv = f'{PYTHON} -B -u {LAUNCHER}'
        else:
            user = 'root'
            argv = f'{PYTHON} -B -u {WORKER} --state-dir {SENSOR_STATE} --dht-binary {self.current / NATIVE}'
        starts = re.findall(r'argv\[\]=([^;]+);', data.get('ExecStart', ''))
        require(data.get('LoadState') == 'loaded' and data.get('User') == user and
                data.get('WorkingDirectory') == str(self.current) and [s.strip() for s in starts] == [argv] and
                data.get('KillMode') == 'control-group' and not any(data.get(key) for key in unexpected),
                f'{name} does not match the expected existing service entry')
        return data

    @staticmethod
    def identity(service):
        pid, invocation = service.get('MainPID', ''), service.get('InvocationID', '')
        require(service.get('ActiveState') == 'active' and service.get('SubState') == 'running' and
                re.fullmatch(r'[1-9][0-9]*', pid) and re.fullmatch(r'[0-9a-f]{32}', invocation) and int(invocation, 16),
                'service is not stably running with a known PID and invocation')
        return pid + ':' + invocation

    def process(self, identity, release):
        proc = Path('/proc') / identity.split(':', 1)[0]
        expected = [PYTHON, '-B', '-u', 'backend/server.py', '--host', '127.0.0.1', '--port', '8765',
                    '--sensor-state-dir', SENSOR_STATE, '--experiment-dir', str(self.experiments),
                    '--motor-port', '/dev/rbe201tc-motor', '--motor-mode', 'pwm',
                    '--imu-port', '/dev/rbe201tc-imu', '--route-config', ROUTE]
        try:
            cwd = (proc / 'cwd').readlink()
            argv = (proc / 'cmdline').read_bytes().split(b'\x00')
        except OSError:
            raise DeployError('cannot confirm the monitor process and its working directory') from None
        require(cwd == release and argv == [os.fsencode(arg) for arg in expected] + [b''],
                'monitor process is not running this directory with the expected PWM and data paths')

    @staticmethod
    def get(path):
        connection = http.client.HTTPConnection('127.0.0.1', 8765, timeout=1.5)
        token = os.environ.get('DEVICE_CONSOLE_TOKEN')
        try:
            connection.request('GET', path, headers={'Authorization': 'Bearer ' + token} if token else {})
            response = connection.getresponse()
            require(response.status == 200, f'local GET {path} returned HTTP {response.status}')
            data = response.read(MAX_FILE + 1)
            require(len(data) <= MAX_FILE, f'local GET {path} returned too much data')
            return data
        except (OSError, ValueError, http.client.HTTPException):
            raise DeployError(f'local GET {path} did not return a usable response') from None
        finally:
            connection.close()

    def state(self, path):
        return object_json(self.get('/api/v1/' + path))

    def motor_and_capture(self):
        capture = self.state('experiments')
        trials = self.state('line-trials')
        require(trials.get('enabled') is True and 'active_id' in trials and trials['active_id'] is None,
                'a line trial is active or its state is unknown', NotIdle)
        control = self.state('control')
        return control, capture, idle(control, capture)

    def probe(self):
        self.check_jobs()
        release = self.selected()
        monitor_id = self.identity(self.service(MONITOR))
        sensors_id = self.identity(self.service(SENSORS))
        self.process(monitor_id, release)
        info = self.release_info(release)
        layout = release_contract({name: regular(release / name) for name in (ROUTE, LAYOUT)})
        state, route = self.state('status'), self.state('route-progress')
        for endpoint, file in (('/', WEB), ('/acquisition.js', 'frontend/acquisition.js')):
            require(self.get(endpoint) == regular(release / file), f'web asset differs from selected release: {file}')
        frame = self.get('/api/v1/camera/frame')
        require(frame.startswith(b'\xff\xd8') and frame.endswith(b'\xff\xd9'), 'camera frame is unavailable')
        control, capture, drive = self.motor_and_capture()
        require(self.selected() == release and self.identity(self.service(MONITOR)) == monitor_id and
                self.identity(self.service(SENSORS)) == sensors_id, 'release or services changed during inspection')
        self.check_jobs()
        health, host = state.get('health'), state.get('host')
        require(isinstance(health, dict) and health.get('status') == 'ok' and isinstance(host, dict) and
                host.get('is_rdk') is True and host.get('clock_valid') is True, 'board HTTP health or clock is not ready')
        require(control.get('command_mode') == 'pwm' and control['autonomy'].get('speed_gears') == [650] and
                control['autonomy'].get('imu_required') is True, 'active autonomous configuration is not PWM 650 with IMU')
        imu = control.get('imu')
        require(isinstance(imu, dict) and imu.get('status') == 'live', 'no live IMU samples')
        require(route.get('enabled') is True and route.get('turn_count') == 15 and route.get('layout_id') == layout and
                route.get('sampling_method') == 'timed_route' and capture.get('timed_enabled') is True and
                capture.get('timed_ready') is True and capture.get('timed_station_ids') == STATIONS and
                'timed_error' in capture and capture['timed_error'] is None,
                'the live 15-turn / 34-station timed route is not ready')
        samples = state.get('sensors')
        require(isinstance(samples, dict), 'no sensor snapshots')
        for sensor in ('line_sensors', 'camera', 'dht11'):
            sample = samples.get(sensor)
            require(isinstance(sample, dict) and sample.get('status') == 'live' and
                    type(sample.get('successes')) is int and sample['successes'] > 0,
                    f'no live {sensor} snapshot')
        stamp = samples['dht11'].get('monotonic')
        require(type(stamp) in (int, float) and math.isfinite(stamp), 'unknown DHT publication time')
        report = {'healthy': True, 'release': info, 'monitor_id': monitor_id, 'sensors_id': sensors_id,
                  'turns': 15, 'autonomous_pwm': 650, 'timed_stations': len(STATIONS), 'layout_id': layout,
                  'drive_commands_sent': drive, 'web': 'ok', 'sensors': 'live', 'idle': True}
        return Inspection(release, monitor_id, sensors_id, drive), report, (samples['dht11']['successes'], stamp)

    def inspect(self):
        self.last, self.report, _ = self.probe()
        self.sensors_id = self.last.sensors_id
        return self.last

    def check_sampler(self):
        require(self.identity(self.service(SENSORS)) == self.sensors_id, 'sampler stopped or restarted')

    def inactive(self):
        self.check_jobs()
        monitor = self.service(MONITOR)
        require(monitor.get('ActiveState') == 'inactive' and monitor.get('SubState') == 'dead' and
                monitor.get('MainPID') == '0', 'monitor inactivity cannot be confirmed')

    def stop(self):
        self.check_jobs()
        self.check_sampler()
        require(self.selected() == self.last.release and self.identity(self.service(MONITOR)) == self.last.monitor_id and
                self.motor_and_capture()[2] == self.last.drive_commands, 'control or services changed before stop')
        self.systemctl('stop', MONITOR, privileged=True)
        self.inactive()
        self.attempted = None

    def activate(self, target):
        self.inactive()
        self.check_sampler()
        require(self.target(target.name) == target, 'invalid activation target')
        with tempfile.TemporaryDirectory(prefix='.release-link-', dir=self.root) as temp:
            link = Path(temp) / 'current'
            link.symlink_to(target, target_is_directory=True)
            require(self.current.is_symlink(), 'not replacing a non-symlink runtime path')
            os.replace(link, self.current)

    def start(self):
        self.inactive()
        self.check_sampler()
        self.attempted = self.selected()
        self.started_id = None
        self.systemctl('start', MONITOR, privileged=True)
        self.started_id = self.identity(self.service(MONITOR))

    def verify(self, target, sensors_id, require_release):
        deadline = time.monotonic() + 14
        first = None
        last_error = None
        while time.monotonic() < deadline:
            try:
                observed, report, dht = self.probe()
            except NotIdle:
                raise
            except (DeployError, OSError) as exc:
                last_error = str(exc)
            else:
                require(observed.release == target and observed.sensors_id == sensors_id,
                        'active release or sampler identity does not match')
                require(not require_release or report['release']['kind'] == 'packaged', 'no installed version manifest')
                require(observed.monitor_id == self.started_id != self.last.monitor_id and observed.drive_commands == 0,
                        'monitor invocation changed or a drive command was observed', NotIdle)
                if first is None:
                    first = dht
                elif all(new > old for new, old in zip(dht, first)):
                    return {**report, 'previous_release': self.last.release.name, 'dht_publication_advanced': True}
            time.sleep(0.5)
        raise DeployError(f'health verification timed out: {last_error or "DHT publication did not advance"}')

    def recover_stop(self):
        self.check_jobs(recovery=True)
        monitor = self.service(MONITOR)
        if monitor.get('ActiveState') == 'active':
            self.check_jobs()
            target = self.selected()
            require(target == self.attempted, 'another process or release started during switch')
            identity = self.identity(monitor)
            require(self.started_id in (None, identity), 'the candidate was replaced by another invocation')
            self.process(identity, target)
            require(self.motor_and_capture()[2] == 0, 'candidate sent a drive command; not stopping automatically')
            require(self.identity(self.service(MONITOR)) == identity, 'candidate changed during recovery')
        else:
            # A queued on-failure restart, with no running main process, can be cancelled.
            require(monitor.get('MainPID') == '0' and monitor.get('SubState') in ('dead', 'failed', 'auto-restart'),
                    'cannot confirm there is no live candidate process')
        self.systemctl('stop', MONITOR, privileged=True)
        self.inactive()
        self.attempted = None


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument('--build', metavar='GIT_REF', help='build on a computer from tracked Git blobs')
    mode.add_argument('--check', type=Path, metavar='ZIP', help='read-only package and RDK preflight')
    mode.add_argument('--apply', type=Path, metavar='ZIP', help='deploy on the RDK, with recovery on failure')
    mode.add_argument('--rollback', metavar='DIRECTORY', help='restore a previously verified retained release on the RDK')
    cli.add_argument('--output', type=Path, help='new ZIP path for --build')
    cli.add_argument('--sha256', help='expected ZIP SHA-256 from the trusted build output')
    cli.add_argument('--confirm-isolated', action='store_true', help='operator confirms physical and exclusive maintenance')
    args = cli.parse_args(argv)
    if args.build:
        if not args.output or args.sha256 or args.confirm_isolated:
            cli.error('--build requires --output and takes no board options')
    else:
        if args.output or bool(args.sha256) != bool(args.check or args.apply):
            cli.error('--check and --apply require --sha256; --output is build-only')
        if bool(args.apply or args.rollback) != args.confirm_isolated:
            cli.error('--confirm-isolated is required for --apply and --rollback only')
    try:
        if args.build:
            result = build(Path(__file__).resolve().parents[1], args.build, args.output)
        else:
            manifest, files = read_package(args.check or args.apply, args.sha256) if args.check or args.apply else (None, None)
            board = Rdk()
            board.check_host()
            if args.check:
                observed = board.inspect()
                _, candidate, _ = board.candidate(manifest, files, observed.release)
                result = {**board.report, 'candidate_commit': manifest['commit'], 'package_sha256': args.sha256,
                          'candidate_board_dht_helper_sha256': candidate['board_dht_helper_sha256']}
            else:
                with board.exclusive():
                    if args.apply:
                        result = apply_release(board, manifest, files)
                    else:
                        before = board.inspect()
                        target = board.target(args.rollback)
                        require(target != before.release, 'that release is already active')
                        info = board.release_info(target)
                        native = board.compatible(before.release, regular(target / WORKER))
                        require(native_binary(target) == native, 'rollback target has a different board-local DHT helper')
                        release_contract({name: regular(target / name) for name in (ROUTE, LAYOUT)})
                        result = switch(board, before, target, info['kind'] == 'packaged')
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (DeployError, OSError) as exc:
        print(f'deploy_release: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
