"""Persistent state for the guarded broadcast.

Three files, all under your state dir (default local/, gitignored):

- broadcast_daily_<network>.json  the daily spend total: {"date", "total"}.
  Fail closed: with a daily cap active the file is
  the only evidence of what was already spent today, so missing, unreadable or
  corrupt state must NEVER be replaced by a silent zero — a send is refused
  mid-run, and a corrupt file refuses startup. Preflight creates a missing
  file (a logged, deliberate start); deleting the file removes the
  spend history (documented in the README).
- broadcast_daily_<network>.lock  a cross-process lock (empty file) held
  across the guarded send's read, check, and update, so two server processes
  on the same state dir serialize instead of both passing the daily cap.
- broadcast_audit.log             one line per broadcast attempt (allowed or
  refused): time, outcome, tx id, network, reason. Numbers and fixed words
  only — never the payload, never node text.

The files carry no addresses, no memos, no hex.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

AUDIT_FILE_NAME = "broadcast_audit.log"
DAILY_FILE_PREFIX = "broadcast_daily_"


class BroadcastStateError(Exception):
    """The daily state file is unusable. kind names the problem: missing,
    unreadable or corrupt; path is where you look. The file content
    is never echoed (a corrupt file may hold anything)."""

    def __init__(self, kind: str, path: str) -> None:
        self.kind = kind
        self.path = path
        super().__init__(f"{kind}: {path}")


def today_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def daily_state_path(state_dir: str, network: str) -> Path:
    return Path(state_dir) / f"{DAILY_FILE_PREFIX}{network}.json"


def audit_log_path(state_dir: str) -> Path:
    return Path(state_dir) / AUDIT_FILE_NAME


def daily_lock_path(state_dir: str, network: str) -> Path:
    return Path(state_dir) / f"{DAILY_FILE_PREFIX}{network}.lock"


def acquire_daily_lock(path: Path) -> IO[str]:
    """An exclusive cross-process lock held across the guard's read, check,
    send, and update: two server processes on the same state dir are
    serialized, so neither can pass a daily cap the other already spent.
    The lock lives on a separate file because the state save renames the
    state file, which would carry a lock on it. The OS drops the lock on
    process death, so a crashed server leaves no stale lock. The locking
    module (fcntl on POSIX, msvcrt on Windows) is imported here, not at
    module top, so a read-only server starts on platforms without fcntl;
    OSError = the lock could not be taken, and the caller refuses the send."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a", encoding="utf-8")
    try:
        _lock_exclusive(handle)
    except BaseException:
        handle.close()
        raise
    return handle


def release_daily_lock(handle: IO[str]) -> None:
    try:
        _unlock(handle)
    finally:
        handle.close()


def _lock_exclusive(handle: IO[str]) -> None:
    if sys.platform == "win32":
        # msvcrt.locking is advisory and process-wide like flock: the one
        # byte at the (empty) file's start is the lock token.
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock(handle: IO[str]) -> None:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def load_daily_state(path: Path) -> tuple[str, int]:
    """(date, total) or BroadcastStateError — never a guessed value."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise BroadcastStateError("missing", str(path)) from None
    except OSError:
        raise BroadcastStateError("unreadable", str(path)) from None
    try:
        data = json.loads(raw)
        date, total = data["date"], data["total"]
        if (
            not isinstance(date, str)
            or isinstance(total, bool)
            or not isinstance(total, int)
            or total < 0
        ):
            raise ValueError
        datetime.strptime(date, "%Y-%m-%d")
    except (ValueError, TypeError, KeyError):
        raise BroadcastStateError("corrupt", str(path)) from None
    return date, total


def ensure_daily_state(path: Path) -> bool:
    """Preflight: a missing file is created with today's date and a zero
    total (returns True = created); an existing file must load cleanly or
    startup is refused. Corrupt or unreadable state is never rewritten."""
    if path.exists():
        load_daily_state(path)
        return False
    _write_atomic(path, {"date": today_utc(), "total": 0})
    return True


def save_daily_state(path: Path, date: str, total: int) -> None:
    _write_atomic(path, {"date": date, "total": total})


def append_audit_line(path: Path, line: str) -> bool:
    """One append + flush. Returns False instead of raising when the file
    cannot be written: the stderr line is the authoritative audit, and a
    full disk must not crash a refusal."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # LF line endings: the audit file keeps identical bytes on every
        # platform (no CRLF translation on Windows).
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
            handle.flush()
        return True
    except OSError:
        return False


def _write_atomic(path: Path, data: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
