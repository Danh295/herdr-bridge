"""Unit tests for the startup-hook launcher and the per-session lock (ticket 08)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from herdr_bridge import launch

ROOT = Path(__file__).resolve().parents[1]
HOLDER = ("import sys,time; from pathlib import Path; from herdr_bridge.launch import acquire_lock;"
          "f=acquire_lock(Path(sys.argv[1]), wait=0); print('held' if f else 'busy', flush=True);"
          "time.sleep(30)")


class SessionNames(unittest.TestCase):
    def test_plain_names_are_kept(self):
        self.assertEqual(launch.safe_session("personal"), "personal")

    def test_socket_path_identity_becomes_a_safe_distinct_name(self):
        a = launch.safe_session("/tmp/a/herdr.sock")
        b = launch.safe_session("/tmp/b/herdr.sock")
        self.assertNotIn("/", a)
        self.assertNotEqual(a, b)

    def test_paths_are_per_session_and_per_workspace(self):
        base = Path("/x")
        self.assertEqual(launch.lock_path("s", base), Path("/x/s.lock"))
        self.assertEqual(launch.log_path("s", base), Path("/x/s.log"))
        self.assertEqual(launch.lock_path("s", base, workspace="w_1"), Path("/x/s@w_1.lock"))


class Lock(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="hbl"))
        self.path = self.dir / "s.lock"

    def test_second_taker_is_refused_while_the_first_lives(self):
        first = launch.acquire_lock(self.path, wait=0)
        self.assertIsNotNone(first)
        self.assertIsNone(launch.acquire_lock(self.path, wait=0))
        first.close()
        self.assertIsNotNone(launch.acquire_lock(self.path, wait=0))

    def test_retries_until_the_holder_lets_go(self):
        first = launch.acquire_lock(self.path, wait=0)
        calls = []

        def sleep(_):
            calls.append(1)
            if len(calls) == 3:
                first.close()  # the old bridge finished stopping

        got = launch.acquire_lock(self.path, wait=10, sleep=sleep)
        self.assertIsNotNone(got)
        self.assertEqual(len(calls), 3)

    def test_gives_up_after_the_wait(self):
        held = launch.acquire_lock(self.path, wait=0)
        self.assertIsNotNone(held)
        now = [0.0]

        def sleep(s):
            now[0] += s

        got = launch.acquire_lock(self.path, wait=1.0, poll=0.25, sleep=sleep, clock=lambda: now[0])
        self.assertIsNone(got)

    def test_lock_is_dropped_when_the_holder_is_killed(self):
        p = subprocess.Popen([sys.executable, "-c", HOLDER, str(self.path)], cwd=ROOT,
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.kill)
        self.assertEqual(p.stdout.readline().strip(), "held")
        self.assertIsNone(launch.acquire_lock(self.path, wait=0))
        p.kill()  # SIGKILL: no cleanup code runs
        p.wait()
        self.assertIsNotNone(launch.acquire_lock(self.path, wait=0))


class LockOfAStoppingBridge(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp(prefix="hbl")) / "s.lock"
        self.now = [0.0]

    def acquire(self, on_tick=lambda: None):
        def sleep(s):
            self.now[0] += s
            on_tick()
        return launch.acquire_lock(self.path, wait=10, sleep=sleep, clock=lambda: self.now[0])

    def test_never_gives_up_while_the_holder_is_stopping(self):
        held = launch.acquire_lock(self.path, wait=0)
        launch.mark_stopping(self.path)
        self.assertIsNotNone(self.acquire(lambda: self.now[0] >= 300 and held.close()))
        self.assertGreaterEqual(self.now[0], 300)

    def test_notices_a_stop_that_begins_during_the_wait(self):
        held = launch.acquire_lock(self.path, wait=0)

        def tick():
            if 8 <= self.now[0] < 8.3:
                launch.mark_stopping(self.path)
            if self.now[0] >= 60:
                held.close()
        self.assertIsNotNone(self.acquire(tick))

    def test_a_marker_left_by_an_earlier_bridge_does_not_count(self):
        launch.stopping_path(self.path).write_text("1\n")  # not the holder's pid
        held = launch.acquire_lock(self.path, wait=0)
        launch.stopping_path(self.path).write_text("1\n")
        self.assertIsNone(self.acquire())
        self.assertLess(self.now[0], 11)
        held.close()

    def test_the_lock_file_stays_a_bare_pid(self):  # restart instructions read it
        held = launch.acquire_lock(self.path, wait=0)
        launch.mark_stopping(self.path)
        self.assertEqual(int(self.path.read_text()), os.getpid())
        held.close()

    def test_taking_the_lock_clears_the_marker(self):
        launch.acquire_lock(self.path, wait=0).close()
        launch.mark_stopping(self.path)
        held = launch.acquire_lock(self.path, wait=0)
        self.assertFalse(launch.stopping_path(self.path).exists())
        held.close()


class Launch(unittest.TestCase):
    def test_spawns_detached_bridge_with_session_log_and_returns_zero(self):
        base = Path(tempfile.mkdtemp(prefix="hbl"))
        sock = "/home/u/.config/herdr/sessions/work/herdr.sock"
        with mock.patch.object(launch.subprocess, "Popen") as popen:
            popen.return_value.pid = 4242
            self.assertEqual(launch.launch(sock, extra=["--workspace", "w1"], base=base), 0)
        argv = popen.call_args.args[0]
        self.assertEqual(argv[1:3], ["-m", "herdr_bridge"])
        self.assertEqual(argv[argv.index("--socket") + 1], sock)
        self.assertEqual(argv[argv.index("--log") + 1], str(base / "work.log"))
        self.assertEqual(argv[-2:], ["--workspace", "w1"])
        kw = popen.call_args.kwargs
        self.assertTrue(kw["start_new_session"])
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(kw["env"]["HERDR_PLUGIN_STATE_DIR"], str(base))
        self.assertTrue((base / "work.log").exists())

    def test_creates_the_state_dir(self):
        base = Path(tempfile.mkdtemp(prefix="hbl")) / "nested" / "state"
        with mock.patch.object(launch.subprocess, "Popen"):
            launch.launch("/x/herdr.sock", base=base)
        self.assertTrue(base.is_dir())


if __name__ == "__main__":
    unittest.main()
