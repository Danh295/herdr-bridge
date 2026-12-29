"""Mirror program tests: the escape tracker, and the whole program run in a local pty with a fake
`herdr` executable standing in for `herdr terminal attach` (no real herdr needed)."""
import fcntl
import os
import pty
import select
import shutil
import signal
import stat
import struct
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

from herdr_bridge.control import control_path, send_message, send_status, view_message
from herdr_bridge.mirror import EscapeTracker, osc7501

MIRROR = str(Path(__file__).resolve().parent.parent / "herdr_bridge" / "mirror.py")

# Stands in for `herdr terminal attach <id>`: reports its size at start and on every resize,
# echoes input lines, and (on request) writes an escape sequence in two halves with a pause.
FAKE_HERDR = r"""#!/bin/bash
echo "args=$*"
echo "sock=$HERDR_SOCKET_PATH"
echo "size=$(stty size)"
trap 'echo "size=$(stty size)"' WINCH
while :; do
  if read -r -t 1 line; then
    case "$line" in
      quit) exit 3 ;;
      split) printf '\033]0;ti'; sleep 0.6; printf 'tle\a|\033[1;3'; sleep 0.6; printf '1mX\033[0m\n' ;;
      *) echo "got: $line" ;;
    esac
  fi
done
"""


# Like the real `herdr terminal attach`, on a hangup it writes screen-restoring output and can't exit
# until that is read (or its terminal is gone).
LINGERING_HERDR = f"""#!{sys.executable}
import os, signal, time
def hangup(*_):
    try:
        while True:
            os.write(1, b"x" * 65536)
            hangup.n -= 1
            if not hangup.n: break
    finally:
        os._exit(0)
hangup.n = 16
signal.signal(signal.SIGHUP, hangup)
print("size=ready", flush=True)
while True: time.sleep(60)
"""

# Ignores the hangup altogether.
STUBBORN_HERDR = f"""#!{sys.executable}
import signal, time
signal.signal(signal.SIGHUP, signal.SIG_IGN)
print("size=ready", flush=True)
while True: time.sleep(60)
"""

# Runs the mirror program with its control-socket bind (done before its first resize) slowed
# down, as a busy machine can: the inner attach must not see a size-less terminal meanwhile.
SLOW_START = """
import sys, time
import herdr_bridge.mirror as m
bind = m._bind_control
m._bind_control = lambda path: (time.sleep(0.5), bind(path))[1]
m.main(sys.argv[1:])
"""
REPO = str(Path(__file__).resolve().parent.parent)

HC_KILL_ESCALATES = 1.0  # seconds from hc's hangup to its SIGKILL


class EscapeTrackerTest(unittest.TestCase):
    def boundary_after(self, data: bytes) -> bool:
        t = EscapeTracker()
        t.feed(data)
        return t.at_boundary

    def test_plain_text_and_complete_sequences_are_boundaries(self):
        self.assertTrue(self.boundary_after(b"hello \033[1;31mred\033[0m\r\n"))
        self.assertTrue(self.boundary_after(b"\033]0;title\007"))
        self.assertTrue(self.boundary_after(b"\033]0;title\033\\"))
        self.assertTrue(self.boundary_after(b"\033(B\033=\033>"))
        self.assertTrue(self.boundary_after("héllo ✓ \U0001F600".encode()))

    def test_partial_sequences_are_not_boundaries(self):
        for partial in (b"\033", b"\033[", b"\033[1;3", b"\033]0;ti", b"\033]0;title\033",
                        b"\033P1$r", b"\033(", "✓".encode()[:2], "\U0001F600".encode()[:3]):
            self.assertFalse(self.boundary_after(partial), partial)

    def test_split_feeds_match_one_feed(self):
        data = b"a\033[1;31m\033]0;t\007\xe2\x9c\x93z\033P1\033\\"
        for cut in range(len(data) + 1):
            t = EscapeTracker()
            t.feed(data[:cut])
            t.feed(data[cut:])
            self.assertTrue(t.at_boundary, cut)

    def test_escape_inside_a_string_restarts_a_sequence(self):
        self.assertFalse(self.boundary_after(b"\033]0;ti\033["))  # OSC cut off by a new CSI
        self.assertTrue(self.boundary_after(b"\033]0;ti\033[0m"))

    def test_malformed_utf8_recovers(self):
        self.assertTrue(self.boundary_after(b"\xe2\x9cA"))


