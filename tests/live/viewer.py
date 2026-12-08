"""Live-test helpers for ticket 02: a sized `hc attach` viewer and a polling wait."""
import fcntl
import os
import pty
import signal
import struct
import termios
import threading
import time
import unittest

from herdr_bridge.core_adapter import find_tool


class SizedViewer:
    """`hc attach <terminal>` in a pty of a given size, like the phone or the anchor. Output is
    drained in a thread so the attach never blocks. Ended by terminating the process (never by
    typing ctrl+\\ into it); cleanup is registered with the test."""

    def __init__(self, test: unittest.TestCase, terminal: str, cols: int, rows: int):
        hc = find_tool("hc", "~/.local/bin/hc")
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.execv(hc, ["hc", "attach", terminal])
            finally:
                os._exit(127)
        self.resize(cols, rows)
        self._reader = threading.Thread(target=self._drain, daemon=True)
        self._reader.start()
        test.addCleanup(self.stop)

    def _drain(self):
        while True:
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                return
            if not chunk:
                return

    def resize(self, cols: int, rows: int):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def send_text(self, text: str):
        os.write(self.fd, text.encode())

    def stop(self):
        if self.pid:
            try:
                os.kill(self.pid, signal.SIGTERM)
                os.waitpid(self.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            self.pid = None
            self._reader.join(timeout=2)
            try:
                os.close(self.fd)
            except OSError:
                pass


def wait_until(predicate, timeout=10.0, interval=0.3):
    end = time.time() + timeout
    while True:
        value = predicate()
        if value or time.time() > end:
            return value
        time.sleep(interval)
