"""Which laptop screen is in front: the herdr TUI ("tui") or the Herdr desktop app ("app").

Mirrors use it to choose the agent's size (mirror.SizePolicy): the screen in front gets a
correctly sized agent. On macOS the frontmost application decides: the desktop app's bundle id
means "app", anything else (the terminal hosting the TUI, or any other app) means "tui". A change
counts only once it has held for `settle` seconds, so Cmd-Tabbing past an app doesn't resize every
agent. Elsewhere (no `lsappinfo`), the watcher never reports, and mirrors keep the old behaviour.
"""
from __future__ import annotations

import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, Optional

log = logging.getLogger("herdr_bridge")

APP_BUNDLES = ("dev.herdr.app",)


def lsappinfo_front_bundle(timeout: float = 2.0) -> Optional[str]:
    """Bundle id of the frontmost application, or None if it can't be told."""
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True,
                             timeout=timeout).stdout.strip()
        if not asn:
            return None
        out = subprocess.run(["lsappinfo", "info", "-only", "bundleid", asn],
                             capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    # "CFBundleIdentifier"="dev.herdr.app"
    _, _, value = out.strip().partition("=")
    value = value.strip().strip('"')
    return value or None


def lsappinfo_app_running(bundles=APP_BUNDLES, timeout: float = 2.0) -> Optional[bool]:
    """Whether the desktop app is running (None if it can't be told)."""
    try:
        for bundle in bundles:
            out = subprocess.run(["lsappinfo", "find", f"bundleid={bundle}"], capture_output=True,
                                 text=True, timeout=timeout).stdout
            if "ASN:" in out:
                return True
    except (OSError, subprocess.SubprocessError):
        return None
    return False


def client_session(argv) -> Optional[str]:
    """The session a herdr TUI client process is attached to, from its argv, else None: `herdr`
    (default session), `herdr --session NAME`, `herdr session attach NAME`. Remote clients and
    every other subcommand (server, agent attach, pane ...) are not local TUI clients."""
    if not argv or os.path.basename(argv[0]) != "herdr":
        return None
    session, rest, args = "default", [], list(argv[1:])
    while args:
        a = args.pop(0)
        if a == "--session" and args:
            session = args.pop(0)
        elif a.startswith("--session="):
            session = a.split("=", 1)[1]
        elif a in ("--remote", "--machine"):
            return None
        else:
            rest.append(a)
    if not rest:
        return session
    if rest[:2] == ["session", "attach"] and len(rest) == 3:
        return rest[2]
    return None


def tui_clients(timeout: float = 2.0) -> Optional[set]:
    """Sessions with a local herdr TUI client attached (from the process list), or None."""
    try:
        out = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True,
                             timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = set()
    for line in out.splitlines():
        try:
            session = client_session(shlex.split(line))
        except ValueError:
            continue
        if session:
            found.add(session)
    return found


def focus_of(bundle: Optional[str]) -> Optional[str]:
    if bundle is None:
        return None
    return "app" if bundle in APP_BUNDLES else "tui"


class FocusWatcher:
    """Polls the frontmost app and reports settled changes of focus to a handler; also whether
    the desktop app is running (reported at once, on every change)."""

    def __init__(self, front: Callable[[], Optional[str]] = lsappinfo_front_bundle,
                 interval: float = 0.5, settle: float = 1.0, clock=time.monotonic,
                 app_running: Callable[[], Optional[bool]] = lsappinfo_app_running,
                 tui_open: Optional[Callable[[], Optional[bool]]] = None, slow_every: int = 5):
        self.front = front
        self.app_running = app_running
        self.app_reported = None
        self.tui_open = tui_open  # this session has a TUI client attached (None: don't watch)
        self.tui_reported = None
        # app running / TUI clients change rarely: checked every `slow_every` polls (2.5 s)
        self.slow_every = max(1, slow_every)
        self._polls = 0
        self.interval = interval
        self.settle = settle
        self.clock = clock
        self.reported = None
        self._candidate = None
        self._since = 0.0
        self._stop = threading.Event()

    @staticmethod
    def available() -> bool:
        return sys.platform == "darwin" and shutil.which("lsappinfo") is not None

    def poll(self, handler, on_app=None, on_tui=None) -> None:
        """One step: read the front app and report a change that has settled."""
        slow = self._polls % self.slow_every == 0
        self._polls += 1
        if slow and on_tui is not None and self.tui_open is not None:
            tui = self.tui_open()
            if tui is not None and tui != self.tui_reported:
                self.tui_reported = tui
                on_tui(tui)
        if slow and on_app is not None:
            running = self.app_running()
            if running is not None and running != self.app_reported:
                self.app_reported = running
                on_app(running)
        focus = focus_of(self.front())
        if focus is None:
            return
        now = self.clock()
        if focus != self._candidate:
            self._candidate, self._since = focus, now
        if focus != self.reported and (self.reported is None or now - self._since >= self.settle):
            self.reported = focus  # the very first reading counts at once
            handler(focus)

    def start(self, handler, on_app=None, on_tui=None) -> None:
        def loop():
            while not self._stop.is_set():
                try:
                    self.poll(handler, on_app, on_tui)
                except Exception:
                    log.exception("focus watcher failed a poll")
                self._stop.wait(self.interval)

        threading.Thread(target=loop, daemon=True, name="focus").start()

    def stop(self) -> None:
        self._stop.set()
