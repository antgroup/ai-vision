"""Install the Windows release hook and capture a real Codex turn on loopback."""

import argparse
import base64
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import platform
from queue import Empty, Queue
import re
from runpy import run_path
from secrets import token_urlsafe
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from threading import Thread
import time
import tomllib
import urllib.request
from uuid import uuid4
from zipfile import ZipFile

from windows_release_cli import ASSET, sha256


REPO = Path(__file__).resolve().parents[2]
PLUGINS = REPO / "ai-vision/agent-plugins"
MODEL = "ci-synthetic-model"
HOOK_EVENTS = {"userPromptSubmit", "preToolUse", "postToolUse", "stop", "sessionEnd"}
MODEL_KEY = "AIV_CODEX_PROBE_MODEL_KEY"
MODEL_TOKEN = "local-probe-fixture"
CODEX_VERSION = "0.174.0"
CODEX_ARCHIVE = f"https://registry.npmjs.org/@openai/codex/-/codex-{CODEX_VERSION}-win32-x64.tgz"
CODEX_ARCHIVE_SHA512 = "mtEih+wFTZwiWqY+zpuf7PIknEDUUAob5s3Cr5uRu4YeNYUZr9kJrNEZGLmYLs23gUj4Xu4kja1MpKiEr7DlEQ=="
CODEX_MEMBER = "package/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
REGISTRATION_EVENTS = ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SessionEnd")
WINDOWS_ADMINISTRATORS = "S-1-5-32-544"
WINDOWS_BUILTIN_USERS = "S-1-5-32-545"
WINDOWS_CODEX_WRITE_ACCESS = "Windows Codex requires write access to the selected Codex home"
FILE_ADD_FILE = 0x00000002
FILE_ADD_SUBDIRECTORY = 0x00000004
FILE_DELETE_CHILD = 0x00000040
DELETE = 0x00010000


def require(condition, stage, reason):
    if not condition:
        raise RuntimeError(f"{stage}: {reason}")


def official_codex(destination):
    archive = destination.with_suffix(".tgz")
    digest = hashlib.sha512()
    size = 0
    with urllib.request.urlopen(CODEX_ARCHIVE, timeout=60) as response, archive.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            require(size <= 256 * 1024 * 1024, "Codex download", "archive exceeds test download limit")
            digest.update(chunk)
            output.write(chunk)
    require(base64.b64encode(digest.digest()).decode("ascii") == CODEX_ARCHIVE_SHA512,
            "Codex download", "npm platform archive failed SHA-512 verification")
    with tarfile.open(archive, mode="r:gz") as package:
        member = package.getmember(CODEX_MEMBER)
        require(member.isfile() and 0 < member.size <= 512 * 1024 * 1024,
                "Codex download", "expected the official Windows Codex executable")
        with package.extractfile(member) as binary, destination.open("wb") as output:
            shutil.copyfileobj(binary, output)
    archive.unlink()
    return destination


def isolated_env(root, home, native, cli_dir):
    excluded = ("AIVISION_", "CDXHOOKS_", "CODEX_", "LANGFUSE_", "OPENAI_", "OTEL_")
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(excluded)
        and key.upper() not in {"TRACEPARENT", "TRACESTATE", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
    }
    # The desktop-only check must discover the registered App without taking a
    # standalone CLI or execution alias from PATH.
    path = []
    for directory in os.environ["PATH"].split(os.pathsep):
        clean = directory.strip('"')
        if clean and not any((Path(clean) / binary).exists() for binary in (
            "codex.exe", "codex.cmd", "codex.bat", "codex.com", "codex",
        )):
            path.append(clean)
    if cli_dir is not None:
        path.insert(0, str(cli_dir))
    env.update(AIVISION_CONFIG_DIR=str(root / "CLI profile"), NO_PROXY="127.0.0.1,localhost",
               PATH=os.pathsep.join(path), PYTHONUTF8="1", HOME=str(home), USERPROFILE=str(home),
               CODEX_HOME=str(native))
    for key in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        directory = home / key
        directory.mkdir()
        env[key] = str(directory)
    env[MODEL_KEY] = MODEL_TOKEN
    require(bool(shutil.which("codex", path=env["PATH"])) == (cli_dir is not None),
            "Codex discovery", "runtime on PATH does not match the test surface")
    return env


def execute(stage, command, env, cwd, *, expected_failure=None):
    result = subprocess.run(command, env=env, cwd=cwd, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=60)
    expected_status = result.returncode == 0 if expected_failure is None else (
        result.returncode != 0 and expected_failure in result.stderr
    )
    if not expected_status:
        # Report only fixed categories and numeric Windows error codes from child output.
        outcomes = [f"process exited {result.returncode}"]
        categories = (
            ("requires a private NTFS directory for credentials", "private NTFS credential directory required"),
            ("Windows Codex requires private saved credential files", "private Windows Codex saved credentials required"),
            ("Windows Codex requires private hook directories", "private Windows Codex hook directories required"),
            ("Windows Codex requires regular writable configuration files", "writable Windows Codex configuration required"),
            (WINDOWS_CODEX_WRITE_ACCESS, "Windows Codex filesystem write access required"),
            ("Windows Codex requires valid hooks.json", "valid Windows Codex hooks.json required"),
            ("Windows Codex requires valid config.toml", "valid Windows Codex config.toml required"),
            ("Windows Codex requires a config.toml that can enable native hooks", "editable Windows Codex hook features required"),
            ("This Codex version does not expose native hooks", "Windows Codex host does not expose native hooks"),
            ("Artifact checksum mismatch", "artifact checksum mismatch"),
        )
        outcomes.extend(label for phrase, label in categories if phrase in result.stderr)
        windows_error = re.search(r"\[WinError ([0-9]{1,5})\]", result.stderr)
        if windows_error:
            outcomes.append(f"WinError {windows_error[1]}")
        if expected_failure is not None:
            outcomes.append("expected the specific fixture rejection")
        raise RuntimeError(f"{stage}: {', '.join(outcomes)}")
    return result.stdout


def windows_acls(paths, cwd):
    powershell = shutil.which("pwsh.exe")
    require(powershell, "inspect Windows ACL", "PowerShell 7 is required")
    script = """
$ErrorActionPreference = 'Stop'
try {
    $sid = [System.Security.Principal.SecurityIdentifier]
    $entries = @(foreach ($path in (ConvertFrom-Json -InputObject $env:AIV_CODEX_ACL_PATHS)) {
        $acl = Get-Acl -LiteralPath $path
        $rules = @($acl.GetAccessRules($true, $true, $sid) | ForEach-Object {
            @{sid=$_.IdentityReference.Value; inherited=$_.IsInherited;
              access=$_.AccessControlType.ToString(); rights=$_.FileSystemRights.ToString();
              read=[bool]($_.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::ReadData);
              write=[bool]($_.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::WriteData)}
        })
        @{owner=$acl.GetOwner($sid).Value; group=$acl.GetGroup($sid).Value; protected=$acl.AreAccessRulesProtected;
          sddl=$acl.Sddl; rules=$rules}
    })
    @{caller=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value; entries=$entries} |
        ConvertTo-Json -Compress -Depth 6
} catch {
    Write-Output $_.FullyQualifiedErrorId
    exit 1
}
"""
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            env={**os.environ, "AIV_CODEX_ACL_PATHS": json.dumps([str(path) for path in paths])},
                            cwd=cwd, capture_output=True, encoding="utf-8", errors="replace", timeout=15)
    if result.returncode:
        diagnostic = result.stdout.strip()
        if not re.fullmatch(r"[\w.,:+-]{1,160}", diagnostic, flags=re.ASCII):
            error_id = re.search(r"FullyQualifiedErrorId\s*:\s*([\w.,:+-]{1,160})", result.stderr, flags=re.ASCII)
            diagnostic = error_id[1] if error_id else "PowerShell ACL query failed"
        raise RuntimeError(f"inspect Windows ACL: {diagnostic}")
    return json.loads(result.stdout)


