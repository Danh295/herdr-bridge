#!/usr/bin/env python3
"""Mirror program: runs `herdr agent attach <pane>` in a pseudo-terminal it owns.

Input and output pass straight through; the outer terminal's size changes are forwarded to the
inner pty; an Inbox status (OSC 7501) is written into the output only between proxied chunks
AND only when the agent's own escape sequence is complete, so it can never land inside one.
Status updates arrive on an optional control channel (see control.py). When the inner attach
exits, so does the mirror (the real agent is untouched).

Self-contained (stdlib, no package imports): herdr-core runs it by absolute path.
usage: mirror.py --herdr BIN --socket PATH --pane ID --app NAME --state STATE [--control PATH]
"""
import argparse
import fcntl
import json
import os
import pty
import select
import signal
import socket
import struct
import sys
import termios
import time
import tty


def osc7501(state: str, app: str) -> bytes:
    return f"\033]7501;state={state}:app={app}\033\\".encode()


class EscapeTracker:
    """Follows an output byte stream and says whether it is at a safe boundary: not inside an
    ESC/CSI/OSC/DCS-style sequence and not inside a multi-byte UTF-8 character."""

    GROUND, ESC, CSI, STR, STR_ESC = range(5)

    def __init__(self):
        self.mode = self.GROUND
        self.utf8_left = 0

    @property
    def at_boundary(self) -> bool:
        return self.mode == self.GROUND and self.utf8_left == 0

    def feed(self, data: bytes) -> None:
        for b in data:
            self._byte(b)

    def _byte(self, b: int) -> None:
        m = self.mode
        if m == self.STR_ESC:
            if b == 0x5C:  # ESC \ : string terminator
                self.mode = self.GROUND
                return
            self.mode = m = self.ESC  # ESC started a new sequence; handle b below
        if m == self.STR:
            if b in (0x07, 0x18, 0x1A):
                self.mode = self.GROUND
            elif b == 0x1B:
                self.mode = self.STR_ESC
        elif m == self.CSI:
            if b == 0x1B:
                self.mode = self.ESC
            elif 0x40 <= b <= 0x7E or b in (0x18, 0x1A):
                self.mode = self.GROUND
        elif m == self.ESC:
            if b == 0x5B:
                self.mode = self.CSI
            elif b in (0x5D, 0x50, 0x58, 0x5E, 0x5F):  # ] P X ^ _
                self.mode = self.STR
            elif b == 0x1B or 0x20 <= b <= 0x2F:
                pass  # restart / intermediate bytes
            else:
                self.mode = self.GROUND
        else:  # ground
            if self.utf8_left:
                if 0x80 <= b <= 0xBF:
                    self.utf8_left -= 1
                    return
                self.utf8_left = 0  # malformed: reprocess as a fresh byte
            if b == 0x1B:
                self.mode = self.ESC
            elif 0xC2 <= b <= 0xDF:
                self.utf8_left = 1
            elif 0xE0 <= b <= 0xEF:
                self.utf8_left = 2
            elif 0xF0 <= b <= 0xF4:
                self.utf8_left = 3


def _write_all(fd: int, data: bytes) -> None:
    while data:
        data = data[os.write(fd, data):]


def _winsize(fd: int):
    return fcntl.ioctl(fd, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0))


def _bind_control(path: str) -> socket.socket:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.connect(path)
        probe.close()
        return None  # another live mirror owns this channel: don't steal it
    except OSError:
        pass  # nothing listening: a stale socket file (or none)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    os.chmod(path, 0o600)
    srv.listen(4)
    srv.setblocking(False)
    return srv


def _take_messages(clients, conn, chunk):
    """Buffer `chunk` for `conn`; return the complete JSON lines it finished."""
    *lines, rest = (clients[conn] + chunk).split(b"\n")
    if not chunk:  # EOF: an unterminated last line still counts
        lines.append(rest)
        rest = b""
    clients[conn] = rest
    return lines


