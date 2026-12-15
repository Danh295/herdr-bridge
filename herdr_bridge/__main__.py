"""Run the bridge for one herdr session.

usage: python3 -m herdr_bridge [--socket PATH] [--workspace ID] [--log FILE]
Takes the session's lock first (see launch.py); exits 0 if another bridge holds it.
--socket defaults to $HERDR_SOCKET_PATH (else the default session).
--workspace limits mirroring to one workspace (for throwaway test runs).
"""
import argparse
import logging
import signal
import sys
import threading

from .bridge import Bridge
from .core_adapter import HcConnect
from .focus import FocusWatcher, tui_clients
from .herdr_adapter import HerdrSocket, session_name, socket_path_from_env
from .launch import acquire_lock, lock_path, mark_stopping


def main(argv=None):
    ap = argparse.ArgumentParser(prog="herdr_bridge")
    ap.add_argument("--socket", default=None)
    ap.add_argument("--workspace", default=None)
    ap.add_argument("--log", default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
        **({"filename": a.log} if a.log else {"stream": sys.stderr}))
    socket_path = a.socket or socket_path_from_env()
    log = logging.getLogger("herdr_bridge")
    # One bridge per session: hold the lock for this process's whole life (the OS drops it on any
    # exit). Retried: after a live handoff the old bridge may still be stopping.
    path = lock_path(session_name(socket_path), workspace=a.workspace)
    lock = acquire_lock(path)
    if lock is None:
        log.info("another bridge holds the lock for session %s; exiting", session_name(socket_path))
        return 0
    herdr = HerdrSocket(socket_path, workspace_id=a.workspace)
    core = HcConnect(socket_path)
    log.info(
        "bridge starting for session %s (%s)%s", herdr.session, socket_path,
        f" limited to workspace {a.workspace}" if a.workspace else "")
    try:
        def tui_open():
            sessions = tui_clients()
            return None if sessions is None else herdr.session in sessions

        watcher = FocusWatcher(tui_open=tui_open) if FocusWatcher.available() else None
        if watcher is None:
            log.info("no laptop focus detection here; mirrors follow their viewers' size")
        bridge = Bridge(herdr, core, on_stopping=lambda: mark_stopping(path),
                        focus_watcher=watcher)

        def on_signal(signum, frame):
            # From another thread: the handler interrupts the main thread, which may be inside
            # the bridge's own queue.
            threading.Thread(target=bridge.stop, daemon=True).start()

        signal.signal(signal.SIGTERM, on_signal)
        signal.signal(signal.SIGINT, on_signal)
        bridge.run()
    finally:
        core.close()


if __name__ == "__main__":
    sys.exit(main())