def assert_private_windows_acls(paths, cwd):
    acl = windows_acls(paths, cwd)
    require(len(acl["entries"]) == len(paths), "Windows credential ACL", "unexpected number of inspected paths")
    owner_rule = {"sid": acl["caller"], "access": "Allow", "rights": "FullControl",
                  "inherited": False, "read": True, "write": True}
    for path, entry in zip(paths, acl["entries"], strict=True):
        require(entry["protected"] and entry["owner"] == acl["caller"] and entry["rules"] == [owner_rule],
                "Windows credential ACL", f"{path.name} is not restricted to the caller")


def seed_inherited_windows_acls(native, managed, env, cwd):
    icacls = Path(env["SYSTEMROOT"]) / "System32/icacls.exe"
    execute("grant inherited read on synthetic profile", [str(icacls), str(native), "/grant:r",
            f"*{WINDOWS_BUILTIN_USERS}:(OI)(CI)RX"], env, cwd)
    managed.mkdir(parents=True)
    # Demonstrate inherited read access on a non-credential file.
    seed = managed / "inherited-acl-fixture.txt"
    seed.write_text("Harmless shared-read fixture\n", encoding="utf-8")
    profile, directory, legacy = windows_acls((native, managed, seed), cwd)["entries"]
    for entry in (directory, legacy):
        require(any(rule["sid"] == WINDOWS_BUILTIN_USERS and rule["inherited"] and rule["access"] == "Allow"
                    and rule["read"] for rule in entry["rules"]),
                "Windows ACL fixture", "the synthetic files did not inherit the group read ACE")
    return profile["sddl"]


def seed_fixture_group_access(paths, env, cwd, *, writable=True):
    icacls = Path(env["SYSTEMROOT"]) / "System32/icacls.exe"
    grant = "F" if writable else "R"
    for path in paths:
        execute("grant group access on the synthetic ACL fixture", [str(icacls), str(path), "/grant:r",
                f"*{WINDOWS_BUILTIN_USERS}:{grant}"], env, cwd)
    entries = windows_acls(paths, cwd)["entries"]
    require(len(entries) == len(paths), "Windows ACL fixture", "unexpected number of inspected paths")
    for entry in entries:
        require(any(rule["sid"] == WINDOWS_BUILTIN_USERS and not rule["inherited"] and rule["access"] == "Allow"
                    and rule["read"] and rule["write"] == writable and (not writable or rule["rights"] == "FullControl")
                    for rule in entry["rules"]),
                "Windows ACL fixture", "the synthetic file lacks the expected explicit group access rule")


def reject_shared_saved_credentials(profile, collector, connect, env, cwd, *, writable):
    profile.mkdir()
    managed = profile / "aivision/codex"
    store = run_path(str(PLUGINS / "scripts/native_config.py"))["WindowsCredentialStore"](managed)
    store.protect(managed.parent, directory=True)
    store.protect(managed, directory=True)
    saved = managed / "ingest.json"
    saved.write_text(json.dumps({
        "installation_token_hash": hashlib.sha256(collector.installation_token.encode("utf-8")).hexdigest(),
        "base_url": collector.endpoint, "space_id": collector.space_id, "agent_uuid": collector.agent_uuid,
        "agent_credential": collector.agent_credential,
    }), encoding="utf-8")
    assert_private_windows_acls((managed,), cwd)
    seed_fixture_group_access((saved,), env, cwd, writable=writable)
    posts = collector.post_requests
    execute("reject the synthetic shared saved authorization", connect, {**env, "CODEX_HOME": str(profile)}, cwd,
            expected_failure="Windows Codex requires private saved credential files")
    require(collector.post_requests == posts and not (managed / "pending-installation.json").exists(),
            "Windows credential ACL fixture", "rejecting the saved authorization changed server or pending state")


def assert_same_host_acls(paths, original, cwd):
    current = windows_acls(paths, cwd)["entries"]
    require(len(original) == len(current) == len(paths), "Windows host config ACL", "unexpected number of inspected files")
    changes = sorted({field for before, after in zip(original, current, strict=True)
                      for field in ("owner", "group", "protected", "rules") if before[field] != after[field]})
    require(not changes, "Windows host config ACL", f"onboarding changed ACL fields {', '.join(changes)}")


def direct_source_connect(fixture):
    return [sys.executable, str(PLUGINS / "scripts/connect"), "--agent", "codex", "--base-url", fixture.endpoint,
            "--space-id", fixture.space_id, "--agent-uuid", fixture.agent_uuid,
            "--installation-token", fixture.installation_token]


def windows_api(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


def assert_windows_handle_access(path, access, *, directory=False, denied=False):
    # Opening an existing handle tests access under the same Windows token as
    # the installer. It does not create or replace anything in the profile.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = windows_api(kernel, "CreateFileW", wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    close = windows_api(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    flags = 0x02000000 if directory else 0  # FILE_FLAG_BACKUP_SEMANTICS opens a directory.
    handle = open_file(str(path), access, 7, None, 3, flags, None)  # OPEN_EXISTING
    error = 0
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
    else:
        close(handle)
    expected = 5 if denied else 0  # ERROR_ACCESS_DENIED
    require(error == expected, "effective Windows ACL fixture",
            f"access mask {access:#x} returned WinError {error}; expected {expected}")


def fixture_powershell(stage, script, data, cwd, *, timeout=30):
    # Send the temporary account password over stdin, outside process arguments and logs.
    script = """
$ErrorActionPreference = 'Stop'
try {
    $fixture = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
""" + script + """
} catch {
    Write-Output ('{0} hr=0x{1:x8}' -f $_.FullyQualifiedErrorId, $_.Exception.HResult)
    exit 1
}
"""
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    powershell = shutil.which("pwsh.exe")
    require(powershell, stage, "PowerShell 7 is required")
    proc = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                          input=json.dumps(data), cwd=cwd, capture_output=True, encoding="utf-8", timeout=timeout)
    if proc.returncode:
        detail = re.fullmatch(r"[\w.,:+-]{1,160} hr=0x[0-9a-f]{8}", proc.stdout.strip(), flags=re.ASCII)
        raise RuntimeError(f"{stage}: {detail[0] if detail else 'PowerShell fixture setup failed'}")
    return proc.stdout.strip()


