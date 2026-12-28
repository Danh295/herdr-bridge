"""Opt-in: the startup hook and the per-session lock against a real herdr and hc
(HERDR_BRIDGE_LIVE_TESTS=1). The hook always runs with `--workspace <throwaway>` (so the real
agents are never mirrored) and a temp HERDR_PLUGIN_STATE_DIR. Everything made is `test-*`."""
import os
import re
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import session_name
from herdr_bridge.launch import lock_path, log_path
from tests.live.harness import ThrowawayWorkspace, live_only
from tests.live.viewer import wait_until

ROOT = str(Path(__file__).resolve().parents[2])


def pids_for(marker: str) -> list:
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    return [int(l.split()[0]) for l in out.splitlines()
            if "-m herdr_bridge " in l and marker in l]


@live_only
class LaunchLive(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="hbk"))
        self.ws = ThrowawayWorkspace(self, agent="claude", status="idle")
        self.socket = self.ws.herdr.socket_path
        self.session = session_name(self.socket)
        self.core = HcConnect(self.socket)
        self.addCleanup(self.core.close)
        self.addCleanup(self.kill_bridges)

    def kill_bridges(self):
        for pid in pids_for(str(self.state)):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        wait_until(lambda: not pids_for(str(self.state)), 15)
        for pid in pids_for(str(self.state)):
            os.kill(pid, signal.SIGKILL)

    def hook(self):
        env = dict(os.environ, HERDR_SOCKET_PATH=self.socket, HERDR_PLUGIN_STATE_DIR=str(self.state))
        return subprocess.run([sys.executable, "-m", "herdr_bridge.launch",
                               "--workspace", self.ws.workspace_id],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)

    def mirrors(self):
        return self.core.list_mirrors({"source": "herdr-tui", "herdr_pane": self.ws.pane_id},
                                      include_finished=False)

    def log(self):
        p = log_path(self.session, self.state)
        return p.read_text() if p.exists() else ""

    def test_hook_twice_leaves_one_bridge_and_one_mirror(self):
        self.assertEqual(self.hook().returncode, 0)
        self.assertTrue(wait_until(lambda: len(self.mirrors()) == 1, 15), self.log())
        second = self.hook()
        self.assertEqual(second.returncode, 0, "the hook exits at once")
        # the second bridge retries the lock for a while, then gives up quietly
        self.assertTrue(wait_until(lambda: "another bridge holds the lock" in self.log(), 20),
                        self.log())
        self.assertTrue(wait_until(lambda: len(pids_for(str(self.state))) == 1, 5),
                        pids_for(str(self.state)))
        self.assertEqual(len(self.mirrors()), 1)
        pid = int(lock_path(self.session, self.state, self.ws.workspace_id).read_text())
        self.assertEqual(pids_for(str(self.state)), [pid])

    def own_mirror(self):
        """The address of the mirror the test bridge logged making (the real plugin bridge may
        also have mirrored the throwaway pane)."""
        found = re.search(r"\((t\w+)\) for pane", self.log())
        return found.group(1) if found else None

    def test_a_killed_bridge_frees_the_lock_and_the_next_one_adopts(self):
        self.hook()
        self.assertTrue(wait_until(self.own_mirror, 15), self.log())
        first = self.own_mirror()
        (pid,) = pids_for(str(self.state))
        os.kill(pid, signal.SIGKILL)  # no cleanup runs; the OS drops the lock
        self.assertTrue(wait_until(lambda: not pids_for(str(self.state)), 5))
        self.hook()
        self.assertTrue(wait_until(lambda: "adopted mirror" in self.log(), 15), self.log())
        self.assertEqual([m["address"] for m in self.mirrors()], [first])
        self.assertEqual(len(pids_for(str(self.state))), 1)

    def test_a_second_hook_waits_out_a_bridge_that_is_stopping(self):
        self.hook()
        self.assertTrue(wait_until(lambda: len(self.mirrors()) == 1, 15), self.log())
        (old,) = pids_for(str(self.state))
        os.kill(old, signal.SIGTERM)  # clean stop in progress
        self.hook()  # the new bridge retries the lock instead of giving up
        self.assertTrue(wait_until(lambda: len(pids_for(str(self.state))) == 1
                                   and pids_for(str(self.state)) != [old], 20))
        self.assertTrue(wait_until(lambda: len(self.mirrors()) == 1, 15), self.log())
        self.assertNotIn("another bridge holds the lock", self.log())


if __name__ == "__main__":
    unittest.main()