def _reap(pid: int, master: int, grace: float = 0.5) -> int:
    """End the inner attach: ask it to hang up, SIGKILL it if it ignores us. Closes `master`:
    nobody reads it any more, and the attach can't exit while output it wrote waits to be read.
    `grace` stays well under the 1 s after which hc SIGKILLs this program."""
    try:
        os.kill(pid, signal.SIGHUP)  # no-op if it already exited (still a zombie)
    except ProcessLookupError:
        pass
    os.close(master)
    deadline = time.time() + grace
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            return status
        if time.time() > deadline:
            os.kill(pid, signal.SIGKILL)
            return os.waitpid(pid, 0)[1]
        time.sleep(0.02)


def run(argv_inner, env, state, app, control=None) -> int:
    """Proxy `argv_inner` through a pty we own until it exits; return its exit code."""
    out_fd, in_fd = sys.stdout.fileno(), sys.stdin.fileno()
    saved_attrs = termios.tcgetattr(in_fd) if os.isatty(in_fd) else None

    pid, master = pty.fork()
    if pid == 0:
        try:
            os.execve(argv_inner[0], argv_inner, env)
        finally:
            os._exit(127)

    def sync_size():
        try:
            fcntl.ioctl(master, termios.TIOCSWINSZ, _winsize(out_fd))
        except OSError:
            pass

    wake_r, wake_w = socket.socketpair()
    wake_r.setblocking(False)
    wake_w.setblocking(False)
    signal.set_wakeup_fd(wake_w.fileno())
    stopping = []
    signal.signal(signal.SIGWINCH, lambda *_: None)  # the wakeup fd does the work
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, lambda *_: stopping.append(1))

    srv = _bind_control(control) if control else None
    clients = {}  # connection -> buffered partial line
    tracker = EscapeTracker()
    pending = osc7501(state, app)  # latest status not yet written; only the latest matters
    try:
        if saved_attrs is not None:
            tty.setraw(in_fd)
        sync_size()
        while not stopping:
            if pending and tracker.at_boundary:
                _write_all(out_fd, pending)
                pending = b""
            rl = [in_fd, master, wake_r] + ([srv] if srv else []) + list(clients)
            try:
                ready, _, _ = select.select(rl, [], [])
            except InterruptedError:
                continue
            if wake_r in ready:
                wake_r.recv(4096)
                sync_size()
            if master in ready:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    data = b""
                if not data:
                    break
                _write_all(out_fd, data)
                tracker.feed(data)
            if in_fd in ready:
                data = os.read(in_fd, 65536)
                if not data:
                    break  # the outer terminal went away
                try:
                    _write_all(master, data)
                except OSError:
                    break
            if srv in ready:
                conn, _ = srv.accept()
                conn.setblocking(False)
                clients[conn] = b""
            for conn in [c for c in clients if c in ready]:
                try:
                    chunk = conn.recv(4096)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                for line in _take_messages(clients, conn, chunk):
                    try:
                        msg = json.loads(line)
                        new_app = str(msg.get("app", app))
                        pending = osc7501(str(msg["state"]), new_app)
                        app = new_app
                    except (ValueError, KeyError, TypeError, AttributeError):
                        pass  # ignore junk; never take the mirror down
                if not chunk:
                    del clients[conn]
                    conn.close()
    finally:
        signal.set_wakeup_fd(-1)
        status = _reap(pid, master)
        if srv:  # only if we own it
            srv.close()
            try:
                os.unlink(control)
            except FileNotFoundError:
                pass
        if saved_attrs is not None:
            termios.tcsetattr(in_fd, termios.TCSADRAIN, saved_attrs)
    return os.waitstatus_to_exitcode(status)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--herdr", required=True)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--pane", required=True)
    ap.add_argument("--app", required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--control", default=None, help="Unix socket path for status updates")
    a = ap.parse_args(argv)
    env = dict(os.environ, HERDR_SOCKET_PATH=a.socket)
    code = run([a.herdr, "agent", "attach", a.pane], env, a.state, a.app, a.control)
    sys.exit(code if code >= 0 else 128 - code)


if __name__ == "__main__":
    main()