@contextmanager
def temporary_windows_fixture_user(cwd):
    account = {"name": "aivprobe-" + uuid4().hex[:10], "password": token_urlsafe(32) + "aA1!"}
    try:
        sid = fixture_powershell("create standard Windows fixture account", """
    $password = ConvertTo-SecureString -String $fixture.password -AsPlainText -Force
    $user = New-LocalUser -Name $fixture.name -Password $password
    $group = Get-LocalGroup -SID 'S-1-5-32-545'
    if (-not (Get-LocalGroupMember -Group $group | Where-Object { $_.SID -eq $user.SID })) {
        Add-LocalGroupMember -Group $group -Member $user
    }
    $user.SID.Value
""", account, cwd)
        require(re.fullmatch(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", sid),
                "create standard Windows fixture account", "expected a local account SID")
        yield account, sid
    finally:
        fixture_powershell("remove standard Windows fixture account", """
    $user = Get-LocalUser -Name $fixture.name -ErrorAction SilentlyContinue
    if ($user) { Remove-LocalUser -InputObject $user }
""", {"name": account["name"]}, cwd)


@contextmanager
def record_restricted_result(receipt):
    try:
        yield
    except RuntimeError as error:
        Path(receipt).write_text(str(error), encoding="utf-8")
        raise SystemExit(1) from None
    Path(receipt).write_text("success", encoding="utf-8")


def restricted_fixture_worker(receipt, writable_profile, read_only_profile, *account_command):
    with record_restricted_result(receipt):
        cwd = Path.cwd()
        writable = {**os.environ, "CODEX_HOME": writable_profile}
        read_only = {**os.environ, "CODEX_HOME": read_only_profile}
        assert_windows_handle_access(Path(writable_profile), FILE_ADD_SUBDIRECTORY, directory=True)
        assert_windows_handle_access(Path(read_only_profile), FILE_ADD_SUBDIRECTORY, directory=True, denied=True)
        dry_run = execute("writable profile under the non-admin token", [*account_command, "--dry-run"], writable, cwd)
        require("Preflight checks passed" in dry_run, "non-admin Windows fixture", "writable profile did not pass")
        execute("read-only profile under the non-admin token", account_command, read_only, cwd,
                expected_failure=WINDOWS_CODEX_WRITE_ACCESS)


def restricted_install_worker(receipt, profile, *direct_command):
    with record_restricted_result(receipt):
        cwd = Path.cwd()
        execute("install to a writable profile as the standard Windows user", direct_command,
                {**os.environ, "CODEX_HOME": profile}, cwd)
        managed = Path(profile) / "aivision/codex"
        assert_private_windows_acls((managed, managed / "ingest.json", managed / "ingest-token.json"), cwd)
        # Only the test user can read these directories after the installer has protected them.
        shutil.rmtree(managed.parent)


@contextmanager
def standard_fixture_desktop(parent_sid, child_sid, require_win32):
    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("descriptor", wintypes.LPVOID), ("inherit", wintypes.BOOL)]

    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    handle = wintypes.HANDLE
    get_station = windows_api(user, "GetProcessWindowStation", handle)
    set_station = windows_api(user, "SetProcessWindowStation", wintypes.BOOL, handle)
    create_station = windows_api(user, "CreateWindowStationW", handle, wintypes.LPCWSTR, wintypes.DWORD,
                                 wintypes.DWORD, ctypes.POINTER(SecurityAttributes))
    close_station = windows_api(user, "CloseWindowStation", wintypes.BOOL, handle)
    thread_id = windows_api(kernel, "GetCurrentThreadId", wintypes.DWORD)
    get_desktop = windows_api(user, "GetThreadDesktop", handle, wintypes.DWORD)
    set_desktop = windows_api(user, "SetThreadDesktop", wintypes.BOOL, handle)
    create_desktop = windows_api(user, "CreateDesktopW", handle, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                  wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(SecurityAttributes))
    close_desktop = windows_api(user, "CloseDesktop", wintypes.BOOL, handle)
    free = windows_api(kernel, "LocalFree", handle, handle)
    parse_descriptor = windows_api(security, "ConvertStringSecurityDescriptorToSecurityDescriptorW",
                                   wintypes.BOOL, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.POINTER(wintypes.LPVOID), wintypes.LPDWORD)

    current_station = get_station()
    require_win32(current_station, "GetProcessWindowStation")
    current_desktop = get_desktop(thread_id())
    require_win32(current_desktop, "GetThreadDesktop")
    descriptor = wintypes.LPVOID()
    require_win32(parse_descriptor(f"D:P(A;;GA;;;{parent_sid})(A;;GA;;;{child_sid})", 1, ctypes.byref(descriptor), None),
                  "create private fixture desktop ACL")
    station_name = f"AIVisionCodexTest-{uuid4().hex}"
    desktop_name = "Default"
    station = desktop = None
    try:
        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        # CWF_CREATE_ONLY, GENERIC_ALL. The host and fixture user can open these objects.
        station = create_station(station_name, 1, 0x10000000, ctypes.byref(attrs))
        require_win32(station, "CreateWindowStationW")
        try:
            require_win32(set_station(station), "select private fixture window station")
            # CreateDesktopW requires DESKTOP_CREATEWINDOW.
            desktop = create_desktop(desktop_name, None, None, 0, 0x10000002, ctypes.byref(attrs))
            require_win32(desktop, "CreateDesktopW")
        finally:
            require_win32(set_station(current_station), "restore runner window station")
            if desktop:
                require_win32(set_desktop(current_desktop), "restore runner thread desktop")
        yield f"{station_name}\\{desktop_name}"
    finally:
        if desktop:
            close_desktop(desktop)
        if station:
            close_station(station)
        free(descriptor)


def launch_standard_fixture(command, cwd, account, parent_sid, child_sid):
    class StartupInfo(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR),
            ("title", wintypes.LPWSTR), ("x", wintypes.DWORD), ("y", wintypes.DWORD),
            ("width", wintypes.DWORD), ("height", wintypes.DWORD), ("columns", wintypes.DWORD),
            ("rows", wintypes.DWORD), ("fill", wintypes.DWORD), ("flags", wintypes.DWORD),
            ("show", wintypes.WORD), ("reserved_size", wintypes.WORD), ("reserved_data", wintypes.LPVOID),
            ("stdin", wintypes.HANDLE), ("stdout", wintypes.HANDLE), ("stderr", wintypes.HANDLE),
        ]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE),
                    ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    handle = wintypes.HANDLE
    close = windows_api(kernel, "CloseHandle", wintypes.BOOL, handle)
    wait = windows_api(kernel, "WaitForSingleObject", wintypes.DWORD, handle, wintypes.DWORD)
    exit_code = windows_api(kernel, "GetExitCodeProcess", wintypes.BOOL, handle, wintypes.LPDWORD)
    terminate = windows_api(kernel, "TerminateProcess", wintypes.BOOL, handle, wintypes.UINT)
    start = windows_api(security, "CreateProcessWithLogonW", wintypes.BOOL, wintypes.LPCWSTR, wintypes.LPCWSTR,
                        wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                        wintypes.LPVOID, wintypes.LPCWSTR, ctypes.POINTER(StartupInfo),
                        ctypes.POINTER(ProcessInformation))

    def require_win32(result, operation):
        require(result, "standard Windows fixture", f"{operation} failed with WinError {ctypes.get_last_error()}")

    process = ProcessInformation()
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
    with standard_fixture_desktop(parent_sid, child_sid, require_win32) as desktop:
        startup = StartupInfo(size=ctypes.sizeof(StartupInfo), desktop=desktop)
        try:
            # Load the temporary user's profile and use its own environment.
            require_win32(start(account["name"], ".", account["password"], 1, command[0], line, 0, None,
                                str(cwd), ctypes.byref(startup), ctypes.byref(process)), "CreateProcessWithLogonW")
            result = wait(process.process, 180_000)
            if result == 258:  # WAIT_TIMEOUT
                require_win32(terminate(process.process, 1), "terminate timed-out standard worker")
                wait(process.process, 5_000)
            require(result == 0, "standard Windows fixture", f"wait failed with status {result}")
            status = wintypes.DWORD()
            require_win32(exit_code(process.process, ctypes.byref(status)), "GetExitCodeProcess")
            return status.value
        finally:
            for resource in (process.thread, process.process):
                if resource:
                    close(resource)


def run_restricted_fixture(function, receipt, arguments, env, cwd, account, parent_sid, sid):
    bootstrap = receipt.with_suffix(".py")
    bootstrap.write_text("""
import ctypes
import json
import os
from pathlib import Path
import runpy
import sys

receipt = Path(sys.argv[1])
progress = receipt.with_suffix(".phase")
phase = "startup"
try:
    progress.write_text(phase, encoding="ascii")
    payload = json.loads(receipt.with_suffix(".json").read_text(encoding="utf-8"))
    os.environ.update(payload["environment"])
    probe_path = receipt.parent / "scripts/ci/codex_windows_app_server_probe.py"
    sys.path.insert(0, str(probe_path.parent))
    phase = "import"
    progress.write_text(phase, encoding="ascii")
    probe = runpy.run_path(str(probe_path))
    phase = "verify_identity"
    progress.write_text(phase, encoding="ascii")
    caller = probe["windows_acls"]((receipt.parent,), receipt.parent)["caller"]
    probe["require"](caller == payload["sid"] and not ctypes.windll.shell32.IsUserAnAdmin(),
                     "standard Windows fixture", "worker did not use the expected non-admin identity")
    phase = "run"
    progress.write_text(phase, encoding="ascii")
    probe[payload["function"]](str(receipt), *payload["arguments"])
except Exception as error:
    receipt.write_text(
        f"standard worker {phase}: {type(error).__name__}, "
        f"errno={getattr(error, 'errno', None)}, winerror={getattr(error, 'winerror', None)}",
        encoding="utf-8",
    )
    raise SystemExit(1) from None
""", encoding="utf-8")
    receipt.with_suffix(".json").write_text(json.dumps({
        "environment": env, "sid": sid, "function": function, "arguments": arguments,
    }), encoding="utf-8")
    code = launch_standard_fixture([sys.executable, "-B", str(bootstrap), str(receipt)],
                                   cwd, account, parent_sid, sid)
    result = receipt.read_text(encoding="utf-8") if receipt.is_file() else "child produced no result"
    progress = receipt.with_suffix(".phase")
    phase = progress.read_text(encoding="ascii") if progress.is_file() else "before bootstrap"
    require(code == 0 and result == "success",
            "non-admin Windows fixture", f"{result}; {phase}; child exit {code:#010x}")


