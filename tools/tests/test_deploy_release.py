"""Local Git, package and simulated RDK tests. No system services or hardware are used."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deploy_release as deploy


def fixture_files():
    files = {name: b'# SOFTWARE_FIXTURE\n' for name in deploy.REQUIRED}
    files[deploy.ROUTE] = deploy.json_bytes(dict(controller='track_imu', turns=deploy.TURNS, final_sharp_right=True))
    files[deploy.LAYOUT] = deploy.json_bytes(dict(sampling_method='timed_route', layout_id='release-fixture',
                                                  stations=[{'id': key} for key in deploy.STATIONS]))
    return files


def fixture_manifest(files):
    return {'schema': deploy.SCHEMA, 'commit': 'a' * 40,
            'files': {name: deploy.digest(data) for name, data in files.items()}}


def write_files(root, files):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def write_zip(path, entries):
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data in entries:
            item = zipfile.ZipInfo(name)
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(item, data)
    return deploy.digest(path.read_bytes())


class TempTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='rdk-release-fixture-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.files = fixture_files()
        self.manifest = fixture_manifest(self.files)


class PackageTests(TempTest):
    def test_build_reproducible_from_git_blobs_with_dirty_checkout(self):
        repo = self.root / 'repo'
        write_files(repo, {**self.files, '.gitattributes': b'* -text\n', 'README.md': b'docs\n',
                           'backend/tests/test_local.py': b'# test\n', 'deploy/monitor.service': b'[Service]\n'})

        def git(*args):
            subprocess.run(['git', '-C', str(repo), '-c', 'core.hooksPath=' + str(self.root / 'no-hooks'),
                            *args], check=True, capture_output=True)

        git('init')
        git('add', '.')
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
            '-c', 'commit.gpgSign=false', 'commit', '-m', 'tracked runtime fixture')
        one, two = self.root / 'one.zip', self.root / 'two.zip'
        before = deploy.build(repo, 'HEAD', one)
        write_files(repo, {'backend/server.py': b'# dirty\n', deploy.NATIVE: b'not committed\n',
                           'backend/untracked.py': b'# untracked\n'})
        after = deploy.build(repo, before['commit'], two)
        self.assertEqual(one.read_bytes(), two.read_bytes())
        self.assertEqual(before['sha256'], after['sha256'])
        manifest, files = deploy.read_package(two, after['sha256'])
        self.assertEqual(manifest['commit'], before['commit'])
        self.assertEqual(manifest['files'].keys(), self.files.keys())
        self.assertEqual(files, self.files)
        with self.assertRaises(FileExistsError):
            deploy.build(repo, 'HEAD', one)
        self.assertEqual(one.read_bytes(), two.read_bytes())

    def test_rejects_wrong_archive_digest_or_valid_zip_with_tampered_file(self):
        path = self.root / 'tampered.zip'
        sha = write_zip(path, {**self.files, deploy.WEB: b'tampered',
                               deploy.MANIFEST: deploy.json_bytes(self.manifest)}.items())
        with self.assertRaisesRegex(deploy.DeployError, 'package size or SHA-256 mismatch'):
            deploy.read_package(path, '0' * 64)
        with self.assertRaisesRegex(deploy.DeployError, 'file SHA-256 mismatch'):
            deploy.read_package(path, sha)

    def test_rejects_unlisted_archive_path_and_disallowed_manifest_path(self):
        path = self.root / 'invalid.zip'
        traversal = '../experiments/temperature_points_SOFTWARE_FIXTURE.csv'
        for declared in (False, True):
            with self.subTest(declared=declared):
                files = {**self.files, traversal: b'not allowed'}
                manifest = fixture_manifest(files) if declared else self.manifest
                sha = write_zip(path, {**files, deploy.MANIFEST: deploy.json_bytes(manifest)}.items())
                with self.assertRaises(deploy.DeployError):
                    deploy.read_package(path, sha)
        self.assertFalse((self.root / 'experiments').exists())

    def test_rejects_integrity_valid_but_wrong_route(self):
        path = self.root / 'wrong-route.zip'
        files = {**self.files, deploy.ROUTE: deploy.json_bytes(dict(controller='track_imu', turns=['right']))}
        sha = write_zip(path, {**files, deploy.MANIFEST: deploy.json_bytes(fixture_manifest(files))}.items())
        with self.assertRaisesRegex(deploy.DeployError, '15-turn'):
            deploy.read_package(path, sha)


class SimulatedRdk(deploy.Rdk):
    """Run the real preflight, staging and symlink code against fake service state."""
    def __init__(self, root):
        super().__init__(root)
        self.legacy = self.releases / 'legacy'
        self.legacy.mkdir(parents=True)
        write_files(self.legacy, {**fixture_files(), deploy.NATIVE: b'\x7fELFSOFTWARE_FIXTURE_NOT_EXECUTABLE'})
        (self.legacy / deploy.NATIVE).chmod(0o755)
        self.current.symlink_to(self.legacy)
        self.running = self.legacy
        self.generation = 1
        self.mutations = []
        self.last_sample = 0
        self.clock = 0
        self.job = ''
        self.no_health = False
        self.no_api = False
        self.failed_start = False
        self.sampler_changes = False
        self.frozen_dht = False
        self.trial = None
        self.drive = 7
        self.capture_overrides = {}
        self.unit_overrides = {}
        self.control_overrides = {}

    def check_host(self):
        pass

    def tick(self, seconds):
        self.clock += seconds

    def systemctl(self, *args, privileged=False):
        if args[0] == 'list-jobs' and not privileged:
            return self.job
        if args[0] == 'show' and not privileged:
            name = args[-1]
            if name == deploy.RECONNECT:
                return 'ActiveState=inactive\n'
            monitor = name == deploy.MONITOR
            active = self.running is not None if monitor else True
            generation = self.generation if monitor else (101 if self.sampler_changes and self.generation > 1 else 100)
            pid = (10 + generation if active else 0) if monitor else generation
            argv = (deploy.LAUNCHER if monitor else f'{deploy.WORKER} --state-dir {deploy.SENSOR_STATE} '
                    f'--dht-binary {self.current / deploy.NATIVE}')
            fields = {'LoadState': 'loaded', 'ActiveState': 'active' if active else 'inactive',
                      'SubState': 'running' if active else 'dead', 'MainPID': str(pid),
                      'InvocationID': f'{generation:032x}', 'User': 'sunrise' if monitor else 'root',
                      'WorkingDirectory': str(self.current), 'KillMode': 'control-group',
                      'ExecStart': f'{{ path={deploy.PYTHON} ; argv[]={deploy.PYTHON} -B -u {argv} ; ignore_errors=no ; }}'}
            fields.update(self.unit_overrides.get(name, {}))
            return ''.join(f'{key}={value}\n' for key, value in fields.items())
        if privileged and args == ('stop', deploy.MONITOR):
            self.mutations.append('stop-monitor')
            self.running = None
            return ''
        if privileged and args == ('start', deploy.MONITOR):
            if self.running is not None:
                raise AssertionError('monitor already running')
            self.mutations.append('start-monitor')
            self.generation += 1
            self.drive = 0
            if self.failed_start and self.selected() != self.legacy:
                raise deploy.DeployError('fixture startup failed before serving HTTP')
            self.running = self.selected()
            return ''
        raise AssertionError((args, privileged))

    def process(self, identity, release):
        deploy.require(self.running == release, 'fixture running directory differs')

    def get(self, endpoint):
        if self.running is None:
            raise AssertionError('read request with no running monitor')
        if self.no_api and self.running != self.legacy:
            raise deploy.DeployError('fixture local HTTP unavailable')
        if endpoint == '/':
            return (self.running / deploy.WEB).read_bytes()
        if endpoint == '/acquisition.js':
            return (self.running / 'frontend/acquisition.js').read_bytes()
        if endpoint == '/api/v1/camera/frame':
            return b'\xff\xd8fixture\xff\xd9'
        if endpoint == '/api/v1/status':
            if not self.frozen_dht or self.running == self.legacy:
                self.last_sample += 1
            return deploy.json_bytes({'health': {'status': ('degraded' if self.no_health and self.running != self.legacy
                                                            else 'ok')},
                                      'host': {'is_rdk': True, 'clock_valid': True},
                                      'sensors': {key: dict(status='live', monotonic=self.last_sample,
                                                            successes=self.last_sample)
                                                  for key in ('line_sensors', 'dht11', 'camera')}})
        if endpoint == '/api/v1/control':
            return deploy.json_bytes(dict({'enabled': True, 'armed': False, 'state': 'stopped', 'fault': None,
                                           'outputs': [0]*4, 'requested_outputs': [0]*4, 'drive_commands_sent': self.drive,
                                           'command_mode': 'pwm', 'imu': {'status': 'live'},
                                           'autonomy': {'running': False, 'speed_gears': [650], 'imu_required': True}},
                                          **self.control_overrides))
        if endpoint == '/api/v1/experiments':
            return deploy.json_bytes(dict({'enabled': True, 'busy': False, 'committing': False, 'closing': False,
                                           'marker_running': False, 'timed_preparing': False, 'timed_running': False,
                                           'active_run_id': None, 'timed_prepared_run_id': None, 'timed_error': None,
                                           'operation': None, 'timed_ready': True, 'timed_enabled': True,
                                           'timed_station_ids': deploy.STATIONS, 'experiment_key': 'PRIVATE_FIXTURE'},
                                          **self.capture_overrides))
        if endpoint == '/api/v1/line-trials':
            return deploy.json_bytes(dict(enabled=True, active_id=self.trial))
        if endpoint == '/api/v1/route-progress':
            return deploy.json_bytes(dict(enabled=True, turn_count=15, layout_id='release-fixture',
                                          sampling_method='timed_route'))
        raise AssertionError(endpoint)


@unittest.skipUnless(sys.platform == 'linux', 'the board uses Linux symlinks and flock')
class AdapterTests(TempTest):
    def setUp(self):
        super().setUp()
        self.board = SimulatedRdk(self.root)
        self.package = self.root / 'candidate.zip'
        self.sha = write_zip(self.package, {**self.files, deploy.MANIFEST: deploy.json_bytes(self.manifest)}.items())
        self.data = {'experiments/fixture/temperature_points_SOFTWARE_FIXTURE.csv': b'header\r\n42\r\n',
                     'experiments/fixture/run_manifest.json': b'{"fixture":true}\n',
                     'line-trials/line_fixture.json': b'{"fixture":true}\n'}
        write_files(self.root, self.data)
        self.addCleanup(self.assert_data_unchanged)
        patches = patch.multiple(deploy, Rdk=lambda: self.board,
                                 time=SimpleNamespace(monotonic=lambda: self.board.clock, sleep=self.board.tick))
        patches.start()
        self.addCleanup(patches.stop)

    def assert_data_unchanged(self):
        self.assertEqual({name: deploy.digest((self.root / name).read_bytes()) for name in self.data},
                         {name: deploy.digest(data) for name, data in self.data.items()})

    def command(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = deploy.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def package_command(self, mode):
        flags = ['--confirm-isolated'] if mode == '--apply' else []
        return self.command(mode, str(self.package), '--sha256', self.sha, *flags)

    def test_read_only_check_then_apply_and_rollback_reuses_original_sampler(self):
        files_before = sorted(self.root.rglob('*'))
        inode_before = self.board.current.lstat().st_ino
        code, output, _ = self.package_command('--check')
        self.assertEqual(code, 0)
        checked = json.loads(output)
        self.assertEqual((checked['turns'], checked['autonomous_pwm'], checked['timed_stations']), (15, 650, 34))
        self.assertEqual(checked['candidate_commit'], self.manifest['commit'])
        self.assertEqual(checked['release']['kind'], 'legacy')
        self.assertNotIn('PRIVATE_FIXTURE', output)
        self.assertEqual(self.board.mutations, [])
        self.assertEqual(sorted(self.root.rglob('*')), files_before)
        self.assertEqual(self.board.current.lstat().st_ino, inode_before)

        code, output, error = self.package_command('--apply')
        self.assertEqual(code, 0, error)
        applied = json.loads(output)
        self.assertEqual(applied['release']['commit'], self.manifest['commit'])
        self.assertEqual(applied['sensors_id'], checked['sensors_id'])
        self.assertEqual(applied['drive_commands_sent'], 0)
        self.assertTrue(applied['dht_publication_advanced'])
        candidate = self.board.selected()
        self.assertEqual(self.board.running, candidate)
        self.assertEqual((candidate / deploy.NATIVE).read_bytes(), (self.board.legacy / deploy.NATIVE).read_bytes())
        self.assertEqual(self.board.mutations, ['stop-monitor', 'start-monitor'])

        code, output, error = self.command('--rollback', applied['previous_release'], '--confirm-isolated')
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(output)['release']['kind'], 'legacy')
        self.assertEqual(self.board.selected(), self.board.legacy)
        self.assertEqual(self.board.running, self.board.legacy)
        self.assertTrue(candidate.is_dir())
        self.assertEqual(self.board.mutations, ['stop-monitor', 'start-monitor'] * 2)

    def test_active_control_and_prepared_capture_never_stage_or_stop(self):
        for flags, value in ((self.board.control_overrides, {'armed': True}),
                             (self.board.capture_overrides, {'timed_prepared_run_id': 'pending'})):
            with self.subTest(flags=value):
                flags.update(value)
                code, _, error = self.package_command('--apply')
                self.assertEqual(code, 1)
                self.assertIn('not explicitly disarmed' if 'armed' in value else 'capture is open', error)
                self.assertEqual(self.board.mutations, [])
                self.assertEqual(list(self.board.releases.iterdir()), [self.board.legacy])
                flags.clear()

    def test_active_line_trial_and_second_deployer_are_blocked_without_writes(self):
        paths = sorted(self.root.rglob('*'))
        self.board.trial = 'pending-trial'
        self.assertIn('line trial is active', self.package_command('--apply')[2])
        self.board.trial = None
        with self.board.exclusive():
            self.assertIn('another release operation', self.package_command('--apply')[2])
        self.assertEqual(sorted(self.root.rglob('*')), paths)
        self.assertEqual(self.board.mutations, [])

    def test_pending_reconnect_and_unexpected_units_block_apply(self):
        self.board.job = '14 rbe201tc-motor-reconnect.service start running\n'
        self.assertIn('competing', self.package_command('--apply')[2])
        self.board.job = ''
        self.board.unit_overrides[deploy.MONITOR] = {'ExecStop': 'unexpected shutdown hook'}
        self.assertIn('expected existing service entry', self.package_command('--apply')[2])
        self.assertEqual(self.board.mutations, [])

    def test_install_failure_keeps_original_link_and_process(self):
        with patch.object(deploy.os, 'rename', side_effect=OSError('fixture disk failure')):
            code, _, error = self.package_command('--apply')
        self.assertEqual(code, 1)
        self.assertIn('fixture disk failure', error)
        self.assertEqual(self.board.selected(), self.board.legacy)
        self.assertEqual(self.board.mutations, [])
        self.assertEqual(list(self.board.releases.iterdir()), [self.board.legacy])

    def test_unhealthy_restart_restores_old_release(self):
        self.board.no_health = True
        code, _, error = self.package_command('--apply')
        self.assertEqual(code, 1)
        self.assertIn('previous release restored and verified', error)
        self.assertEqual(self.board.selected(), self.board.legacy)
        self.assertEqual(self.board.running, self.board.legacy)
        self.assertEqual(self.board.mutations, ['stop-monitor', 'start-monitor'] * 2)

    def test_frozen_dht_publication_does_not_count_as_healthy(self):
        self.board.frozen_dht = True
        code, _, error = self.package_command('--apply')
        self.assertEqual(code, 1)
        self.assertIn('DHT publication did not advance', error)
        self.assertIn('previous release restored and verified', error)
        self.assertEqual(self.board.running, self.board.legacy)

    def test_failed_start_without_process_restores_old_release(self):
        self.board.failed_start = True
        code, _, error = self.package_command('--apply')
        self.assertEqual(code, 1)
        self.assertIn('previous release restored and verified', error)
        self.assertEqual(self.board.selected(), self.board.legacy)
        self.assertEqual(self.board.running, self.board.legacy)

    def test_unknown_live_candidate_state_does_not_trigger_blind_rollback(self):
        self.board.no_api = True
        code, _, error = self.package_command('--apply')
        self.assertEqual(code, 1)
        self.assertIn('manual inspection required', error)
        self.assertNotEqual(self.board.selected(), self.board.legacy)
        self.assertEqual(self.board.running, self.board.selected())
        self.assertEqual(self.board.mutations, ['stop-monitor', 'start-monitor'])

    def test_changed_sampler_invocation_cannot_report_success(self):
        self.board.sampler_changes = True
        code, _, error = self.package_command('--apply')
        self.assertEqual(code, 1)
        self.assertIn('sampler stopped or restarted', error)
        self.assertIn('manual inspection required', error)
        self.assertEqual(self.board.mutations.count('start-monitor'), 1)

    def test_mismatched_sampler_source_is_rejected_before_mutation(self):
        (self.board.legacy / deploy.WORKER).write_bytes(b'# different sampler\n')
        code, _, error = self.package_command('--apply')
        self.assertEqual(code, 1)
        self.assertIn('sampler source differs', error)
        self.assertEqual(self.board.mutations, [])
        self.assertEqual(list(self.board.releases.iterdir()), [self.board.legacy])

    def test_installed_release_cannot_be_reused_if_tampered(self):
        candidate = self.board.stage(self.manifest, self.files, self.board.legacy)
        (candidate / deploy.WEB).write_bytes(b'tampered')
        code, _, error = self.package_command('--check')
        self.assertEqual(code, 1)
        self.assertIn('installed file SHA-256 mismatch', error)
        self.assertEqual(self.board.mutations, [])
        self.assertEqual((candidate / deploy.WEB).read_bytes(), b'tampered')


if __name__ == '__main__':
    unittest.main()