class MirrorProcess:
    """The mirror program running in a pty of a given size, driven like the hc terminal would."""

    def __init__(self, test, cols=100, rows=30, control=None, terminal="t1", state="blocked",
                 herdr=None, env=None, takeover=False, slow_start=False):
        self.dir = tempfile.mkdtemp(prefix="mir")
        test.addCleanup(shutil.rmtree, self.dir, True)
        self.herdr = herdr or self._fake_herdr()
        program = ["-c", SLOW_START] if slow_start else [MIRROR]
        args = [sys.executable, *program, "--herdr", self.herdr, "--socket", "/sock/for/test",
                "--terminal", terminal]
        if state is not None:  # None: a shell pane's mirror, with no app and no status
            args += ["--app", "claude", "--state", state]
        if control:
            args += ["--control", control]
        if takeover:
            args += ["--takeover"]
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:  # sized from the start, as hc's terminal is
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                os.execve(sys.executable, args, dict(os.environ, PYTHONPATH=REPO, **(env or {})))
            finally:
                os._exit(127)
        self.resize(cols, rows)
        self.out = b""
        self.status = None
        test.addCleanup(self.kill)

    def _fake_herdr(self):
        path = os.path.join(self.dir, "herdr")
        Path(path).write_text(FAKE_HERDR)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def resize(self, cols, rows):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def send(self, text: str):
        os.write(self.fd, text.encode())

    def pump(self, until=None, timeout=5.0) -> bool:
        """Read output until `until(out)` is true, EOF, or timeout. True if `until` held."""
        end = time.time() + timeout
        while time.time() < end:
            if until and until(self.out):
                return True
            r, _, _ = select.select([self.fd], [], [], 0.1)
            if r:
                try:
                    chunk = os.read(self.fd, 65536)
                except OSError:
                    return bool(until and until(self.out))
                if not chunk:
                    return bool(until and until(self.out))
                self.out += chunk
        return bool(until and until(self.out))

    def wait_exit(self, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            self.pump(timeout=0.1)
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.pid = None
                return os.waitstatus_to_exitcode(status)
        return None

    def kill(self):
        if self.pid:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            self.pid = None
        try:
            os.close(self.fd)
        except OSError:
            pass


class MirrorProgram(unittest.TestCase):
    def sock(self):
        d = tempfile.mkdtemp(prefix="ctl")
        self.addCleanup(shutil.rmtree, d, True)
        return os.path.join(d, "m.sock")

    def test_announces_status_then_runs_herdr_agent_attach_for_the_session(self):
        m = MirrorProcess(self)
        self.assertTrue(m.pump(lambda o: b"size=" in o))
        self.assertTrue(m.out.startswith(osc7501("blocked", "claude")))
        self.assertIn(b"args=terminal attach t1", m.out)
        self.assertIn(b"sock=/sock/for/test", m.out)

    def test_a_shell_mirror_announces_no_status(self):
        m = MirrorProcess(self, state=None)
        self.assertTrue(m.pump(lambda o: b"size=" in o))
        self.assertNotIn(b"\033]7501", m.out)
        self.assertIn(b"args=terminal attach t1", m.out)

    def test_takeover_is_passed_after_the_terminal_id(self):
        m = MirrorProcess(self, takeover=True)
        self.assertTrue(m.pump(lambda o: b"size=" in o))
        self.assertIn(b"args=terminal attach t1 --takeover", m.out)

    def test_inner_pty_starts_at_the_outer_size_and_follows_resizes(self):
        m = MirrorProcess(self, cols=91, rows=27)
        self.assertTrue(m.pump(lambda o: b"size=27 91" in o))
        m.resize(120, 40)
        self.assertTrue(m.pump(lambda o: b"size=40 120" in o))
        m.resize(70, 20)
        self.assertTrue(m.pump(lambda o: b"size=20 70" in o))

    def test_the_inner_attach_never_sees_a_size_less_terminal_however_slow_the_mirror_starts(self):
        # herdr's attach exits at once (code 1, "zero-sized grid") on a 0x0 terminal
        m = MirrorProcess(self, cols=91, rows=27, control=self.sock(), slow_start=True)
        self.assertTrue(m.pump(lambda o: b"size=" in o))
        first = m.out.split(b"size=", 1)[1].split(b"\r", 1)[0]
        self.assertEqual(first, b"27 91")

    def test_input_reaches_the_inner_program(self):
        m = MirrorProcess(self)
        m.pump(lambda o: b"size=" in o)
        m.send("hello there\n")
        self.assertTrue(m.pump(lambda o: b"got: hello there" in o))

    def test_exits_with_the_inner_program(self):
        m = MirrorProcess(self)
        m.pump(lambda o: b"size=" in o)
        m.send("quit\n")
        self.assertEqual(m.wait_exit(), 3)

    def test_control_channel_status_is_announced(self):
        path = self.sock()
        m = MirrorProcess(self, control=path)
        m.pump(lambda o: b"size=" in o)
        send_status(path, "done", "claude")
        self.assertTrue(m.pump(lambda o: osc7501("done", "claude") in o))

    def test_status_never_lands_inside_an_agent_escape_sequence(self):
        path = self.sock()
        m = MirrorProcess(self, control=path)
        m.pump(lambda o: b"size=" in o)
        m.send("split\n")
        m.pump(lambda o: b"\033]0;ti" in o)  # the OSC title is now half written
        send_status(path, "working", "claude")
        send_status(path, "done", "claude")  # only the latest should be announced
        self.assertTrue(m.pump(lambda o: osc7501("done", "claude") in o))
        self.assertTrue(m.pump(lambda o: b"\033[0m\r\n" in o))
        agent = b"\033]0;title\a|\033[1;31mX\033[0m"
        stripped = m.out.replace(osc7501("done", "claude"), b"")
        self.assertIn(agent, stripped)  # the agent's bytes arrived intact
        self.assertEqual(m.out.count(osc7501("done", "claude")), 1)
        self.assertNotIn(osc7501("working", "claude"), m.out)
        # and the status sits between agent chunks, not inside a sequence
        pos = m.out.index(osc7501("done", "claude"))
        tracker = EscapeTracker()
        tracker.feed(m.out[:pos].replace(osc7501("blocked", "claude"), b""))
        self.assertTrue(tracker.at_boundary)

    def test_a_second_mirror_does_not_steal_a_live_control_channel(self):
        path = self.sock()
        first = MirrorProcess(self, control=path)
        first.pump(lambda o: b"size=" in o)
        second = MirrorProcess(self, control=path)
        second.pump(lambda o: b"size=" in o)
        send_status(path, "done", "claude")
        self.assertTrue(first.pump(lambda o: osc7501("done", "claude") in o))
        self.assertNotIn(osc7501("done", "claude"), second.out)

    def test_junk_on_the_control_channel_is_ignored(self):
        import socket
        path = self.sock()
        m = MirrorProcess(self, control=path)
        m.pump(lambda o: b"size=" in o)
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(path)
            s.sendall(b"not json\n[1,2]\n{\"nostate\":1}\n")
        send_status(path, "idle", "claude")
        self.assertTrue(m.pump(lambda o: osc7501("idle", "claude") in o))

    def test_tui_focus_pins_the_agent_to_the_tui_size(self):
        path = self.sock()
        m = MirrorProcess(self, cols=104, rows=13, control=path)  # the desktop app's size
        self.assertTrue(m.pump(lambda o: b"size=13 104" in o))
        send_message(path, view_message((121, 22), "tui"))
        self.assertTrue(m.pump(lambda o: b"size=22 121" in o))
        send_message(path, view_message(focus="app"))
        self.assertTrue(m.pump(lambda o: o.endswith(b"size=13 104\r\n")))
        send_message(path, view_message(focus="tui"))
        self.assertTrue(m.pump(lambda o: o.endswith(b"size=22 121\r\n")))

    def test_an_unexplained_resize_while_the_tui_is_in_front_is_followed(self):
        path = self.sock()
        m = MirrorProcess(self, cols=104, rows=13, control=path,
                          env={"HERDR_BRIDGE_ATTACH_GRACE": "0.3"})
        m.pump(lambda o: b"size=13 104" in o)
        send_message(path, view_message((121, 22), "tui"))
        self.assertTrue(m.pump(lambda o: b"size=22 121" in o))
        time.sleep(0.5)  # past the attach grace
        m.resize(45, 60)  # the phone attaches
        self.assertTrue(m.pump(lambda o: b"size=60 45" in o))
        m.resize(104, 13)  # it leaves: back to the desktop app's viewer
        self.assertTrue(m.pump(lambda o: o.endswith(b"size=22 121\r\n")))

    def test_a_grace_message_makes_the_next_resize_the_desktop_apps(self):
        path = self.sock()
        m = MirrorProcess(self, cols=104, rows=13, control=path,
                          env={"HERDR_BRIDGE_ATTACH_GRACE": "0.3"})
        m.pump(lambda o: b"size=13 104" in o)
        send_message(path, view_message((121, 22), "tui"))
        self.assertTrue(m.pump(lambda o: b"size=22 121" in o))
        time.sleep(0.5)
        send_message(path, {"grace": 3})
        time.sleep(0.2)
        m.resize(60, 15)  # the app re-lays out
        self.assertFalse(m.pump(lambda o: b"size=15 60" in o, timeout=1.5))

    def test_a_mirror_told_to_expect_the_app_takes_a_late_resize_for_it(self):
        path = self.sock()
        m = MirrorProcess(self, cols=104, rows=13, control=path,
                          env={"HERDR_BRIDGE_ATTACH_GRACE": "0.3"})
        m.pump(lambda o: b"size=13 104" in o)
        send_message(path, view_message((121, 22), "tui"))
        self.assertTrue(m.pump(lambda o: b"size=22 121" in o))
        send_message(path, {"expect_app": True})
        time.sleep(0.5)  # past the attach grace
        m.resize(60, 15)  # the covered app catches up
        self.assertFalse(m.pump(lambda o: b"size=15 60" in o, timeout=1.5))

    def test_a_late_grace_gives_the_agent_back_the_tui_size(self):
        path = self.sock()
        m = MirrorProcess(self, cols=104, rows=13, control=path,
                          env={"HERDR_BRIDGE_ATTACH_GRACE": "0.3"})
        m.pump(lambda o: b"size=13 104" in o)
        send_message(path, view_message((121, 22), "tui"))
        self.assertTrue(m.pump(lambda o: b"size=22 121" in o))
        time.sleep(0.5)
        m.resize(60, 15)  # the desktop app launching, before the bridge noticed
        self.assertTrue(m.pump(lambda o: b"size=15 60" in o))  # taken for the phone
        mark = len(m.out)
        send_message(path, {"grace": 8})  # the bridge noticed the launch
        self.assertTrue(m.pump(lambda o: b"size=22 121" in o[mark:]))

    def test_status_still_works_alongside_view_messages(self):
        path = self.sock()
        m = MirrorProcess(self, control=path)
        m.pump(lambda o: b"size=" in o)
        send_message(path, {"state": "done", "app": "claude", "focus": "tui"})
        self.assertTrue(m.pump(lambda o: osc7501("done", "claude") in o))

    def test_control_socket_is_removed_on_exit(self):
        path = self.sock()
        m = MirrorProcess(self, control=path)
        m.pump(lambda o: b"size=" in o)
        self.assertTrue(os.path.exists(path))
        m.send("quit\n")
        m.wait_exit()
        self.assertFalse(os.path.exists(path))

    def test_sigterm_stops_the_mirror_and_inner_program(self):
        m = MirrorProcess(self)
        m.pump(lambda o: b"size=" in o)
        os.kill(m.pid, signal.SIGTERM)
        self.assertIsNotNone(m.wait_exit())


class PromptHangup(unittest.TestCase):
    """hc ends a terminal with a hangup and SIGKILLs it a second later. A mirror that is not gone
    by then costs every removal that second and can't clean up its control socket."""

    def check(self, program):
        d = tempfile.mkdtemp(prefix="hup")
        self.addCleanup(shutil.rmtree, d, True)
        herdr, ctl = os.path.join(d, "herdr"), os.path.join(d, "m.sock")
        Path(herdr).write_text(program)
        os.chmod(herdr, 0o755)
        m = MirrorProcess(self, herdr=herdr, control=ctl)
        self.assertTrue(m.pump(lambda o: b"size=ready" in o))
        start = time.monotonic()
        os.kill(m.pid, signal.SIGHUP)
        self.assertIsNotNone(m.wait_exit())
        self.assertLess(time.monotonic() - start, HC_KILL_ESCALATES * 0.8)
        self.assertFalse(os.path.exists(ctl))

    def test_when_the_attach_needs_its_output_read_to_exit(self):
        self.check(LINGERING_HERDR)

    def test_when_the_attach_ignores_the_hangup(self):
        self.check(STUBBORN_HERDR)


class ControlPath(unittest.TestCase):
    def test_path_is_stable_short_and_per_pane(self):
        base = Path("/tmp/state")
        a = control_path("/s/herdr.sock", "w1:p1", base)
        self.assertEqual(a, control_path("/s/herdr.sock", "w1:p1", base))
        self.assertNotEqual(a, control_path("/s/herdr.sock", "w1:p2", base))
        self.assertNotEqual(a, control_path("/t/herdr.sock", "w1:p1", base))
        self.assertTrue(a.startswith("/tmp/state/mirrors/") and a.endswith(".sock"))

    def test_state_dir_prefers_the_plugin_env(self):
        from herdr_bridge.control import state_dir
        old = os.environ.get("HERDR_PLUGIN_STATE_DIR")
        os.environ["HERDR_PLUGIN_STATE_DIR"] = "/x/y"
        try:
            self.assertEqual(state_dir(), Path("/x/y"))
        finally:
            if old is None:
                del os.environ["HERDR_PLUGIN_STATE_DIR"]
            else:
                os.environ["HERDR_PLUGIN_STATE_DIR"] = old


class MirrorCommandLine(unittest.TestCase):
    """The hc terminal the core adapter starts runs the mirror program with these arguments."""

    def argv(self, **spec):
        from herdr_bridge.core_adapter import HcConnect
        from herdr_bridge.ports import MirrorSpec, Size
        core = HcConnect.__new__(HcConnect)  # no hc process: only the terminal.run call is seen
        core.herdr, core.herdr_socket, calls = "/bin/herdr", "/sock", []
        core.call = lambda method, params: calls.append(params) or {"address": "t1"}
        core.create_mirror(MirrorSpec("n", {}, Size(80, 24), "w1:p1", terminal_id="9", **spec))
        return calls[0]["argv"]

    def test_an_agent_mirror_gets_its_app_and_state(self):
        argv = self.argv(app="claude", state="blocked")
        self.assertEqual(argv[argv.index("--app"):argv.index("--app") + 4],
                         ["--app", "claude", "--state", "blocked"])

    def test_a_shell_mirror_gets_neither(self):
        argv = self.argv(app=None, state=None)
        self.assertNotIn("--app", argv)
        self.assertNotIn("--state", argv)


if __name__ == "__main__":
    unittest.main()