def check_non_admin_storage_preflight(account_command, env, cwd, fixture, host):
    # The production storage check also validates ancestor owners. A separate
    # Windows account cannot use a Codex profile below the runner's user folder.
    drive = Path(env["SYSTEMDRIVE"] + "\\")
    with temporary_windows_fixture_user(cwd) as (account, sid), \
            tempfile.TemporaryDirectory(prefix="AIVision-Codex-", dir=drive, ignore_cleanup_errors=True) as temp:
        root = Path(temp)
        icacls = Path(env["SYSTEMROOT"]) / "System32/icacls.exe"
        admin = "*" + WINDOWS_ADMINISTRATORS
        execute("grant access to the isolated standard-user fixture",
                [str(icacls), str(root), "/grant:r", f"{admin}:(OI)(CI)F", f"*{sid}:(OI)(CI)M"], env, cwd)
        execute("remove inherited access from the test root",
                [str(icacls), str(root), "/inheritancelevel:r"], env, cwd)
        execute("set the isolated test root's trusted owner",
                [str(icacls), str(root), "/setowner", admin], env, cwd)
        writable = root / "Writable Codex home"
        read_only = root / "Administrators-owned Codex home"
        writable.mkdir()
        read_only.mkdir()
        execute("set the writable fixture's trusted owner",
                [str(icacls), str(writable), "/setowner", admin], env, cwd)
        execute("set the read-only fixture's explicit ACL",
                [str(icacls), str(read_only), "/grant:r", f"{admin}:F", f"*{sid}:RX"], env, cwd)
        execute("remove inherited ACL rules from the read-only fixture",
                [str(icacls), str(read_only), "/inheritancelevel:r"], env, cwd)
        execute("set the read-only fixture's trusted owner",
                [str(icacls), str(read_only), "/setowner", admin], env, cwd)
        fixture_acl = windows_acls((read_only,), cwd)
        parent_sid = fixture_acl["caller"]
        before_acl = fixture_acl["entries"][0]
        before_stat = read_only.stat()
        require(before_acl["owner"] == WINDOWS_ADMINISTRATORS and before_acl["protected"]
                and not before_stat.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
                and all(rule["access"] == "Allow" for rule in before_acl["rules"])
                and any(rule["sid"] == sid and rule["read"] and not rule["write"] for rule in before_acl["rules"]),
                "non-admin Windows fixture", "expected Administrators ownership with NTFS-only read access")
        assert_windows_handle_access(read_only, FILE_ADD_SUBDIRECTORY, directory=True)

        # Stage only test code, verified release binaries and synthetic session data.
        probe_dir = root / "scripts/ci"
        probe_dir.mkdir(parents=True)
        shutil.copyfile(__file__, probe_dir / Path(__file__).name)
        shutil.copyfile(Path(__file__).with_name("windows_release_cli.py"), probe_dir / "windows_release_cli.py")
        shutil.copyfile(account_command[0], root / "aiv.exe")
        shutil.copyfile(host, root / "codex.exe")
        installer = root / "ai-vision/agent-plugins/scripts"
        installer.mkdir(parents=True)
        for script in (PLUGINS / "scripts").iterdir():
            if script.is_file():
                shutil.copyfile(script, installer / script.name)
        config = root / "Fixture account session"
        config.mkdir()
        shutil.copyfile(Path(env["AIVISION_CONFIG_DIR"]) / "config.json", config / "config.json")
        scratch = root / "Temp"
        scratch.mkdir()
        worker_env = {
            "AIVISION_CONFIG_DIR": str(config),
            "PATH": str(root) + os.pathsep + env["PATH"],
            "TEMP": str(scratch),
            "TMP": str(scratch),
            "NO_PROXY": "127.0.0.1,localhost",
            "PYTHONUTF8": "1",
        }
        staged_command = [str(root / "aiv.exe"), *account_command[1:]]
        run_restricted_fixture("restricted_fixture_worker", root / "Preflight result.txt",
                               [str(writable), str(read_only), *staged_command], worker_env, root, account, parent_sid, sid)
        require(fixture.post_requests == 0 and not any(writable.iterdir()) and not any(read_only.iterdir())
                and read_only.stat().st_mtime_ns == before_stat.st_mtime_ns
                and windows_acls((read_only,), cwd)["entries"][0] == before_acl,
                "non-admin Windows fixture", "preflight changed the fixture profile or sent a POST")
        with type(fixture)() as install_fixture:
            install = direct_source_connect(install_fixture)
            install[1] = str(installer / "connect")
            run_restricted_fixture("restricted_install_worker", root / "Installation result.txt",
                                   [str(writable), *install], worker_env, root, account, parent_sid, sid)
            require(install_fixture.counts["exchanges"] == 1 and install_fixture.counts["confirmations"] == 1,
                    "non-admin Windows fixture", "writable profile did not finish installation")


@contextmanager
def deny_fixture_access(rules, env, cwd):
    icacls = Path(env["SYSTEMROOT"]) / "System32/icacls.exe"
    sid = "*" + windows_acls((cwd,), cwd)["caller"]
    applied = []
    try:
        for path, rights in rules:
            execute("deny specific effective access on synthetic profile",
                    [str(icacls), str(path), "/deny", f"{sid}:({rights})"], env, cwd)
            applied.append(path)
        yield
    finally:
        for path in reversed(applied):
            execute("remove fixture-only access denial", [str(icacls), str(path), "/remove:d", sid], env, cwd)


def reject_effective_access(account_command, profile, directory, contents, env, cwd, fixture, *, replace=False):
    directory.mkdir()
    paths = (directory,)
    if replace:
        host_config = directory / "config.toml"
        host_config.write_bytes(contents)
        paths += (host_config,)
        rules = ((directory, "DC"), (host_config, "DE"))
        assert_windows_handle_access(host_config, DELETE)
    else:
        rules = ((directory, "AD"),)
        assert_windows_handle_access(directory, FILE_ADD_SUBDIRECTORY, directory=True)

    profile_env = {**env, "CODEX_HOME": str(profile)}
    stage = "config replacement" if replace else "nearest parent directory creation"
    dry_run = execute(f"allow {stage} before the ACL denial", [*account_command, "--dry-run"], profile_env, cwd)
    require("Preflight checks passed" in dry_run, "effective Windows ACL fixture",
            f"the writable {stage} control did not pass preflight")

    with deny_fixture_access(rules, env, cwd):
        if replace:
            assert_windows_handle_access(directory, FILE_ADD_FILE, directory=True)
            assert_windows_handle_access(directory, FILE_DELETE_CHILD, directory=True, denied=True)
            assert_windows_handle_access(host_config, DELETE, denied=True)
        else:
            assert_windows_handle_access(directory, FILE_ADD_SUBDIRECTORY, directory=True, denied=True)

        def snapshot():
            acl = windows_acls(paths, cwd)["entries"]
            attributes = [(item.st_mtime_ns, item.st_file_attributes) for item in (path.stat() for path in paths)]
            entries = sorted(path.name for path in directory.iterdir())
            return attributes, entries, [entry["sddl"] for entry in acl]

        before = snapshot()
        expected_entries = [host_config.name] if replace else []
        require(before[1] == expected_entries and
                all(not attributes & stat.FILE_ATTRIBUTE_READONLY for _, attributes in before[0]),
                "effective Windows ACL fixture", f"{stage} did not have the intended entries and attributes")
        for entry, command in (("account provisioning", account_command),
                               ("direct grant redemption", direct_source_connect(fixture))):
            posts = fixture.post_requests
            execute(f"reject {entry} when NTFS denies {stage}", command, profile_env, cwd,
                    expected_failure=WINDOWS_CODEX_WRITE_ACCESS)
            require(fixture.post_requests == posts, "effective Windows ACL fixture", f"{entry} sent a POST")
            require(snapshot() == before and (not replace or host_config.read_bytes() == contents),
                    "effective Windows ACL fixture", f"{entry} changed the {stage} fixture")


