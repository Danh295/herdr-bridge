"""Which laptop screen is in front: the herdr TUI ("tui") or the Herdr desktop app ("app").

Mirrors use it to choose the agent's size (mirror.SizePolicy): the screen in front gets a
correctly sized agent. On macOS the frontmost application decides: the desktop app's bundle id
means "app", anything else (the terminal hosting the TUI, or any other app) means "tui". A change
counts only once it has held for `settle` seconds, so Cmd-Tabbing past an app doesn't resize every
agent. Elsewhere (no `lsappinfo`), the watcher never reports, and mirrors keep the old behaviour.
"""
from __future__ import annotations

import logging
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


def focus_of(bundle: Optional[str]) -> Optional[str]:
    if bundle is None:
        return None
    return "app" if bundle in APP_BUNDLES else "tui"


class FocusWatcher:
    """Polls the frontmost app and reports settled changes of focus to a handler."""

    def __init__(self, front: Callable[[], Optional[str]] = lsappinfo_front_bundle,
                 interval: float = 0.5, settle: float = 1.0, clock=time.monotonic):
        self.front = front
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

    def poll(self, handler) -> None:
        """One step: read the front app and report a change that has settled."""
        focus = focus_of(self.front())
        if focus is None:
            return
        now = self.clock()
        if focus != self._candidate:
            self._candidate, self._since = focus, now
        if focus != self.reported and (self.reported is None or now - self._since >= self.settle):
            self.reported = focus  # the very first reading counts at once
            handler(focus)

    def start(self, handler) -> None:
        def loop():
            while not self._stop.is_set():
                try:
                    self.poll(handler)
                except Exception:
                    log.exception("focus watcher failed a poll")
                self._stop.wait(self.interval)

        threading.Thread(target=loop, daemon=True, name="focus").start()

    def stop(self) -> None:
        self._stop.set()
