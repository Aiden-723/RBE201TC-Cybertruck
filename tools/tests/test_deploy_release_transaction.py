"""SOFTWARE_FIXTURE_NOT_COURSE_DATA: exercise release transactions locally only."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deploy_release as deploy


SAMPLE_BYTES = {
    'samples.csv': b'time,temperature\r\n0,21.5\r\n1,21.6\r\n',
    'manifest.json': b'{"run_id":"SOFTWARE_FIXTURE_NOT_COURSE_DATA"}\n',
}
SAMPLE_SHA256 = {
    'samples.csv': '0350c37b9ebc8cfd65c9a0c4c4083c8691507c90e9f84628b3817eb64b67ee31',
    'manifest.json': '7134a529c0afffe633817f598d2c758ef06c73ce30c3b27a25530360ebd9daec',
}


class LocalOps:
    """In-memory service state with real staged files and an atomic file pointer."""

    def __init__(self, root, *, failure=None, drift=None, recovery_block=None):
        self.root = root
        self.old = root / 'releases' / 'legacy'
        self.new = root / 'releases' / 'fixture-v2'
        self.pointer = root / 'current'
        self.samples = root / 'experiments' / 'fixture-run'
        self.old.mkdir(parents=True)
        (self.old / 'monitor.fixture').write_bytes(b'legacy fixture\n')
        self.pointer.write_bytes(self.pointer_bytes(self.old))
        self.samples.mkdir(parents=True)
        for name, data in SAMPLE_BYTES.items():
            (self.samples / name).write_bytes(data)
        self.running = self.old
        self.calls = []
        self.failure = failure
        self.drift = drift or {}
        self.recovery_block = recovery_block

    def pointer_bytes(self, target):
        return target.relative_to(self.root).as_posix().encode('ascii') + b'\n'

    @property
    def selected(self):
        return self.root / self.pointer.read_bytes().decode('ascii').strip()

    def inspect(self):
        self.calls.append(('inspect',))
        if self.failure == 'active_control':
            raise deploy.DeployError('fixture: control active')
        snapshot = dict(release=self.selected, monitor_id='monitor:1',
                        sensors_id='sensors:1', drive_commands=7)
        # Only the recheck differs; each field is tested independently.
        if self.new.exists():
            snapshot.update(self.drift)
        return deploy.Inspection(**snapshot)

    def stage(self, manifest, files, previous):
        self.calls.append(('stage', manifest, files, previous))
        if previous != self.selected or previous != self.running:
            raise AssertionError('staging must use the inspected running release')
        self.new.mkdir()
        for name, data in files.items():
            (self.new / name).write_bytes(data)
        return self.new

    def stop(self):
        self.calls.append(('stop',))
        if self.failure == 'stop':
            raise deploy.DeployError('fixture: stop could not confirm inactivity')
        self.running = None

    def activate(self, target):
        self.calls.append(('activate', target))
        if self.running is not None or target not in (self.old, self.new) or not target.is_dir():
            raise AssertionError('activation requires an inactive service and an installed fixture')
        if target == self.new and self.failure == 'activate':
            raise OSError('fixture: atomic pointer replacement failed')
        pending = self.pointer.with_suffix('.pending')
        pending.write_bytes(self.pointer_bytes(target))
        pending.replace(self.pointer)

    def start(self):
        self.calls.append(('start',))
        if self.running is not None:
            raise AssertionError('cannot start a second service')
        self.running = self.selected
        if self.running == self.new and self.failure == 'start':
            raise deploy.DeployError('fixture: candidate started but startup confirmation failed')

    def verify(self, target, sensors_id, require_release):
        self.calls.append(('verify', target, sensors_id, require_release))
        if target != self.running or target != self.selected:
            raise AssertionError('can only verify the selected, running release')
        if target == self.new and self.failure == 'health':
            raise deploy.DeployError('fixture: candidate health check failed')
        release = {'kind': 'legacy'} if target == self.old else {'kind': 'versioned', 'id': target.name}
        return {'healthy': True, 'release': release}

    def recover_stop(self):
        self.calls.append(('recover_stop',))
        if self.recovery_block:
            raise deploy.DeployError(f'fixture: cannot confirm safe recovery ({self.recovery_block})')
        self.running = None


class ReleaseTransactionTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {'release_id': 'fixture-v2'}
        self.files = {'monitor.fixture': b'versioned fixture\n'}

    def make_ops(self, **kwargs):
        temp = tempfile.TemporaryDirectory(prefix='release-transaction-fixture-')
        self.addCleanup(temp.cleanup)
        ops = LocalOps(Path(temp.name).resolve(), **kwargs)
        self.addCleanup(self.assert_samples_unchanged, ops.samples)
        return ops

    def assert_samples_unchanged(self, samples):
        self.assertEqual({name: hashlib.sha256((samples / name).read_bytes()).hexdigest()
                          for name in SAMPLE_SHA256}, SAMPLE_SHA256)

    def checked_stage(self, ops):
        return [('inspect',), ('stage', self.manifest, self.files, ops.old), ('inspect',)]

    def assert_selected_and_running(self, ops, target):
        self.assertEqual(ops.pointer.read_bytes(), ops.pointer_bytes(target))
        self.assertEqual(ops.running, target)

    def test_active_control_rejected_before_staging(self):
        ops = self.make_ops(failure='active_control')
        with self.assertRaises(deploy.DeployError):
            deploy.apply_release(ops, self.manifest, self.files)
        self.assertEqual(ops.calls, [('inspect',)])
        self.assertFalse(ops.new.exists())
        self.assert_selected_and_running(ops, ops.old)

    def test_success_selects_and_verifies_the_staged_release(self):
        ops = self.make_ops()
        result = deploy.apply_release(ops, self.manifest, self.files)
        self.assertEqual(ops.calls, self.checked_stage(ops) + [
            ('stop',), ('activate', ops.new), ('start',),
            ('verify', ops.new, 'sensors:1', True),
        ])
        self.assertEqual(result, {'healthy': True, 'release': {'kind': 'versioned', 'id': 'fixture-v2'}})
        self.assert_selected_and_running(ops, ops.new)
        self.assertEqual((ops.new / 'monitor.fixture').read_bytes(), self.files['monitor.fixture'])
        self.assertEqual((ops.old / 'monitor.fixture').read_bytes(), b'legacy fixture\n')

    def test_any_inspection_change_after_staging_prevents_stop(self):
        for field, value in [('release', Path('different-release')), ('monitor_id', 'monitor:2'),
                             ('sensors_id', 'sensors:2'), ('drive_commands', 8)]:
            with self.subTest(field=field):
                ops = self.make_ops(drift={field: value})
                with self.assertRaises(deploy.DeployError):
                    deploy.apply_release(ops, self.manifest, self.files)
                self.assertEqual(ops.calls, self.checked_stage(ops))
                self.assert_selected_and_running(ops, ops.old)

    def test_unconfirmed_stop_prevents_activation_and_restart(self):
        ops = self.make_ops(failure='stop')
        with self.assertRaises(deploy.DeployError):
            deploy.apply_release(ops, self.manifest, self.files)
        self.assertEqual(ops.calls, self.checked_stage(ops) + [('stop',)])
        self.assert_selected_and_running(ops, ops.old)

    def test_activation_start_or_health_failure_restores_and_verifies_legacy(self):
        for failure in ('activate', 'start', 'health'):
            with self.subTest(failure=failure):
                ops = self.make_ops(failure=failure)
                with self.assertRaisesRegex(deploy.DeployError, r'(?i)restored'):
                    deploy.apply_release(ops, self.manifest, self.files)
                candidate = [('activate', ops.new)]
                if failure != 'activate':
                    candidate.append(('start',))
                if failure == 'health':
                    candidate.append(('verify', ops.new, 'sensors:1', True))
                self.assertEqual(ops.calls, self.checked_stage(ops) + [('stop',)] + candidate + [
                    ('recover_stop',), ('activate', ops.old), ('start',),
                    ('verify', ops.old, 'sensors:1', False),
                ])
                self.assert_selected_and_running(ops, ops.old)

    def test_unsafe_recovery_never_rewrites_pointer_or_starts_again(self):
        for unsafe_state in ('control active', 'service state ambiguous'):
            with self.subTest(unsafe_state=unsafe_state):
                ops = self.make_ops(failure='health', recovery_block=unsafe_state)
                with self.assertRaisesRegex(
                    deploy.DeployError,
                    r'(?i)manual[ _-]+(inspection|intervention)|inspect[ _-]+manually|requires?[ _-]+inspection',
                ):
                    deploy.apply_release(ops, self.manifest, self.files)
                self.assertEqual(ops.calls, self.checked_stage(ops) + [
                    ('stop',), ('activate', ops.new), ('start',),
                    ('verify', ops.new, 'sensors:1', True), ('recover_stop',),
                ])
                self.assert_selected_and_running(ops, ops.new)


if __name__ == '__main__':
    unittest.main()