def reject_host_without_hooks(command, home, env, cwd, fixture):
    bin_dir = cwd / "Codex without hooks fixture"
    bin_dir.mkdir()
    launcher = bin_dir / "codex.cmd"
    launcher.write_text(
        '@echo off\n'
        'if "%~1"=="--version" (\n'
        f'  echo codex-cli {CODEX_VERSION}\n'
        '  exit /b 0\n'
        ')\n'
        'if "%~1 %~2"=="features list" (\n'
        '  echo shell_tool stable false\n'
        '  exit /b 0\n'
        ')\n'
        'exit /b 2\n',
        encoding="ascii",
    )
    profile = home / "Account profile for Codex without hooks"
    path = os.pathsep.join((str(bin_dir), str(Path(env["SYSTEMROOT"]) / "System32")))
    host_env = {**env, "PATH": path, "CODEX_HOME": str(profile)}
    require(not shutil.which("codex.exe", path=path), "account preflight fixture",
            "a standalone Codex executable would shadow the fixture")
    version = execute("fixture Codex version", [str(launcher), "--version"], host_env, cwd).strip()
    capabilities = execute("fixture Codex features", [str(launcher), "features", "list"], host_env, cwd).strip()
    require(version == f"codex-cli {CODEX_VERSION}" and capabilities == "shell_tool stable false",
            "account preflight fixture", "the synthetic host did not report the expected version and features")
    execute("reject account provisioning for a host without hooks", command, host_env, cwd,
            expected_failure="This Codex version does not expose native hooks")
    require(not profile.exists(), "account preflight", "checking the unsupported host created its Codex home")
    execute("reject a direct installer grant for a host without hooks", direct_source_connect(fixture), host_env, cwd,
            expected_failure="This Codex version does not expose native hooks")
    require(not profile.exists(), "direct installer", "checking the unsupported host created its Codex home")


def check_account_storage_preflight(cli, home, env, cwd, fixture, host):
    trusted = home / "Fresh account profile"
    unsafe = home / "Empty shared account profile"
    unsafe.mkdir()
    seed_fixture_group_access((unsafe,), env, cwd)
    acl_snapshot = windows_acls((unsafe,), cwd)["entries"][0]["sddl"]
    unsafe_mtime = unsafe.stat().st_mtime_ns
    config_dir = cwd / "Fixture account session"
    config_dir.mkdir()
    config = config_dir / "config.json"
    command = [str(cli), "connect", "codex", "--python", sys.executable]

    with fixture:
        # The selected account can reach the real provisioning branch if preflight accepts it.
        profile = {"endpoint": fixture.endpoint, "spaceId": fixture.space_id, "account": {"user_uuid": uuid4().hex},
                   "cookies": [{"url": fixture.endpoint,
                                "value": {"Name": "csrftoken", "Value": "fixture-csrf", "Path": "/"}}]}
        initial_config = json.dumps({"activeProfile": "default", "profiles": {"default": profile}}).encode("utf-8")
        config.write_bytes(initial_config)
        config_mtime = config.stat().st_mtime_ns
        account_env = {**env, "AIVISION_CONFIG_DIR": str(config_dir)}
        dry_run = execute("fresh trusted account preflight", [*command, "--dry-run"],
                          {**account_env, "CODEX_HOME": str(trusted)}, cwd)
        require("Preflight checks passed" in dry_run and not trusted.exists(), "account preflight",
                "the fresh trusted profile did not pass read-only preflight")
        execute("reject the empty shared account profile", command, {**account_env, "CODEX_HOME": str(unsafe)}, cwd,
                expected_failure="Windows Codex requires a private NTFS directory for credentials")
        cases = (
            ("Read-only config", "config.toml", f'model = "{MODEL}"\n'.encode("utf-8"), True,
             "Windows Codex requires regular writable configuration files"),
            ("Malformed hooks", "hooks.json", b'{"hooks":', False, "Windows Codex requires valid hooks.json"),
            ("Invalid hook groups", "hooks.json", b'{"hooks":{"Stop":[false]}}', False,
             "Windows Codex requires valid hooks.json"),
            ("Malformed TOML", "config.toml", b'model = [', False, "Windows Codex requires valid config.toml"),
            ("Inline TOML features", "config.toml", b'features = {}\n', False,
             "Windows Codex requires a config.toml that can enable native hooks"),
        )
        for name, filename, contents, readonly, rejection in cases:
            fixture_home = home / name
            fixture_home.mkdir()
            host_config = fixture_home / filename
            host_config.write_bytes(contents)
            if readonly:
                host_config.chmod(stat.S_IREAD)
            try:
                host_snapshot = host_config.stat()
                host_acl = windows_acls((host_config,), cwd)["entries"][0]["sddl"]
                home_mtime = fixture_home.stat().st_mtime_ns
                require(bool(host_snapshot.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY) == readonly,
                        "account preflight fixture", "the Windows read-only attribute did not match the test case")
                execute(f"reject account provisioning with {name}", command,
                        {**account_env, "CODEX_HOME": str(fixture_home)}, cwd, expected_failure=rejection)
                host_current = host_config.stat()
                require(list(fixture_home.iterdir()) == [host_config] and host_config.read_bytes() == contents
                        and host_current.st_mtime_ns == host_snapshot.st_mtime_ns
                        and host_current.st_file_attributes == host_snapshot.st_file_attributes
                        and fixture_home.stat().st_mtime_ns == home_mtime
                        and windows_acls((host_config,), cwd)["entries"][0]["sddl"] == host_acl,
                        "account preflight", f"preflight modified the {name} fixture")
            finally:
                if readonly and host_config.is_file() and not host_config.is_symlink():
                    host_config.chmod(stat.S_IREAD | stat.S_IWRITE)
        reject_host_without_hooks(command, home, account_env, cwd, fixture)
        denied_parent = home / "Cannot create a Codex directory"
        reject_effective_access(command, denied_parent / "Missing Codex home", denied_parent, None,
                                account_env, cwd, fixture)
        denied_replacement = home / "Cannot replace a Codex config"
        reject_effective_access(command, denied_replacement, denied_replacement, f'model = "{MODEL}"\n'.encode("utf-8"),
                                account_env, cwd, fixture, replace=True)
        check_non_admin_storage_preflight(command, account_env, cwd, fixture, host)
        require(fixture.post_requests == 0, "account preflight", "preflight sent a server mutation request")

    require(not any(unsafe.iterdir()) and unsafe.stat().st_mtime_ns == unsafe_mtime
            and windows_acls((unsafe,), cwd)["entries"][0]["sddl"] == acl_snapshot,
            "account preflight", "preflight changed the shared Codex home")
    require(list(config_dir.iterdir()) == [config] and config.read_bytes() == initial_config
            and config.stat().st_mtime_ns == config_mtime,
            "account preflight", "preflight changed the saved account profile")


def check_unchanged_config_rollback(profile, env, cwd, fixture):
    profile.mkdir()
    host_config = profile / "config.toml"
    original = b"[features]\nhooks = true\n"
    host_config.write_bytes(original)
    managed = profile / "aivision/codex"
    ingest, token, pending = (managed / name for name in (
        "ingest.json", "ingest-token.json", "pending-installation.json",
    ))
    profile_env = {**env, "CODEX_HOME": str(profile)}
    with fixture:
        command = direct_source_connect(fixture)
        dry_run = execute("original configuration preflight", [*command, "--dry-run"], profile_env, cwd)
        require("Would install Codex" in dry_run and not fixture.post_requests,
                "Windows installation rollback", "the control profile did not pass read-only preflight")
        with deny_fixture_access(((profile, "DC"), (host_config, "DE")), env, cwd):
            assert_windows_handle_access(profile, FILE_ADD_FILE, directory=True)
            assert_windows_handle_access(profile, FILE_DELETE_CHILD, directory=True, denied=True)
            assert_windows_handle_access(host_config, DELETE, denied=True)
            acl = windows_acls((host_config,), cwd)["entries"][0]["sddl"]
            mtime = host_config.stat().st_mtime_ns
            dry_run = execute("unchanged protected configuration preflight", [*command, "--dry-run"], profile_env, cwd)
            require("Would install Codex" in dry_run and not fixture.post_requests and not managed.exists(),
                    "Windows installation rollback", "preflight tried to replace the unchanged configuration")

            fixture.reject_confirmation = True
            execute("reject installation confirmation", command, profile_env, cwd,
                    expected_failure="Server returned HTTP 409")
            require(fixture.counts["exchanges"] == 1 and fixture.counts["confirmations"] == 1,
                    "Windows installation rollback", "the installer did not send the authenticated confirmation")
            require(pending.is_file() and not any(path.exists() for path in (
                ingest, token, managed / "installation.json", profile / "hooks.json",
            )), "Windows installation rollback", "failed confirmation left finalized local installation files")
            assert_private_windows_acls((managed, pending), cwd)
            require(host_config.read_bytes() == original and host_config.stat().st_mtime_ns == mtime
                    and windows_acls((host_config,), cwd)["entries"][0]["sddl"] == acl,
                    "Windows installation rollback", "rollback changed the protected host configuration")

            fixture.reject_confirmation = False
            execute("retry the previously redeemed installation grant", command, profile_env, cwd)
            require(fixture.counts["exchanges"] == 1 and fixture.counts["refreshes"] == 1
                    and fixture.counts["confirmations"] == 2 and ingest.is_file() and token.is_file()
                    and not pending.exists(), "Windows installation rollback", "retry did not finalize the pending authorization")


