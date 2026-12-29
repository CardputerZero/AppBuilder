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

    def capture_opened_files(self):
        real_open = os.open
        created = []

        def open_observing(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            created.append((Path(path), fd, stat.S_IMODE(os.fstat(fd).st_mode)))
            return fd

        return patch.object(auth.os, 'open', side_effect=open_observing), created

    def assert_opened_fds_closed(self, created):
        leaked = []
        for _, fd, _ in created:
            try:
                os.fstat(fd)
            except OSError:
                continue
            try:
                os.close(fd)
            except OSError:
                pass
            leaked.append(fd)
        self.assertEqual(leaked, [])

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
        with patch.object(auth.os, 'chmod'):
            auth.save_credentials({'github_token': 'token'})

        self.assertEqual(self.mode(auth.credentials_path()), 0o600)

    def test_created_file_is_owner_only_inside_credentials_directory(self):
        opener, created = self.capture_opened_files()
        with opener:
            auth.save_credentials({'github_token': 'token'})

        self.assertEqual(len(created), 1)
        created_path, _, creation_mode = created[0]
        self.assert_opened_fds_closed(created)
        self.assertEqual(creation_mode, 0o600)
        self.assertEqual(created_path.parent, auth.credentials_path().parent)
        self.assertEqual(self.mode(auth.credentials_path()), 0o600)
        self.assertEqual(sorted(path.name for path in auth.credentials_path().parent.iterdir()), ['credentials'])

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

        opener, created = self.capture_opened_files()
        with opener:
            with self.assertRaises(TypeError):
                auth.save_credentials({'github_token': set()})

        self.assert_opened_fds_closed(created)
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])
        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))
        self.assertEqual(self.mode(legacy), 0o600)
        self.assertEqual(auth.load_token(), 'OLD_TOKEN')

    def test_failed_replace_keeps_existing_credentials_and_cleans_temp_file(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)

        opener, created = self.capture_opened_files()
        with opener, \
                patch.object(auth.os, 'replace', side_effect=OSError('replace failed')), \
                patch.object(auth.os, 'rename', side_effect=OSError('replace failed')):
            with self.assertRaises(OSError):
                auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assert_opened_fds_closed(created)
        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))
        self.assertEqual(self.mode(legacy), 0o600)
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])

    def test_temp_chmod_failure_cleans_temp_file_and_closes_fd(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)
        real_chmod = os.chmod

        def chmod_failing_on_temp(path, mode, *args, **kwargs):
            if Path(path) == directory:
                return real_chmod(path, mode, *args, **kwargs)
            raise OSError('chmod failed')

        opener, created = self.capture_opened_files()
        with opener, patch.object(auth.os, 'chmod', side_effect=chmod_failing_on_temp):
            with self.assertRaises(OSError):
                auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assert_opened_fds_closed(created)
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])
        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))
        self.assertEqual(self.mode(legacy), 0o600)

    def test_cleanup_failure_does_not_mask_original_error(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)

        opener, created = self.capture_opened_files()
        with opener, \
                patch.object(auth.os, 'replace', side_effect=OSError('replace failed')), \
                patch.object(auth.os, 'rename', side_effect=OSError('replace failed')), \
                patch.object(auth.os, 'unlink', side_effect=PermissionError('unlink denied')):
            with self.assertRaises(OSError) as caught:
                auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assert_opened_fds_closed(created)
        self.assertEqual(str(caught.exception), 'replace failed')
        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))

    def test_close_failure_still_removes_temp_file(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)
        real_close = os.close

        def close_failing(fd):
            real_close(fd)
            raise OSError('close failed')

        opener, created = self.capture_opened_files()
        with opener, \
                patch.object(auth.os, 'fdopen', side_effect=OSError('fdopen failed')), \
                patch.object(auth.os, 'close', side_effect=close_failing):
            with self.assertRaises(OSError) as caught:
                auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assert_opened_fds_closed(created)
        self.assertEqual(str(caught.exception), 'fdopen failed')
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])
        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))

    def test_write_failure_cleans_temp_file_and_closes_fd(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)

        real_fdopen = os.fdopen

        class FailingWriter:
            def __init__(self, handle):
                self._handle = handle

            def write(self, data):
                raise OSError('write failed')

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self._handle.close()
                return False

        def fdopen_failing(*args, **kwargs):
            return FailingWriter(real_fdopen(*args, **kwargs))

        opener, created = self.capture_opened_files()
        with opener, patch.object(auth.os, 'fdopen', side_effect=fdopen_failing):
            with self.assertRaises(OSError):
                auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assert_opened_fds_closed(created)
        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])

    def test_interrupt_during_save_cleans_temp_file(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)

        opener, created = self.capture_opened_files()
        with opener, \
                patch.object(auth.os, 'replace', side_effect=KeyboardInterrupt()), \
                patch.object(auth.os, 'rename', side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assert_opened_fds_closed(created)
        self.assertEqual(legacy.read_text(), json.dumps({'github_token': 'OLD_TOKEN'}))
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['credentials'])

    def test_early_failure_closes_temp_fd_and_cleans_temp_file(self):
        directory = self.home / '.czdev'
        directory.mkdir(mode=0o700)
        legacy = directory / 'credentials'
        legacy.write_text(json.dumps({'github_token': 'OLD_TOKEN'}))
        os.chmod(legacy, 0o600)

        opener, created = self.capture_opened_files()
        with opener, patch.object(auth.os, 'fdopen', side_effect=OSError('fdopen failed')):
            with self.assertRaises(OSError):
                auth.save_credentials({'github_token': 'NEW_TOKEN'})

        self.assertEqual(len(created), 1)
        self.assert_opened_fds_closed(created)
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
