#!/usr/bin/env python3
"""Mirror program: runs `herdr terminal attach <terminal_id>` in a pseudo-terminal it owns.

Input and output pass straight through; the inner pty's size (the real agent pane's) is chosen
by SizePolicy from the outer terminal's size and what the bridge says about the laptop's TUI; an Inbox status (OSC 7501) is written into the output only between proxied chunks
AND only when the agent's own escape sequence is complete, so it can never land inside one.
Status updates arrive on an optional control channel (see control.py). When the inner attach
exits, so does the mirror (the real agent is untouched).

Self-contained (stdlib, no package imports): herdr-core runs it by absolute path.
usage: mirror.py --herdr BIN --socket PATH --terminal ID [--app NAME --state STATE] [--control PATH]
       [--takeover]
Without --state (a shell pane's mirror) it announces no Inbox status until told one.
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


# hc's size for a terminal no viewer is attached to: never a size anybody is looking at.
HEADLESS = (200, 120)

# For this long after the bridge first speaks to a new mirror, size changes are taken to be the
# desktop app attaching it (an open app picks up a new mirror within a second or two), not the
# phone, which can't open a terminal it hasn't been shown yet.
ATTACH_GRACE = 5.0

# A grace from the bridge also covers this many seconds before it arrived: the bridge notices the
# desktop app launching only on its next poll, after the app may already have attached.
LATE_GRACE = 4.0

# Once a covered desktop app starts catching up (see SizePolicy.expect_app), its further size changes
# for this long are part of the same catch-up.
CATCH_UP_GRACE = 4.0

# How many of the desktop app's sizes are remembered (its windows and zoom levels).
APP_SIZES = 4


class SizePolicy:
    """Chooses the inner pty's size, which is the size the real agent pane gets.

    The outer size is the one herdr-core gives this terminal: that of its most recently attached
    viewer still connected (the desktop app, the phone, or the bridge's anchor). The bridge adds
    the TUI pane's size and which laptop screen is in front ("tui" or "app"). Rules:
      - Nothing from the bridge yet (an older bridge, or no focus detection): follow the outer
        size, as before. With a TUI size but no focus known, the TUI size while no viewer
        holds the terminal (none ever did, or the last one left).
      - App in front: follow the outer size (the desktop app's), except hc's headless size.
      - TUI in front: keep the TUI pane's size, unless the outer size changes to one that is
        neither the TUI's nor the desktop app's last known size: that is taken to be the phone,
        and followed until the outer size comes back or the laptop focus changes. Changes in the
        first ATTACH_GRACE seconds, and in a grace the bridge opens (the desktop app
        launching), are the desktop app's. So is the next unexplained one, however
        late, while the bridge says the app still has to catch up (expect_app).
    The desktop app's sizes are remembered as a short list, so a phone attached while the app was
    in front, once gone, leaves the app's own size still known.
    Sizes are (cols, rows) tuples."""

    def __init__(self, outer, clock=time.monotonic, grace=ATTACH_GRACE):
        self.clock = clock
        self.grace = grace
        self.grace_until = None  # set when the bridge first speaks
        self.outer = outer
        self.viewed = False    # a viewer has sized it (else `outer` is only its creation size)
        self.tui = None
        self.focus = None      # None | "tui" | "app"
        self.app_sizes = []    # outer sizes seen from the desktop app, most recent last
        self.phone = False
        self.phone_since = None
        self.app_expected = False  # the app still has to resize this terminal (expect_app)
        self.assumed = []          # sizes taken for the app's only because it was expected

    def _known(self, size) -> bool:
        return size in (self.tui, HEADLESS) or size in self.app_sizes

    def _app_size(self, size) -> None:
        if size == HEADLESS:
            return
        if size in self.app_sizes:
            self.app_sizes.remove(size)
        self.app_sizes = (self.app_sizes + [size])[-APP_SIZES:]

    def _set_phone(self, phone: bool) -> None:
        if phone and not self.phone:
            self.phone_since = self.clock()
        self.phone = phone

    def on_outer(self, outer) -> None:
        if outer == self.outer:
            return
        self.outer = outer
        self.viewed = True
        if self.focus == "app":
            self._app_size(outer)
            self._set_phone(False)
        elif self.focus == "tui":
            if self.grace_until is not None and self.clock() < self.grace_until:
                self._app_size(outer)
                self._set_phone(False)
                self._caught_up(outer)
            elif self._known(outer):
                if not self.phone:  # else it is the phone leaving, which says nothing of the app
                    self._caught_up(outer)
                self._set_phone(False)
            elif self.app_expected and not self.phone:  # an open phone may resize itself
                self._app_size(outer)
                self.assumed.append(outer)
                self._set_phone(False)
                self._caught_up(outer)
            else:
                self._set_phone(True)
                self.phone_since = self.clock()  # the latest unexplained size, for a late grace

    def _caught_up(self, outer) -> None:
        """The app sized this terminal: it is no longer expected, bar the rest of this catch-up."""
        if not self.app_expected or outer in (self.tui, HEADLESS):
            return
        self.app_expected = False
        self.open_grace(CATCH_UP_GRACE)

    def expect_app(self, expected: bool) -> None:
        """The bridge changed this terminal's Space, so the desktop app will resize it. An app
        whose window is covered pauses and does so only once uncovered, however much later: until
        then the next unexplained size is the app's, not the phone's. False: the app quit."""
        self.app_expected = expected
        if not expected:
            self._forget_assumed()
        elif self._take_back_late_phone():  # the app was quicker than this message
            self.assumed.append(self.outer)
            self._caught_up(self.outer)

    def _forget_assumed(self) -> None:
        self.app_sizes = [s for s in self.app_sizes if s not in self.assumed]
        self.assumed = []

    def open_grace(self, seconds: float) -> None:
        """Size changes in the next `seconds` are the desktop app's (it is launching, or catching
        up), not the phone's; so is a "phone" seen in the LATE_GRACE seconds before."""
        self._take_back_late_phone()
        until = self.clock() + seconds
        self.grace_until = until if self.grace_until is None else max(self.grace_until, until)

    def _take_back_late_phone(self) -> bool:
        if not self.phone or self.clock() - self.phone_since > LATE_GRACE:
            return False
        self._app_size(self.outer)
        self._set_phone(False)
        return True

    def on_view(self, tui=None, focus=None) -> None:
        if self.grace_until is None:
            self.grace_until = self.clock() + self.grace
        if tui is not None:
            self.tui = tui
        if focus in ("tui", "app") and focus != self.focus:
            first = self.focus is None
            if self.focus == "app":
                self.app_expected = False  # it was in front, so it has caught up
            self.focus = focus
            if focus == "app" and not self.phone:
                self._forget_assumed()  # its real size shows now; that may have been the phone's
            self._set_phone(False)
            if first and not self._known(self.outer):
                self._caught_up(self.outer)
            if focus == "app" or (first and not self._known(self.outer)):
                # Whatever viewer sized the terminal before the bridge spoke is taken to be the
                # desktop app (its windows stay attached), not the phone.
                self._app_size(self.outer)
        if self.focus == "tui" and self.phone and self.outer == self.tui:
            self._set_phone(False)

    def target(self):
        if self.tui is None:
            return self.outer
        if self.focus != "tui":  # the app, or not known
            # No viewer left, or (focus not known) none ever sized it: then its outer size is
            # only hc's fallback or its creation size, and nothing else holds the TUI size.
            # (A first viewer exactly the creation size goes unseen: no size change to notice.)
            unviewed = self.outer == HEADLESS or (self.focus is None and not self.viewed)
            return self.tui if unviewed else self.outer
        return self.outer if self.phone else self.tui


def _write_all(fd: int, data: bytes) -> None:
    while data:
        data = data[os.write(fd, data):]


def _winsize(fd: int):
    """(cols, rows) of a terminal."""
    rows, cols, _, _ = struct.unpack(
        "HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0)))
    return cols, rows


def _parse_size(value):
    """{"cols": c, "rows": r} -> (c, r), or None if it isn't a usable size."""
    try:
        cols, rows = int(value["cols"]), int(value["rows"])
    except (TypeError, KeyError, ValueError):
        return None
    return (cols, rows) if cols > 0 and rows > 0 else None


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

    try:
        grace = float(os.environ.get("HERDR_BRIDGE_ATTACH_GRACE", ATTACH_GRACE))
    except ValueError:
        grace = ATTACH_GRACE
    try:
        policy = SizePolicy(_winsize(out_fd), grace=grace)
    except OSError:  # not a terminal (tests): nothing to follow
        policy = SizePolicy(HEADLESS, grace=grace)

    pid, master = pty.fork()
    if pid == 0:
        try:
            # Sized before the attach starts: herdr's attach exits at once ("zero-sized grid",
            # code 1) if it reads its terminal before the parent gets to sizing it.
            cols, rows = policy.target()
            if cols > 0 and rows > 0:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            os.execve(argv_inner[0], argv_inner, env)
        finally:
            os._exit(127)
    applied = []

    def apply_size():
        cols, rows = policy.target()
        if applied and applied[0] == (cols, rows):
            return
        try:
            fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            applied[:] = [(cols, rows)]
        except OSError:
            pass

    def sync_size():
        try:
            policy.on_outer(_winsize(out_fd))
        except OSError:
            pass
        apply_size()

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
    # latest status not yet written; only the latest matters (none at all for a shell pane's mirror)
    pending = osc7501(state, app) if state else b""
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
                        if not isinstance(msg, dict):
                            continue
                        if "state" in msg:
                            new_app = str(msg.get("app", app or ""))
                            pending = osc7501(str(msg["state"]), new_app)
                            app = new_app
                        if "tui_size" in msg or "focus" in msg:
                            policy.on_view(_parse_size(msg.get("tui_size")), msg.get("focus"))
                            apply_size()
                        if "expect_app" in msg:
                            policy.expect_app(bool(msg["expect_app"]))
                        if "grace" in msg:
                            policy.open_grace(min(30.0, max(0.0, float(msg["grace"]))))
                            apply_size()  # it may take back a size taken for the phone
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
    ap.add_argument("--terminal", required=True, help="the pane's herdr terminal id")
    ap.add_argument("--app", default=None, help="the agent; omit with --state for a shell pane")
    ap.add_argument("--state", default=None, help="initial Inbox status; none: announce nothing")
    ap.add_argument("--control", default=None, help="Unix socket path for status updates")
    ap.add_argument("--takeover", action="store_true",
                    help="end the pane's other attach client (herdr allows one)")
    a = ap.parse_args(argv)
    env = dict(os.environ, HERDR_SOCKET_PATH=a.socket)
    attach = [a.herdr, "terminal", "attach", a.terminal] + (["--takeover"] if a.takeover else [])
    code = run(attach, env, a.state, a.app, a.control)
    sys.exit(code if code >= 0 else 128 - code)


if __name__ == "__main__":
    main()