def check_out_of_tree_status(command, managed, hook, env, cwd):
    receipt = managed / "installation.json"
    original = receipt.read_bytes()
    outside_hook = cwd / "Local hook outside the managed tree.exe"
    shutil.copyfile(hook, outside_hook)
    saved = json.loads(original)
    saved["installed_path"] = str(outside_hook)
    try:
        receipt.write_text(json.dumps(saved), encoding="utf-8")
        status = json.loads(execute("status for an out-of-tree receipt", command, env, cwd))
        require(status["installed"] is False and status["registration"] != "verified", "installer status",
                "status accepted a receipt pointing outside the managed hook tree")
    finally:
        receipt.write_bytes(original)


def seed_existing_registration(native):
    native.mkdir()
    previous = {"type": "command", "command": "cmd /d /c exit 0", "timeout": 5}
    (native / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [previous]}]}}), encoding="utf-8")
    (native / "config.toml").write_text(f'model = "{MODEL}"\n', encoding="utf-8")
    return previous


def installed_command(native, hook_digest, previous):
    managed = native / "aivision/codex"
    installation = json.loads((managed / "installation.json").read_text(encoding="utf-8"))
    binary = Path(installation["installed_path"]).resolve()
    require(binary.is_relative_to(managed.resolve()) and sha256(binary) == hook_digest,
            "registration", "installed hook path or checksum differs from the release artifact")
    command = subprocess.list2cmdline([
        sys.executable, str(managed / "hook_runtime.py"), "--config", str(managed / "ingest.json"), "--binary", str(binary),
    ])
    recorded = json.loads((native / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    for event in REGISTRATION_EVENTS:
        handlers = [handler for group in recorded[event] for handler in group["hooks"]]
        require(sum(handler.get("command") == command for handler in handlers) == 1,
                "registration", f"{event} needs one correctly quoted managed command")
        if event == "Stop":
            require(handlers.count(previous) == 1 and len(handlers) == 2, "registration", "unmanaged Stop hook changed")
        else:
            require(len(handlers) == 1, "registration", f"unexpected {event} hook registration")
    configuration = tomllib.loads((native / "config.toml").read_text(encoding="utf-8"))
    features = configuration.get("features", {})
    require(configuration.get("model") == MODEL and (features.get("hooks") is True or features.get("codex_hooks") is True),
            "registration", "installer lost the existing configuration or failed to enable hooks")
    return command


@contextmanager
def responses_fixture(server_class, prompt, reply):
    observations = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            if self.path != "/v1/responses" or self.headers.get("Authorization") != f"Bearer {MODEL_TOKEN}":
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size < 2**20:
                self.send_error(400)
                return
            body = json.loads(self.rfile.read(size))
            observations.append(body.get("model") == MODEL and prompt in json.dumps(body.get("input")))
            message = {
                "id": "msg_windows_probe", "type": "message", "role": "assistant",
                "status": "completed", "content": [{"type": "output_text", "text": reply, "annotations": []}],
            }
            response = {
                "id": "resp_windows_probe", "object": "response", "created_at": int(time.time()),
                "model": MODEL, "status": "completed", "output": [message],
                "usage": {"input_tokens": 30, "output_tokens": 9, "total_tokens": 39},
            }
            items = [
                ("response.created", {"response": {**response, "status": "in_progress", "output": []}}),
                ("response.output_item.added", {"output_index": 0, "item": {**message, "status": "in_progress", "content": []}}),
                ("response.output_item.done", {"output_index": 0, "item": message}),
                ("response.completed", {"response": response}),
            ]
            stream = "".join(
                f"event: {kind}\ndata: " + json.dumps({"type": kind, "sequence_number": n, **fields}) + "\n\n"
                for n, (kind, fields) in enumerate(items)
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(stream)))
            self.end_headers()
            self.wfile.write(stream)

    with server_class(Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", observations
        finally:
            server.shutdown()
            thread.join(timeout=5)


class AppServer:
    def __init__(self, proc):
        self.proc = proc
        self.messages = Queue()
        self.notifications = []
        self.next_id = 0
        Thread(target=self.read_stdout, daemon=True).start()

    def read_stdout(self):
        try:
            for line in self.proc.stdout:
                if line.strip():
                    self.messages.put(json.loads(line))
        finally:
            self.messages.put(None)

    def send(self, method, params, request_id=None):
        payload = {"method": method, "params": params}
        if request_id is not None:
            payload["id"] = request_id
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def until(self, stage, matches, timeout=35):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            require(remaining > 0, stage, "deadline exceeded")
            try:
                message = self.messages.get(timeout=remaining)
            except Empty:
                raise RuntimeError(f"{stage}: deadline exceeded") from None
            require(isinstance(message, dict), stage, "app-server closed its protocol stream")
            require(not ("method" in message and "id" in message), stage, "unexpected server request")
            if "method" in message:
                self.notifications.append(message)
            if matches(message):
                return message

    def request(self, method, params):
        self.next_id += 1
        request_id = self.next_id
        self.send(method, params, request_id)
        response = self.until(method, lambda message: message.get("id") == request_id)
        if "error" in response:
            raise RuntimeError(f"{method}: app-server RPC error {response['error'].get('code')}")
        return response["result"]


@contextmanager
def app_server(host, workspace, env):
    with subprocess.Popen([str(host), "app-server", "--listen", "stdio://"], cwd=workspace, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8") as proc:
        try:
            yield AppServer(proc)
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


def discover(app, workspace, native, command, trust_status):
    result = app.request("hooks/list", {"cwds": [str(workspace)]})["data"]
    require(len(result) == 1 and not result[0]["errors"], "hooks/list", "unexpected workspace or discovery errors")
    managed = {}
    unmanaged_stop = []
    for hook in result[0]["hooks"]:
        source = Path(hook["sourcePath"]).resolve()
        require(source == (native / "hooks.json").resolve() and hook["source"] == "user",
                "hooks/list", "hook source is outside the isolated installer configuration")
        if hook.get("command") == "cmd /d /c exit 0" and hook["eventName"] == "stop":
            unmanaged_stop.append(hook["trustStatus"])
            continue
        require(hook.get("handlerType") == "command" and hook.get("command") == command
                and hook["enabled"] and hook["trustStatus"] == trust_status and hook["currentHash"],
                "hooks/list", "unexpected installer command or trust state")
        event = hook["eventName"]
        require(event in HOOK_EVENTS and event not in managed, "hooks/list", "unexpected or duplicate hook")
        managed[event] = (hook["key"], hook["currentHash"])
    require(set(managed) == HOOK_EVENTS and unmanaged_stop == ["untrusted"], "hooks/list",
            "installer hooks are incomplete or the unrelated Stop hook is not isolated")
    require(len({key for key, _ in managed.values()}) == len(managed), "hooks/list", "duplicate trust key")
    return managed


def configure_trust(app, workspace, native, command):
    app.request("initialize", {"clientInfo": {"name": "aivision-windows-probe", "version": "1"}})
    app.send("initialized", {})
    before = discover(app, workspace, native, command, "untrusted")
    app.request("config/batchWrite", {
        "edits": [{"keyPath": "hooks.state", "mergeStrategy": "upsert",
                   "value": {key: {"trusted_hash": digest} for key, digest in before.values()}}],
        "reloadUserConfig": True,
    })
    require(discover(app, workspace, native, command, "trusted") == before,
            "config/batchWrite", "trust readback returned different hook identities")


def app_server_turn(host, workspace, native, env, command, prompt, reply):
    with app_server(host, workspace, env) as app:
        configure_trust(app, workspace, native, command)
        thread = app.request("thread/start", {
            "cwd": str(workspace), "model": MODEL, "modelProvider": "aiv-probe",
            "approvalPolicy": "never", "sandbox": "read-only", "ephemeral": False,
        })["thread"]["id"]
        turn = app.request("turn/start", {"threadId": thread, "input": [
            {"type": "text", "text": prompt, "text_elements": []}
        ]})["turn"]["id"]
        completed = app.until("turn/completed", lambda event: (
            event.get("method") == "turn/completed" and event["params"]["threadId"] == thread
            and event["params"]["turn"]["id"] == turn
        ))["params"]["turn"]
        require(completed["status"] == "completed", "turn/completed", "Codex did not complete the turn")
        require(any(event.get("method") == "item/completed" and event["params"]["threadId"] == thread
                    and event["params"]["turnId"] == turn and event["params"]["item"].get("type") == "agentMessage"
                    and event["params"]["item"].get("text") == reply for event in app.notifications),
                "turn/completed", "completed assistant reply did not match fixture")
        def matching_hook(event):
            return (event.get("method") == "hook/completed" and event["params"]["threadId"] == thread
                    and event["params"].get("turnId") == turn and event["params"]["run"]["eventName"] == "stop"
                    and event["params"]["run"]["status"] == "completed"
                    and Path(event["params"]["run"]["sourcePath"]).resolve() == (native / "hooks.json").resolve())

        if not any(map(matching_hook, app.notifications)):
            app.until("hook/completed", matching_hook, timeout=10)
        return thread


def cli_turn(host, workspace, native, env, command, prompt, reply):
    with app_server(host, workspace, env) as app:
        configure_trust(app, workspace, native, command)
    result = execute("Codex exec", [str(host), "exec", "--json", "--color", "never",
                                   "--skip-git-repo-check", prompt], env, workspace)
    events = [json.loads(line) for line in result.splitlines() if line.strip()]
    threads = [event["thread_id"] for event in events if event.get("type") == "thread.started"]
    require(len(threads) == 1 and sum(event.get("type") == "turn.completed" for event in events) == 1,
            "Codex exec", "expected exactly one native thread and completed turn")
    require(any(event.get("type") == "item.completed" and event["item"].get("type") == "agent_message"
                and event["item"].get("text") == reply for event in events),
            "Codex exec", "completed assistant reply did not match fixture")
    return threads[0]


def npm_codex(prefix, root, env):
    require((prefix / "codex.cmd").is_file() and not (prefix / "codex.exe").exists(),
            "Codex discovery", "expected only the npm command shim on PATH")
    platform_package = execute("Codex npm package", [
        "node", "-p", "require.resolve('@openai/codex-win32-x64/package.json', {paths: [process.argv[1]]})",
        str(prefix / "node_modules/@openai/codex"),
    ], env, root).strip()
    installed = Path(platform_package).parent / CODEX_MEMBER.removeprefix("package/")
    pinned = official_codex(root / "codex.exe")
    require(sha256(installed) == sha256(pinned), "Codex npm package", "binary differs from pinned platform archive")
    # Put only the npm shim's directory on PATH when running onboarding.
    pinned.unlink()
    return installed


def probe(cli, dist, npm_prefix, desktop_host):
    sys.path.insert(0, str(PLUGINS / "tests/native_agent_e2e"))
    from loopback_http import LoopbackHTTPServer
    from windows_codex_onboarding import PUBLIC, SourceOnboardingServer

    manifest = json.loads((dist / "codex/latest.json").read_text(encoding="utf-8"))
    version = manifest["version"]
    download, = manifest["downloads"]
    filename = f"cdxhooks-{version}-windows-x64.exe"
    hook = dist / "codex" / version / filename
    hook_digest = sha256(hook)
    require((download["platform"], download["arch"], download["filename"], download["target_filename"],
             download["sha256"]) == ("windows", "x64", filename, "cdxhooks.exe", hook_digest),
            "release manifest", "unexpected Windows Codex download")

    class ReleaseOnboardingServer(SourceOnboardingServer):
        def __init__(self):
            super().__init__(PLUGINS, hook)
            require(self.version == version, "release manifest", "runtime and manifest versions differ")
            self.artifact_path = f"{PUBLIC}/plugins/codex/{version}/{filename}"
            self.token_lifetime = 3600

        def _catalog(self):
            catalog = super()._catalog()
            catalog["agents"][0]["downloads"] = [{**download, "url": self.endpoint + self.artifact_path}]
            return catalog

        def _token(self):
            return {**super()._token(), "expires_in": self.token_lifetime}

    with tempfile.TemporaryDirectory(prefix="AIV Codex Server ", ignore_cleanup_errors=True) as temp:
        root = Path(temp).resolve()
        windows_config = run_path(str(PLUGINS / "scripts/native_config.py"))
        windows_config["WindowsCredentialStore"](root).protect(root, directory=True)
        workspace = root / "Workspace"
        workspace.mkdir()
        home = root / "User profile"
        home.mkdir()
        native = home / ("Shared Codex profile" if npm_prefix is not None else ".codex")
        env = isolated_env(root, home, native, npm_prefix)
        host = npm_codex(npm_prefix, root, env) if npm_prefix else desktop_host.resolve(strict=True)
        host_version = execute("official Windows Codex version", [str(host), "--version"], env, root).strip()
        detected = re.fullmatch(r"codex(?:-cli)? (\d+\.\d+\.\d+(?:[+-][\w.+-]+)?)", host_version)
        require(detected and (desktop_host is not None or detected[1] == CODEX_VERSION),
                "Codex version", "unexpected runtime revision")
        token = uuid4().hex
        prompt, reply = f"Reply once with Windows integration marker {token}.", f"Windows Codex probe {token}"
        if npm_prefix is not None:
            check_account_storage_preflight(cli, home, env, root, ReleaseOnboardingServer(), host)
            check_unchanged_config_rollback(home / "Confirmation rollback profile", env, root, ReleaseOnboardingServer())
        with ReleaseOnboardingServer() as collector, \
                responses_fixture(LoopbackHTTPServer, prompt, reply) as (model_endpoint, observations):
            identity = ["--base-url", collector.endpoint, "--space-id", collector.space_id,
                        "--agent-uuid", collector.agent_uuid]
            connect = [str(cli), "connect", "codex", *identity, "--python", sys.executable,
                       "--installation-token", collector.installation_token]
            preflight = execute("installer preflight", [*connect, "--dry-run"], env, root)
            require("Preflight checks passed" in preflight and not native.exists() and not any(collector.counts.values()),
                    "installer preflight", "preflight did not remain read-only")
            previous = seed_existing_registration(native)
            managed = native / "aivision/codex"
            ingest, cache, pending = (managed / name for name in (
                "ingest.json", "ingest-token.json", "pending-installation.json",
            ))
            if npm_prefix is not None:
                reject_shared_saved_credentials(home / "Writable saved authorization fixture", collector, connect, env,
                                                root, writable=True)
                reject_shared_saved_credentials(home / "Readable saved authorization fixture", collector, connect, env,
                                                root, writable=False)
                profile_sddl = seed_inherited_windows_acls(native, managed, env, root)
                host_configs = (native / 'config.toml', native / 'hooks.json')
                host_acls = windows_acls(host_configs, root)['entries']
                # A failed artifact check happens after the synthetic grant is
                # saved but before installation confirmation removes the pending file.
                collector.hook = b"fixture that fails artifact validation"
                execute("interrupted fixture installer", connect, env, root, expected_failure="Artifact checksum mismatch")
                collector.hook = hook.read_bytes()
                require(collector.counts["exchanges"] == 1 and not collector.counts["confirmations"],
                        "Windows credential ACL", "fixture did not leave a recoverable pending grant")
                assert_private_windows_acls((managed, pending), root)
            first_install = [*connect, "--collection-mode", "privacy"] if npm_prefix is not None else connect
            execute("installer", first_install, env, root)
            command = installed_command(native, hook_digest, previous)
            reinstall = [*connect, "--collection-mode", "full"] if npm_prefix is not None else connect
            if npm_prefix is not None:
                versions = managed / "versions"
                version_root = versions / f"{version}-{hook_digest[:12]}"
                version_hooks = version_root / "hooks"
                hook_paths = (versions, version_root, version_hooks, version_hooks / "cdxhooks.exe")
                assert_private_windows_acls(hook_paths, root)
                seed_fixture_group_access(hook_paths, env, root)
                before_rejection = collector.post_requests
                execute("reject the synthetic shared hook tree", reinstall, env, root,
                        expected_failure="Windows Codex requires private hook directories")
                require(collector.post_requests == before_rejection and not pending.exists(), "Windows hook ACL fixture",
                        "rejecting the shared hook tree changed authorization or telemetry state")
                versions.rename(root / "Retired fixture hook versions")
                collector.token_lifetime = 1
            execute("repeat installer", reinstall, env, root)
            collector.token_lifetime = 3600
            require(installed_command(native, hook_digest, previous) == command,
                    "repeat installer", "reinstall changed the managed launcher")
            if npm_prefix is not None:
                backups = tuple(path.with_name(path.name + ".aivision-backup") for path in (ingest, cache))
                host_backups = tuple(path.with_name(path.name + '.aivision-backup') for path in host_configs)
                credential_paths = (managed, ingest, cache, *backups, *host_backups)
                assert_private_windows_acls((*credential_paths, *hook_paths), root)
                assert_same_host_acls(host_configs, host_acls, root)
                require(not pending.exists(), "Windows credential ACL", "confirmed install left the pending grant")
            status_command = [sys.executable, str(PLUGINS / "scripts/connect"),
                              "--status", "--format", "json", "--agent", "codex", *identity]
            status = json.loads(execute("installer status", status_command, env, root))
            require(status["installed"] and status["registration"] == "verified" and status["credential"] == "valid",
                    "installer status", "status did not verify installation, registration and credentials")
            if npm_prefix is not None:
                check_out_of_tree_status(status_command, managed, hook, env, root)
            require(collector.counts["exchanges"] == 1 and collector.counts["confirmations"] == 2
                    and collector.counts["reports"] == 0, "installer", "grant or pre-turn telemetry mismatch")
            hook_file = native / "hooks.json"
            registration_digest = sha256(hook_file)
            config = native / "config.toml"
            config.write_text(
                'model_provider = "aiv-probe"\napproval_policy = "never"\nsandbox_mode = "read-only"\n'
                + config.read_text(encoding="utf-8")
                + '\n[model_providers.aiv-probe]\nname = "Local fixture"\n'
                + f"base_url = {json.dumps(model_endpoint)}\nenv_key = {json.dumps(MODEL_KEY)}\n"
                + 'wire_api = "responses"\nrequires_openai_auth = false\nsupports_websockets = false\n'
                + "request_max_retries = 0\nstream_max_retries = 0\n", encoding="utf-8",
            )
            if npm_prefix is not None:
                require(json.loads(cache.read_text(encoding="utf-8"))["valid_until"] < time.time() + 60,
                        "Windows credential ACL", "fixture cache will not require refresh on the next hook")
                refreshes_before_turn = collector.counts["refreshes"]
            if desktop_host is not None:
                thread = app_server_turn(host, workspace, native, env, command, prompt, reply)
            else:
                thread = cli_turn(host, workspace, native, env, command, prompt, reply)
            require(any(observations), "model", "fixture did not receive the matching real model request")
            require(sha256(hook_file) == registration_digest,
                    "registration", "Codex request changed the registered launcher")
            deadline = time.monotonic() + 35
            matched = set()
            while time.monotonic() < deadline:
                matched = {
                    span["trace_id"] for span in collector.spans
                    if re.fullmatch(r"[0-9a-f]{32}", span.get("trace_id") or "")
                    and not span.get("parent_span_id")
                    and span["attributes"].get("gen_ai.conversation.id") == thread
                    and token in json.dumps(span["attributes"])
                }
                if matched:
                    break
                time.sleep(0.1)
            require(len(matched) == 1, "authenticated OTLP", "expected one Trace for the Codex thread and marker")
            if npm_prefix is not None:
                refreshed = json.loads(cache.read_text(encoding="utf-8"))
                require(collector.counts["refreshes"] > refreshes_before_turn and refreshed["valid_until"] > time.time() + 60,
                        "Windows credential ACL", "the real Codex hook did not persist a fresh token")
                assert_private_windows_acls(credential_paths, root)
                require(windows_acls((native,), root)["entries"][0]["sddl"] == profile_sddl,
                        "Windows credential ACL", "onboarding changed permissions on the shared profile")
            return {"codex_version": detected[1], "codex_runtime_sha256": sha256(host),
                    "codex_cli_on_path": npm_prefix is not None, "codex_hook_sha256": hook_digest,
                    "codex_hook_version": version,
                    "host": "windows-x64", "installer": "source", "trusted_hooks": len(HOOK_EVENTS),
                    "trace_count": len(matched), "provider": "loopback-responses",
                    "grant_exchanges": collector.counts["exchanges"], "confirmations": collector.counts["confirmations"],
                    "preflight_read_only": True, "credential_verified": True,
                    "private_credential_acls_verified": npm_prefix is not None,
                    "private_versioned_hook_acls_verified": npm_prefix is not None,
                    "shared_empty_home_rejected_before_account_provisioning": npm_prefix is not None,
                    "readonly_config_rejected_before_account_provisioning": npm_prefix is not None,
                    "invalid_host_config_rejected_before_account_provisioning": npm_prefix is not None,
                    "uneditable_inline_features_rejected_before_account_provisioning": npm_prefix is not None,
                    "unsupported_host_rejected_before_account_provisioning": npm_prefix is not None,
                    "unsupported_host_rejected_before_direct_grant": npm_prefix is not None,
                    "acl_denied_profile_creation_rejected_before_authorization": npm_prefix is not None,
                    "acl_denied_config_replacement_rejected_before_authorization": npm_prefix is not None,
                    "non_admin_caller_storage_access_verified": npm_prefix is not None,
                    "shared_hook_tree_rejected_before_authorization": npm_prefix is not None,
                    "shared_saved_credentials_rejected_before_authorization": npm_prefix is not None,
                    "readable_saved_credentials_rejected_before_authorization": npm_prefix is not None,
                    "unchanged_config_rollback_and_retry_verified": npm_prefix is not None,
                    "out_of_tree_hook_status_rejected": npm_prefix is not None,
                    "turn_completed": True, "stop_hook_notification_verified": desktop_host is not None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    runtime = parser.add_mutually_exclusive_group(required=True)
    runtime.add_argument("--npm-prefix", type=Path)
    runtime.add_argument("--desktop-host", type=Path)
    args = parser.parse_args()
    receipt = {"surface": "desktop-bundled-app-server" if args.desktop_host else "official-npm-cli", "result": "failure"}
    try:
        require(platform.system() == "Windows" and platform.machine().upper() in {"AMD64", "X86_64"},
                "host", "requires native Windows x64")
        revision = os.environ["SOURCE_SHA"]
        require(re.fullmatch(r"[0-9a-f]{40}", revision), "source", "invalid checkout identity")
        receipt["source_sha"] = revision
        require(args.archive.name == ASSET, "release CLI", "unexpected Windows ZIP name")
        with ZipFile(args.archive) as package, package.open("aiv.exe") as binary:
            require(sha256(args.cli) == hashlib.file_digest(binary, "sha256").hexdigest(),
                    "release CLI", "installed aiv differs from the candidate ZIP")
        receipt["aiv_archive_sha256"] = sha256(args.archive)
        receipt.update(probe(args.cli.resolve(strict=True), args.dist.resolve(strict=True),
                             args.npm_prefix, args.desktop_host))
        receipt["result"] = "success"
    except RuntimeError as error:
        receipt["failure"] = str(error)
        raise
    except Exception as error:
        receipt["failure"] = type(error).__name__
        raise
    finally:
        args.receipt.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
