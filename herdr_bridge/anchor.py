"""The real anchor: `hc attach <address>` running in a pty of a given size.

Holding a viewer attached keeps the mirror (and so the agent) at the pane's laptop size, also
after the last other viewer leaves (hc would fall back to 200x120). The pty is resized with
TIOCSWINSZ. It is stopped by terminating the process, never by typing a detach key into it
(that byte could be passed through to the real agent).
"""
from __future__ import annotations

import fcntl
import logging
import os
import pty
import struct
import subprocess
import termios
import threading
from typing import Callable, Optional

from .ports import Size

log = logging.getLogger("herdr_bridge")


def set_winsize(fd: int, size: Size) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", size.rows, size.cols, 0, 0))


class Anchor:
    """One running anchor. `on_exit()` is called from the watcher thread if the process ends
    without stop() having been called."""

    def __init__(self, hc: str, address: str, size: Size, on_exit: Optional[Callable[[], None]] = None):
        self.address = address
        self._on_exit = on_exit
        self._stopping = False
        self._closed = False
        self._fd_lock = threading.Lock()
        master, slave = pty.openpty()
        set_winsize(slave, size)  # sized before hc starts, so its first attach already has it
        try:
            self._proc = subprocess.Popen(
                [hc, "attach", address], stdin=slave, stdout=slave, stderr=slave,
                start_new_session=True, close_fds=True)
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)
        self._master = master
        self.size = size
        self._watcher = threading.Thread(target=self._watch, daemon=True,
                                         name=f"anchor-{address}")
        self._watcher.start()

    @property
    def pid(self) -> int:
        return self._proc.pid

    def _watch(self):
        # Drain output so the attach never blocks on a full pty, until the process closes it.
        while True:
            try:
                if not os.read(self._master, 65536):
                    break
            except OSError:
                break
        self._proc.wait()
        if not self._stopping and self._on_exit:
            try:
                self._on_exit()
            except Exception:
                log.exception("anchor exit handler failed for %s", self.address)

    def resize(self, size: Size) -> None:
        with self._fd_lock:
            if self._closed:
                return
            set_winsize(self._master, size)
            self.size = size

    def alive(self) -> bool:
        return self._proc.poll() is None

    def stop(self) -> None:
        self._stopping = True
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait()
        self._watcher.join(timeout=2)
        if not self._watcher.is_alive():  # else the watcher may still be reading the fd
            with self._fd_lock:
                self._closed = True
                try:
                    os.close(self._master)
                except OSError:
                    pass
