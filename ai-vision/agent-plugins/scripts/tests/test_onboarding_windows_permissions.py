from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_onboarding import config


FILE_ADD_FILE = 0x0002
FILE_ADD_SUBDIRECTORY = 0x0004
FILE_DELETE_CHILD = 0x0040
DELETE = 0x00010000
ACL_WRITE_ACCESS = 0x000E0000


class FakeWindowsCredentialStore(config.WindowsCredentialStore):
    """Provide current-user access checks without calling the Windows kernel."""

    def __init__(self, managed, denied_access, opened):
        self.managed = managed
        self.denied_access = denied_access
        self.opened = opened

    def validate(self, path, *, directory=False):
        return path.is_dir() if directory else path.is_file()

    @contextmanager
    def checked_handle(self, path, access, *, directory=False):
        if not self.validate(path, directory=directory):
            raise FileNotFoundError(path)
        self.opened.append((path, access))
        if self.denied_access.get(path, 0) & access:
            error = PermissionError(path)
            error.winerror = 5
            raise error
        yield object()

    def require_host_acl_copy(self, paths):
        # Descriptor assignability is checked against real NTFS in the Windows probe.
        pass


class WindowsCodexWriteAccessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.profile = self.root / "Codex home"
        self.profile.mkdir()
        self.managed = self.profile / "aivision" / "codex"
        self.hook = self.managed / "versions" / "example" / "hooks" / "cdxhooks.exe"
        self.host_config = self.profile / "config.toml"
        self.hooks_config = self.profile / "hooks.json"
        self.denied_access = {}
        self.opened = []
        self.enterContext(patch.object(
            config, "WindowsCredentialStore",
            side_effect=lambda managed: FakeWindowsCredentialStore(managed, self.denied_access, self.opened),
        ))

    def check_access(self, *host_paths, additional_files=()):
        config.check_windows_codex_write_access(self.managed, self.hook, host_paths, additional_files=additional_files)

    def assert_access_checked(self, path, rights):
        self.assertTrue(any(checked == path and (access & rights) == rights for checked, access in self.opened),
                        f"required access 0x{rights:x} was not checked for {path.name}")

    def test_rejects_home_where_current_user_cannot_create_managed_directory(self):
        self.denied_access[self.profile] = FILE_ADD_SUBDIRECTORY

        with self.assertRaises(OSError):
            self.check_access()

        self.assert_access_checked(self.profile, FILE_ADD_SUBDIRECTORY)
        self.assertEqual(list(self.profile.iterdir()), [])

    def test_checks_nearest_existing_parent_for_an_absent_home(self):
        self.profile.rmdir()
        self.denied_access[self.root] = FILE_ADD_SUBDIRECTORY

        with self.assertRaises(OSError):
            self.check_access(self.host_config)

        self.assert_access_checked(self.root, FILE_ADD_SUBDIRECTORY)
        self.assertFalse(self.profile.exists())

    def test_allows_absent_home_when_existing_ancestor_can_create_subdirectories(self):
        self.profile.rmdir()
        self.denied_access[self.root] = FILE_ADD_FILE

        self.check_access(self.host_config, self.hooks_config)

        self.assert_access_checked(self.root, FILE_ADD_SUBDIRECTORY)
        self.assertFalse(self.profile.exists())

    def test_rejects_host_configuration_that_cannot_be_replaced(self):
        self.host_config.write_bytes(b'[features]\nhooks = false\n')
        self.denied_access[self.profile] = FILE_DELETE_CHILD
        self.denied_access[self.host_config] = DELETE

        with self.assertRaises(OSError):
            self.check_access(self.host_config)

        self.assert_access_checked(self.host_config, DELETE)
        self.assert_access_checked(self.profile, FILE_DELETE_CHILD)
        self.assertEqual(self.host_config.read_bytes(), b'[features]\nhooks = false\n')
        self.assertEqual(list(self.profile.iterdir()), [self.host_config])

    def test_allows_checked_writes_without_changing_existing_profile(self):
        self.hook.parent.mkdir(parents=True)
        self.hook.write_bytes(b"hook fixture")
        self.host_config.write_bytes(b'[features]\nhooks = false\n')
        self.hooks_config.write_bytes(b'{"hooks":{}}\n')
        runtime = self.managed / "hook_runtime.py"
        runtime.write_bytes(b"# runtime fixture\n")
        host_backup = self.host_config.with_name("config.toml.aivision-backup")
        host_backup.write_bytes(b"# backup fixture\n")
        self.denied_access[self.host_config] = DELETE
        paths = (self.host_config, self.hooks_config, host_backup, self.hook, runtime)
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}

        self.check_access(self.host_config, self.hooks_config, host_backup, additional_files=(runtime.name,))

        self.assert_access_checked(self.profile, FILE_ADD_FILE)
        self.assert_access_checked(self.profile, FILE_DELETE_CHILD)
        for path in (self.managed, self.hook.parent, runtime):
            with self.subTest(path=path):
                self.assert_access_checked(path, ACL_WRITE_ACCESS)
        self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}, before)


class ConfigTransactionRollbackTests(unittest.TestCase):
    def test_failed_restore_does_not_stop_rollback_or_mask_original_error(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            ingest = root / 'ingest.json'
            hooks = root / 'hooks.json'
            for path in (ingest, hooks):
                path.write_bytes(b'original')

            def atomic_writer(path, content, mode):
                if path == hooks and content == b'original':
                    raise PermissionError('configuration became non-replaceable')
                config.atomic_write(path, content, mode)

            confirmation_error = RuntimeError('installation confirmation failed')
            with self.assertRaises(RuntimeError) as raised:
                with config.ConfigTransaction(atomic_writer=atomic_writer) as transaction:
                    transaction.write(ingest, 'updated')
                    transaction.write(hooks, 'updated')
                    raise confirmation_error

            self.assertIs(raised.exception, confirmation_error)
            self.assertIn('Rollback could not restore hooks.json (PermissionError)', confirmation_error.__notes__)
            self.assertEqual(ingest.read_bytes(), b'original')
