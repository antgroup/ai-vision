"""Small, reversible edits to the Agent's native configuration files."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import tomllib
from uuid import uuid4


def read_object(path: Path) -> dict:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name}: expected a JSON object")
    return value


def atomic_write(path: Path, content: bytes, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(content)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class WindowsCredentialStore:
    """Protect a Windows Agent's managed storage before writing credentials."""

    OWNER_GROUP = 0x00000003
    OWNER_GROUP_DACL = 0x00000007
    PROTECTED_DACL = 0x80000000
    UNPROTECTED_DACL = 0x20000000
    DACL_PROTECTED = 0x1000
    FILE_ADD_FILE = 0x00000002
    FILE_ADD_SUBDIRECTORY = 0x00000004
    FILE_DELETE_CHILD = 0x00000040
    FILE_READ_ATTRIBUTES = 0x00000080
    DELETE = 0x00010000
    WRITE_OWNER = 0x00080000
    ACL_WRITE_ACCESS = 0x000E0000  # READ_CONTROL | WRITE_DAC | WRITE_OWNER
    # Generic write/all, delete, change permissions/owner, and NTFS write/delete-child rights.
    MUTATING_ACCESS = 0x500D0156
    # Ancestors may allow creating siblings. Reject rights that can replace this path.
    REPLACING_ACCESS = 0x100D0040
    # GENERIC_READ and FILE_READ_DATA give access to stored credential bytes.
    FILE_CONTENT_READ_ACCESS = 0x80000001

    def __init__(self, managed):
        import ctypes
        from ctypes import wintypes as win

        self.managed = managed
        self.ctypes = ctypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        security = ctypes.WinDLL('advapi32', use_last_error=True)
        pointer = ctypes.c_void_p
        ptr = ctypes.POINTER

        def api(dll, name, result, *args):
            function = getattr(dll, name)
            function.restype = result
            function.argtypes = args
            return function

        class SecurityAttributes(ctypes.Structure):
            _fields_ = [('length', win.DWORD), ('descriptor', pointer), ('inherit_handle', win.BOOL)]

        class FileInformation(ctypes.Structure):
            _fields_ = [('attributes', win.DWORD), ('created', win.FILETIME), ('accessed', win.FILETIME),
                        ('written', win.FILETIME), ('volume', win.DWORD), ('size_high', win.DWORD),
                        ('size_low', win.DWORD), ('links', win.DWORD), ('index_high', win.DWORD), ('index_low', win.DWORD)]

        self.attributes = SecurityAttributes
        self.file_information = FileInformation
        self.volume_path = api(kernel, 'GetVolumePathNameW', win.BOOL, win.LPCWSTR, win.LPWSTR, win.DWORD)
        self.volume_info = api(kernel, 'GetVolumeInformationW', win.BOOL, win.LPCWSTR, win.LPWSTR, win.DWORD,
                               win.PDWORD, win.PDWORD, win.PDWORD, win.LPWSTR, win.DWORD)
        self.create_directory = api(kernel, 'CreateDirectoryW', win.BOOL, win.LPCWSTR, ptr(SecurityAttributes))
        self.open_file = api(kernel, 'CreateFileW', win.HANDLE, win.LPCWSTR, win.DWORD, win.DWORD, pointer,
                             win.DWORD, win.DWORD, win.HANDLE)
        self.get_attributes = api(kernel, 'GetFileAttributesW', win.DWORD, win.LPCWSTR)
        self.get_file_info = api(kernel, 'GetFileInformationByHandle', win.BOOL, win.HANDLE, ptr(FileInformation))
        self.close = api(kernel, 'CloseHandle', win.BOOL, win.HANDLE)
        self.free = api(kernel, 'LocalFree', win.HLOCAL, win.HLOCAL)
        # The process token pseudo-handle (GetCurrentProcessToken) is query-only and needs no CloseHandle.
        token = win.HANDLE(-4)
        token_info = api(security, 'GetTokenInformation', win.BOOL, win.HANDLE, win.DWORD,
                         pointer, win.DWORD, win.PDWORD)
        self.convert_sid = api(security, 'ConvertSidToStringSidW', win.BOOL, pointer, ptr(win.LPWSTR))
        self.make_descriptor = api(security, 'ConvertStringSecurityDescriptorToSecurityDescriptorW', win.BOOL,
                                   win.LPCWSTR, win.DWORD, ptr(pointer), win.PDWORD)
        self.get_dacl = api(security, 'GetSecurityDescriptorDacl', win.BOOL,
                            pointer, ptr(win.BOOL), ptr(pointer), ptr(win.BOOL))
        self.get_owner = api(security, 'GetSecurityDescriptorOwner', win.BOOL, pointer, ptr(pointer), ptr(win.BOOL))
        self.get_security = api(security, 'GetSecurityInfo', win.DWORD, win.HANDLE, win.DWORD, win.DWORD,
                                ptr(pointer), ptr(pointer), ptr(pointer), ptr(pointer), ptr(pointer))
        self.get_ace = api(security, 'GetAce', win.BOOL, pointer, win.DWORD, ptr(pointer))
        self.get_descriptor_control = api(security, 'GetSecurityDescriptorControl', win.BOOL,
                                          pointer, ptr(win.WORD), win.PDWORD)
        self.set_security = api(security, 'SetSecurityInfo', win.DWORD, win.HANDLE, win.DWORD, win.DWORD,
                                pointer, pointer, pointer, pointer)

        class TokenUser(ctypes.Structure):
            _fields_ = [('sid', pointer), ('attributes', win.DWORD)]

        required = win.DWORD()
        token_info(token, 1, None, 0, ctypes.byref(required))  # TokenUser
        data = ctypes.create_string_buffer(required.value)
        if not required.value or not token_info(token, 1, data, required, ctypes.byref(required)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.user_sid = self.sid_string(TokenUser.from_buffer(data).sid)

    def sid_string(self, pointer):
        ctypes = self.ctypes
        from ctypes import wintypes as win

        sid = win.LPWSTR()
        if not self.convert_sid(pointer, ctypes.byref(sid)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return sid.value
        finally:
            self.free(ctypes.cast(sid, ctypes.c_void_p))

    @contextmanager
    def descriptor(self, directory):
        ctypes = self.ctypes
        flags = 'OICI' if directory else ''
        sddl = f'O:{self.user_sid}D:P(A;{flags};FA;;;{self.user_sid})'
        descriptor = ctypes.c_void_p()
        if not self.make_descriptor(sddl, 1, ctypes.byref(descriptor), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield descriptor
        finally:
            self.free(descriptor)

    def require_ntfs(self, path):
        ctypes = self.ctypes
        from ctypes import wintypes as win

        volume = ctypes.create_unicode_buffer(1024)
        filesystem = ctypes.create_unicode_buffer(32)
        flags = win.DWORD()
        if (not self.volume_path(str(path), volume, len(volume))
                or not self.volume_info(volume, None, 0, None, None, ctypes.byref(flags), filesystem, len(filesystem))
                or filesystem.value != 'NTFS' or not flags.value & 0x00000008):  # FILE_PERSISTENT_ACLS
            raise OSError('NTFS with persistent ACLs is required')

    @contextmanager
    def checked_handle(self, path, access, *, directory=False):
        ctypes = self.ctypes
        # OPEN_REPARSE_POINT and BACKUP_SEMANTICS open the object without following a final link.
        handle = self.open_file(str(path), access, 7, None, 3, 0x02200000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            information = self.file_information()
            if not self.get_file_info(handle, ctypes.byref(information)):
                raise ctypes.WinError(ctypes.get_last_error())
            check_windows_credentials_attributes(information.attributes, information.links, directory)
            yield handle
        finally:
            self.close(handle)

    def create_private_directory(self, path, *, existing_ok=False):
        with self.descriptor(True) as descriptor:
            attributes = self.attributes(self.ctypes.sizeof(self.attributes), descriptor, False)
            if self.create_directory(str(path), self.ctypes.byref(attributes)):
                return True
            error = self.ctypes.get_last_error()
            if existing_ok and error == 183:  # ERROR_ALREADY_EXISTS
                return False
            raise self.ctypes.WinError(error)

    def create_private_file(self, path):
        from msvcrt import open_osfhandle

        ctypes = self.ctypes
        with self.descriptor(False) as descriptor:
            attributes = self.attributes(ctypes.sizeof(self.attributes), descriptor, False)
            # CREATE_NEW with the final private ACL instead of inheriting the parent ACL.
            handle = self.open_file(str(path), 0x40000000, 7, ctypes.byref(attributes), 1, 0x80, None)
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
        try:
            return open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        except OSError:
            self.close(handle)
            path.unlink(missing_ok=True)
            raise

    def protect(self, path, *, directory=False):
        if directory and self.create_private_directory(path, existing_ok=True):
            return
        self.protect_existing(path, directory=directory)

    def protect_existing(self, path, *, directory=False):
        ctypes = self.ctypes
        from ctypes import wintypes as win

        with self.descriptor(directory) as descriptor:
            self.validate(path, directory=directory)
            # MAXIMUM_ALLOWED prevents SetSecurityInfo from propagating the new ACL to existing children.
            # For a file, only request security and attribute access alongside the open temporary write handle.
            access = 0x02000000 if directory else self.ACL_WRITE_ACCESS | self.FILE_READ_ATTRIBUTES
            with self.checked_handle(path, access, directory=directory) as handle:
                owner = ctypes.c_void_p()
                dacl = ctypes.c_void_p()
                present, defaulted = win.BOOL(), win.BOOL()
                if (not self.get_owner(descriptor, ctypes.byref(owner), ctypes.byref(defaulted))
                        or not self.get_dacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted))
                        or not owner or not present or not dacl):
                    raise OSError('Could not build the current user ACL')
                # SE_FILE_OBJECT with OWNER, DACL and PROTECTED_DACL security information.
                error = self.set_security(handle, 1, 0x80000005, owner, None, dacl, None)
                if error:
                    raise ctypes.WinError(error)

    def require_access(self, path, access, *, directory=False):
        # OPEN_EXISTING asks the kernel to check the current token without changing the path.
        with self.checked_handle(path, access | self.FILE_READ_ATTRIBUTES, directory=directory):
            pass

    def require_replace_access(self, path):
        try:
            self.require_access(path, self.DELETE)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 5:  # ERROR_ACCESS_DENIED
                raise
            self.require_access(path.parent, self.FILE_DELETE_CHILD, directory=True)

    def require_host_acl_copy(self, paths):
        if not paths:
            return
        # WRITE_OWNER alone does not grant the right to assign every original owner/group.
        # Check the assignment on an empty scratch file without copying the original DACL.
        with tempfile.TemporaryDirectory(prefix='aivision-acl-probe-') as temp:
            probe = Path(temp) / 'owner-check'
            os.close(self.create_private_file(probe))
            with self.checked_handle(probe, self.WRITE_OWNER | self.FILE_READ_ATTRIBUTES) as handle:
                for path in paths:
                    with self.file_security(path) as (owner, group, _, _):
                        error = self.set_security(handle, 1, self.OWNER_GROUP, owner, group, None, None)
                    if error:
                        raise self.ctypes.WinError(error)

    @staticmethod
    def codex_hook_directories(hook_path):
        hooks = hook_path.parent
        return hooks.parent.parent, hooks.parent, hooks

    def missing_directories(self, directory):
        missing = []
        while not self.validate(directory, directory=True):
            if directory == directory.parent:
                raise FileNotFoundError(directory)
            missing.append(directory)
            directory = directory.parent
        return directory, tuple(reversed(missing))

    def validate(self, path, *, directory=False):
        attributes = self.get_attributes(str(path))
        if attributes == 0xFFFFFFFF:  # INVALID_FILE_ATTRIBUTES
            error = self.ctypes.get_last_error()
            if error in (2, 3):  # ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND
                return False
            raise self.ctypes.WinError(error)
        # GetFileAttributes returns the link's own flags. lstat supplies the hard-link count.
        links = 1 if directory or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT else path.lstat().st_nlink
        check_windows_credentials_attributes(attributes, links, directory)
        return True

    @contextmanager
    def file_security(self, path, *, directory=False):
        ctypes = self.ctypes

        owner, group, dacl, descriptor = (ctypes.c_void_p() for _ in range(4))
        # READ_CONTROL | FILE_READ_ATTRIBUTES
        with self.checked_handle(path, 0x00020080, directory=directory) as handle:
            error = self.get_security(handle, 1, self.OWNER_GROUP_DACL, ctypes.byref(owner), ctypes.byref(group),
                                      ctypes.byref(dacl), None, ctypes.byref(descriptor))
        if error:
            raise ctypes.WinError(error)
        try:
            yield owner, group, dacl, descriptor
        finally:
            self.free(descriptor)

    def require_trusted(self, path, *, directory=False, ancestor=False, private=False):
        """Reject untrusted mutation rights and, for credentials, content read rights."""
        ctypes = self.ctypes
        trusted = {
            self.user_sid,
            'S-1-5-18',  # SYSTEM
            'S-1-5-32-544',  # Administrators
            'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464',  # TrustedInstaller
        }
        unsafe_rights = self.REPLACING_ACCESS if ancestor else self.MUTATING_ACCESS
        if private:
            unsafe_rights |= self.FILE_CONTENT_READ_ACCESS
        with self.file_security(path, directory=directory) as (owner, _, dacl, _):
            if not owner or self.sid_string(owner) not in trusted or not dacl:
                raise OSError('Windows storage is not owned by a trusted account')
            # ACL header's AceCount field is a WORD at offset four.
            ace_count = ctypes.c_uint16.from_address(dacl.value + 4).value
            for index in range(ace_count):
                ace = ctypes.c_void_p()
                if not self.get_ace(dacl, index, ctypes.byref(ace)):
                    raise ctypes.WinError(ctypes.get_last_error())
                ace_type, ace_flags = (ctypes.c_uint8.from_address(ace.value + offset).value for offset in (0, 1))
                if ace_flags & 0x08 or ace_type == 1:  # Inherit-only or ACCESS_DENIED_ACE
                    continue
                if ace_type != 0:  # ACCESS_ALLOWED_ACE
                    raise OSError('Windows storage has an unsupported ACL entry')
                rights = ctypes.c_uint32.from_address(ace.value + 4).value
                if rights & unsafe_rights and self.sid_string(ace.value + 8) not in trusted:
                    if private and rights & self.FILE_CONTENT_READ_ACCESS:
                        raise OSError('Windows stored credentials grant read access to another account')
                    raise OSError('Windows storage grants write access to another account')

    def copy_file_acl(self, source, destination):
        ctypes = self.ctypes
        from ctypes import wintypes as win

        with self.file_security(source) as (owner, group, dacl, descriptor):
            control, revision = win.WORD(), win.DWORD()
            if not self.get_descriptor_control(descriptor, ctypes.byref(control), ctypes.byref(revision)):
                raise ctypes.WinError(ctypes.get_last_error())
            inheritance = self.PROTECTED_DACL if control.value & self.DACL_PROTECTED else self.UNPROTECTED_DACL
            with self.checked_handle(destination, 0x000E0080) as handle:
                error = self.set_security(handle, 1, self.OWNER_GROUP_DACL | inheritance, owner, group, dacl, None)
            if error:
                raise ctypes.WinError(error)

    def require_trusted_profile(self):
        profile = self.managed.parent.parent
        ancestors = profile.parents
        existing = None
        for path in (*reversed(ancestors), profile, self.managed.parent, self.managed):
            if not self.validate(path, directory=True):
                break
            self.require_trusted(path, directory=True, ancestor=path in ancestors)
            existing = path
        if existing is None:
            raise OSError('Could not find an existing Windows profile volume')
        return existing

    def require_trusted_files(self, paths, *, private=False):
        for path in paths:
            if self.validate(path):
                self.require_trusted(path, private=private)

    def atomic_write(self, path, content, mode=0o600, *, preserve_acl=False):
        temporary = None
        try:
            if (not self.validate(self.managed.parent, directory=True)
                    or not self.validate(self.managed, directory=True) or path.parent != self.managed):
                raise OSError('Managed directory changed')
            existing = self.validate(path)
            staged = self.managed / f'.aivision-{uuid4().hex}'
            fd = self.create_private_file(staged)
            temporary = staged
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
            if preserve_acl and existing:
                # Preserve the original ACL on the staged file before the rename.
                self.copy_file_acl(path, temporary)
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def check_windows_credentials_attributes(attributes, links, directory):
    if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError('Managed installation path is a reparse point')
    if directory != bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY):
        raise OSError('Managed installation path has the wrong type')
    if not directory and (links != 1 or attributes & stat.FILE_ATTRIBUTE_READONLY):
        raise OSError('Managed credential is not a regular writable file with one link')


WINDOWS_CREDENTIAL_FILES = ('ingest.json', 'ingest-token.json', 'pending-installation.json')


def windows_managed_paths(managed, names, *, include_backups):
    if include_backups:
        names += tuple(name + '.aivision-backup' for name in names)
    return [managed / name for name in names]


def check_windows_codex_storage(managed):
    store = WindowsCredentialStore(managed)
    store.require_ntfs(store.require_trusted_profile())


def check_windows_codex_write_access(managed, hook_path, host_paths, *, additional_files=()):
    store = WindowsCredentialStore(managed)
    protected_dirs = (managed.parent, managed, *store.codex_hook_directories(hook_path))
    parent, missing = store.missing_directories(hook_path.parent)
    if missing and parent not in protected_dirs:
        store.require_access(parent, store.FILE_ADD_SUBDIRECTORY, directory=True)
    for directory in protected_dirs:
        if directory not in missing:
            store.require_access(directory, store.ACL_WRITE_ACCESS, directory=True)
    managed_files = windows_managed_paths(managed, (*WINDOWS_CREDENTIAL_FILES, *additional_files), include_backups=True)
    for path in managed_files:
        if store.validate(path):
            store.require_access(path, store.ACL_WRITE_ACCESS)
    # The managed directories are created or protected before staging files. The host
    # profile keeps its own ACL, so check the rights on the original destinations.
    profile = managed.parent.parent
    to_preserve = []
    if host_paths and profile not in missing:
        store.require_access(profile, store.FILE_ADD_FILE, directory=True)
        for path in host_paths:
            if store.validate(path):
                store.require_replace_access(path)
                if path.name in ('config.toml', 'hooks.json'):
                    to_preserve.append(path)
    store.require_host_acl_copy(to_preserve)


def require_windows_codex_files(store, additional_files, *, include_backups):
    managed = store.managed
    credentials = windows_managed_paths(managed, WINDOWS_CREDENTIAL_FILES, include_backups=include_backups)
    store.require_trusted_files(credentials, private=True)
    store.require_trusted_files(windows_managed_paths(managed, additional_files, include_backups=include_backups))


def check_windows_saved_credentials(managed, *, additional_files=(), include_backups=False):
    store = WindowsCredentialStore(managed)
    store.require_trusted_profile()
    require_windows_codex_files(store, additional_files, include_backups=include_backups)


def prepare_windows_credentials(managed, *, additional_files=(), protect_parent=False):
    security = WindowsCredentialStore(managed)
    paths = windows_managed_paths(managed, (*WINDOWS_CREDENTIAL_FILES, *additional_files), include_backups=True)
    if protect_parent:
        security.require_ntfs(security.require_trusted_profile())
        require_windows_codex_files(security, additional_files, include_backups=True)
        _, missing = security.missing_directories(managed)
        for directory in (managed.parent, managed):
            if directory not in missing:
                security.protect_existing(directory, directory=True)
        for directory in missing:
            security.create_private_directory(directory)
    else:
        security.validate(managed.parent, directory=True)
        managed.parent.mkdir(parents=True, exist_ok=True)
        security.validate(managed.parent, directory=True)
        security.validate(managed, directory=True)
        security.require_ntfs(managed.parent)
        security.protect(managed, directory=True)
    for path in paths:
        if security.validate(path):
            security.protect(path)
    return security.atomic_write


class ConfigTransaction:
    """Snapshot exact bytes before native commands or writes; restore on failure."""
    def __init__(self, *, atomic_writer=None):
        self.originals = {}
        self.removed = set()
        self.atomic_writer = atomic_writer or atomic_write

    @staticmethod
    def snapshot(path: Path):
        try:
            return path.read_bytes(), stat.S_IMODE(path.stat().st_mode)
        except FileNotFoundError:
            return None

    def watch(self, path: Path):
        path = path.resolve()
        if path not in self.originals:
            self.originals[path] = self.snapshot(path)

    def write(self, path: Path, content: str, private=False):
        path = path.resolve()
        self.watch(path)
        old = self.originals[path]
        mode = 0o600 if private or old is None else old[1]
        if old is not None and old[0] == content.encode() and old[1] == mode:
            return
        self.atomic_writer(path, content.encode(), mode)

    def remove(self, path: Path):
        """Remove managed code without retaining a source backup after success."""
        if path.is_symlink():
            raise ValueError("Refusing to remove managed code through a symlink")
        path = path.resolve()
        self.watch(path)
        self.removed.add(path)
        path.unlink(missing_ok=True)

    def json(self, path, value, private=False):
        self.write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n", private)

    def __enter__(self):
        return self

    def rollback(self, error):
        for path, previous in reversed(self.originals.items()):
            # Explicit watches also cover changes made by native subprocesses.
            try:
                if not path.is_symlink() and self.snapshot(path) == previous:
                    continue
            except OSError:
                # If we cannot inspect the current file, still attempt to restore it.
                pass
            try:
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    self.atomic_writer(path, *previous)
            except Exception as restore_error:
                error.add_note(f'Rollback could not restore {path.name} ({type(restore_error).__name__})')

    def __exit__(self, error_type, error, tb):
        if error_type:
            self.rollback(error)
        else:
            for path, previous in self.originals.items():
                if path not in self.removed and previous is not None and path.read_bytes() != previous[0]:
                    # Never keep raw credentials in an unprotected backup.
                    self.atomic_writer(path.with_name(path.name + ".aivision-backup"), previous[0], 0o600)
        return False


def codex_features(content: str) -> dict:
    features = tomllib.loads(content).get("features", {})
    if not isinstance(features, dict):
        raise ValueError('Codex features must be a TOML table')
    return features


def enable_feature(content: str, feature: str) -> str:
    if codex_features(content).get(feature) is True:
        return content
    header = re.search(r"(?m)^\s*\[features\][ \t]*(?:#[^\n]*)?$", content)
    if header:
        next_table = re.search(r"(?m)^\s*\[", content[header.end():])
        end = header.end() + next_table.start() if next_table else len(content)
        section = content[header.end():end]
        key = re.compile(rf"(?m)^([ \t]*{re.escape(feature)}[ \t]*=[ \t]*)(?:true|false)([ \t]*(?:#[^\n]*)?)$")
        if key.search(section):
            section = key.sub(r"\g<1>true\g<2>", section)
        else:
            section = f"\n{feature} = true" + section
        result = content[:header.end()] + section.rstrip() + "\n" + content[end:]
    else:
        result = content.rstrip() + f"\n[features]\n{feature} = true\n"
    if codex_features(result).get(feature) is not True:
        raise ValueError("Cannot safely update the hooks feature")
    return result


def merge_hooks(doc: dict, command: str, binary: str, events: list[str]) -> dict:
    hooks = doc.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hooks must be an object; original configuration was preserved")
    marker = f"__aivision_{binary}__"
    for event in events:
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f"hooks.{event} must be an array")
        kept = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError(f"hooks.{event} contains an invalid entry")
            owned = marker in entry or any(
                isinstance(h, dict) and isinstance(h.get("command"), str)
                and Path(h["command"].strip('"\'')).name in {binary, binary + ".exe"}
                for h in entry.get("hooks", [])
            )
            if not owned:
                kept.append(entry)
        kept.append({marker: True, "matcher": ".*", "hooks": [{
            "type": "command", "command": command, "timeout": 3 if event == "SessionEnd" else 30,
        }]})
        hooks[event] = kept
    return doc


def kimi_hooks(content: str, command: str, *, include_interrupt: bool = False) -> str:
    tomllib.loads(content)
    begin, end = "# AIVISION-KIMI-BEGIN", "# AIVISION-KIMI-END"
    block = begin + "\n" + "\n".join(
        f'[[hooks]]\nevent = "{event}"\ncommand = {json.dumps(command)}\nmatcher = ""\ntimeout = 30\n'
        for event in (("Stop", "StopFailure", "Interrupt") if include_interrupt else ("Stop", "StopFailure"))
    ) + end
    if begin in content or end in content:
        if content.count(begin) != 1 or content.count(end) != 1 or content.index(begin) > content.index(end):
            raise ValueError("Incomplete managed Kimi hook block; original config preserved")
        content = content[:content.index(begin)] + block + content[content.index(end) + len(end):]
    else:
        for hook in tomllib.loads(content).get("hooks", []):
            if "kimihooks" in str(hook.get("command", "")):
                raise ValueError("Existing unmanaged kimihooks entry: remove that entry before installing")
        content = content.rstrip() + "\n" + block + "\n"
    tomllib.loads(content)
    return content
