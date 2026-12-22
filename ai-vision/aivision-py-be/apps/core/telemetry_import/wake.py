import os
import stat
import tempfile
from pathlib import Path

from django.conf import settings


def resolve_wake_path() -> Path:
    configured = settings.AIVISION_TELEMETRY_IMPORT_WAKE_FILE
    if configured:
        return Path(configured)
    return (
        Path(settings.AIVISION_LOG_DIR or tempfile.gettempdir())
        / ".telemetry-import-wake"
    )


def _open_wake_file(path, flags):
    fd = os.open(path, flags | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("Wake path must be a regular file")
    return fd


def check_wake_path_writable() -> bool:
    path = resolve_wake_path()
    try:
        # Probe the directory with a temporary file so readiness never wakes a worker.
        with tempfile.TemporaryFile(dir=path.parent):
            pass
        try:
            os.close(_open_wake_file(path, 0))
        except FileNotFoundError:
            # A dangling symlink must fail the same way it would during touch.
            return not path.is_symlink()
    except (OSError, ValueError):
        return False
    return True


def touch_wake_file() -> None:
    fd = _open_wake_file(resolve_wake_path(), os.O_CREAT)
    try:
        os.utime(fd)
    finally:
        os.close(fd)
