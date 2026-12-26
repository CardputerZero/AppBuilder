"""Stored-credential file modes, without contacting GitHub."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from czdev import auth


class CredentialModeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)

        previous_home = os.environ.get('HOME')
        os.environ['HOME'] = str(self.home)
        self.addCleanup(self._restore_home, previous_home)

        # A permissive umask is the worst case: nothing masks a wide creation.
        previous_umask = os.umask(0o000)
        self.addCleanup(os.umask, previous_umask)

    def _restore_home(self, previous):
        if previous is None:
            os.environ.pop('HOME', None)
        else:
            os.environ['HOME'] = previous

    def mode(self, path):
        return stat.S_IMODE(path.stat().st_mode)

    def test_token_is_never_group_or_world_readable(self):
        auth.save_credentials({'github_token': 'token', 'username': 'someone'})
        path = auth.credentials_path()
        self.assertEqual(self.mode(path), 0o600)
        self.assertEqual(json.loads(path.read_text())['github_token'], 'token')

    def test_directory_is_owner_only(self):
        auth.save_credentials({'github_token': 'token'})
        self.assertEqual(self.mode(auth.credentials_path().parent), 0o700)

    def test_existing_wide_login_is_repaired(self):
        # An earlier version left ~/.czdev at 0755 and the file at 0644.
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o755)
        legacy = directory / 'credentials'
        legacy.write_text('{}')
        os.chmod(legacy, 0o644)

        auth.save_credentials({'github_token': 'token'})

        self.assertEqual(self.mode(directory), 0o700)
        self.assertEqual(self.mode(legacy), 0o600)

    def test_file_is_created_narrow_without_relying_on_chmod(self):
        real_mkstemp = tempfile.mkstemp
        created_modes = []

        def mkstemp_observing(*args, **kwargs):
            fd, name = real_mkstemp(*args, **kwargs)
            created_modes.append(stat.S_IMODE(os.fstat(fd).st_mode))
            return fd, name

        with patch.object(auth.tempfile, 'mkstemp', side_effect=mkstemp_observing):
            auth.save_credentials({'github_token': 'token'})

        self.assertEqual(created_modes, [0o600])
        self.assertEqual(self.mode(auth.credentials_path()), 0o600)

    def test_round_trips_through_load(self):
        auth.save_credentials({'github_token': 'token', 'username': 'someone'})
        self.assertEqual(auth.load_token(), 'token')
        self.assertEqual(auth.load_credentials()['username'], 'someone')

    def test_existing_wide_login_never_writes_through_wide_file(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o755)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o644)

        real_fdopen = os.fdopen
        seen = []

        class RecordingHandle:
            def __init__(self, handle):
                self._handle = handle

            def write(self, data):
                seen.append((stat.S_IMODE(os.fstat(self._handle.fileno()).st_mode),
                             stat.S_IMODE(directory.stat().st_mode)))
                return self._handle.write(data)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self._handle.close()
                return False

        def fdopen_observing(*args, **kwargs):
            return RecordingHandle(real_fdopen(*args, **kwargs))

        with patch.object(auth.os, 'fdopen', side_effect=fdopen_observing):
            auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assertTrue(seen)
        for file_mode, dir_mode in seen:
            self.assertEqual(file_mode, 0o600)
            self.assertEqual(dir_mode, 0o700)
        self.assertEqual(self.mode(directory), 0o700)
        self.assertEqual(self.mode(legacy), 0o600)
        self.assertEqual(auth.load_token(), 'NEW_TOKEN')

    def test_open_descriptor_does_not_see_new_token(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o755)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o644)
        fd = os.open(legacy, os.O_RDONLY)
        self.addCleanup(os.close, fd)

        auth.save_credentials({'github_token': 'NEW_TOKEN'})

        os.lseek(fd, 0, os.SEEK_SET)
        self.assertNotIn('NEW_TOKEN', os.read(fd, 4096).decode())
        self.assertEqual(auth.load_token(), 'NEW_TOKEN')
        self.assertEqual(self.mode(legacy), 0o600)

    def test_serialization_failure_leaves_existing_credentials_untouched(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)

        with self.assertRaises(TypeError):
            auth.save_credentials({'github_token': set()})

        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))
        self.assertEqual(self.mode(legacy), 0o600)
        self.assertEqual(auth.load_token(), 'OLD_TOKEN')
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])

    def test_failed_replace_keeps_existing_credentials_and_cleans_temp_file(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)

        with patch.object(auth.os, 'replace', side_effect=OSError('replace failed')):
            with self.assertRaises(OSError):
                auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))
        self.assertEqual(self.mode(legacy), 0o600)
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])

    def test_interrupt_during_save_cleans_temp_file(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)

        with patch.object(auth.os, 'replace', side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])

    def test_early_failure_closes_temp_fd_and_cleans_temp_file(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)

        real_mkstemp = tempfile.mkstemp
        fds = []

        def mkstemp_observing(*args, **kwargs):
            fd, name = real_mkstemp(*args, **kwargs)
            fds.append(fd)
            return fd, name

        with patch.object(auth.tempfile, 'mkstemp', side_effect=mkstemp_observing):
            with patch.object(auth.os, 'fdopen', side_effect=OSError('fdopen failed')):
                with self.assertRaises(OSError):
                    auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assertEqual(len(fds), 1)
        closed = True
        try:
            os.fstat(fds[0])
            closed = False
        except OSError:
            pass
        if not closed:
            os.close(fds[0])
        self.assertTrue(closed)
        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])

    def test_shorter_credentials_replace_previous_content(self):
        auth.save_credentials({'github_token': 'LONG_OLD_TOKEN', 'github_username': 'long-user', 'created_at': '123'})
        auth.save_credentials({'github_token': 'S'})
        self.assertEqual(auth.load_credentials(), {'github_token': 'S'})
        self.assertEqual(json.loads(auth.credentials_path().read_text()), {'github_token': 'S'})

    def test_restrictive_umask_leaves_owner_only_file(self):
        previous_umask = os.umask(0o777)
        self.addCleanup(os.umask, previous_umask)
        auth.save_credentials({'github_token': 'token'})
        path = auth.credentials_path()
        self.assertEqual(self.mode(path.parent), 0o700)
        self.assertEqual(self.mode(path), 0o600)
        self.assertEqual(auth.load_token(), 'token')


if __name__ == '__main__':
    unittest.main()
