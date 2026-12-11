"""Startup-hook entry and the per-session lock (ticket 08).

The herdr plugin's `[[startup]]` hook runs `python3 -m herdr_bridge.launch`. It derives the session
from HERDR_SOCKET_PATH, makes sure the state dir exists, starts `python3 -m herdr_bridge` detached
(own session, stdin /dev/null, output appended to <state>/<session>.log) and exits 0 at once: startup
hooks are one-shot and unsupervised (ADR 0002). Extra arguments are passed on to the bridge
(e.g. `--workspace <id>` for throwaway runs).

The lock lives in the bridge process, not here: `acquire_lock` takes a non-blocking flock on
<state>/<session>.lock for the bridge's whole life. The OS drops it on any exit (clean stop, crash,
SIGKILL), so nothing has to release it. A bridge that finds it held retries for a bounded time and
then gives up quietly, except that it waits for as long as the holder says it is stopping (e.g. after a
live handoff replaced its server): giving up then would leave the session with no bridge. The holder
says so with a sibling <session>.stopping file holding its pid (the lock file itself stays a bare pid).
"""
import fcntl
import hashlib
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from .control import state_dir
from .herdr_adapter import session_name, socket_path_from_env

log = logging.getLogger("herdr_bridge")

LOCK_RETRY_SECONDS = 10.0


def safe_session(session: str) -> str:
    """A file-name-safe form of a session name (a socket path used as identity gets a hash)."""
    clean = re.sub(r"[^A-Za-z0-9_.-]", "_", session)
    if clean != session or not clean:
        clean = f"{clean[-40:]}-{hashlib.sha1(session.encode()).hexdigest()[:8]}"
    return clean


def lock_path(session: str, base: Optional[Path] = None, workspace: Optional[str] = None) -> Path:
    """One lock per session; a bridge limited to a workspace (throwaway runs) gets its own, so it
    never blocks, or is blocked by, the session's real bridge."""
    suffix = f"@{safe_session(workspace)}" if workspace else ""  # safe_session never emits '@'
    return (base or state_dir()) / f"{safe_session(session)}{suffix}.lock"


def log_path(session: str, base: Optional[Path] = None) -> Path:
    return (base or state_dir()) / f"{safe_session(session)}.log"


def stopping_path(lock: Path) -> Path:
    return lock.with_name(lock.name[:-len(".lock")] + ".stopping")


def mark_stopping(lock: Path) -> None:
    """Called by the bridge holding `lock` when it begins to stop."""
    stopping_path(lock).write_text(f"{os.getpid()}\n")


def holder_is_stopping(lock: Path) -> bool:
    """Only meaningful while someone holds `lock`: a dead bridge's marker names another pid."""
    try:
        return stopping_path(lock).read_text().strip() == lock.read_text().strip() != ""
    except OSError:
        return False


def acquire_lock(path: Path, wait: float = LOCK_RETRY_SECONDS, poll: float = 0.2,
                 sleep=time.sleep, clock=time.monotonic):
    """Take the exclusive lock on `path`, retrying for up to `wait` seconds, not counting time the
    holder spends stopping. Returns the open file (keep it referenced for the process's life) or
    None if someone else still holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+")
    deadline = clock() + wait
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if holder_is_stopping(path):
                deadline = clock() + wait
            elif clock() >= deadline:
                f.close()
                return None
            sleep(poll)
            continue
        f.seek(0)
        f.truncate()
        f.write(f"{os.getpid()}\n")
        f.flush()
        try:
            stopping_path(path).unlink()  # the previous holder's, if any
        except FileNotFoundError:
            pass
        return f


def bridge_command(socket_path: str, log_file: Path, extra=()) -> list:
    return [sys.executable, "-m", "herdr_bridge", "--socket", socket_path, "--log", str(log_file),
            *extra]


def launch(socket_path: Optional[str] = None, extra=(), base: Optional[Path] = None) -> int:
    """Start the bridge for the session behind `socket_path`, detached. Always returns at once."""
    socket_path = socket_path or socket_path_from_env()
    session = session_name(socket_path)
    base = base or state_dir()
    base.mkdir(parents=True, exist_ok=True)
    log_file = log_path(session, base)
    env = dict(os.environ, HERDR_PLUGIN_STATE_DIR=str(base))
    with open(log_file, "ab") as out:
        proc = subprocess.Popen(bridge_command(socket_path, log_file, extra),
                                stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                start_new_session=True, close_fds=True, env=env,
                                cwd=str(Path(__file__).resolve().parent.parent))
    print(f"herdr-bridge: started bridge pid {proc.pid} for session {session} (log {log_file})")
    return 0


def main(argv=None):
    return launch(extra=sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
