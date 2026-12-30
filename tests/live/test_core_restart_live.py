"""Opt-in (HERDR_BRIDGE_LIVE_TESTS=1): a running --workspace test bridge survives losing
herdr-core (ticket 08). The bridge and this test talk to a throwaway hc session
(HC_SESSION=test-hb-<id>, its own herdr-core, stopped at cleanup), never the user's: losing
herdr-core is simulated by ending the test bridge's own `hc connect` children, or by restarting
that throwaway herdr-core for real."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from herdr_bridge.core_adapter import HcConnect, find_tool
from tests.live.harness import ThrowawayWorkspace, live_only, short_id
from tests.live.viewer import wait_until

ROOT = str(Path(__file__).resolve().parents[2])


def children(pid) -> list:
    """(pid, command) of the process's direct children."""
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,command="], capture_output=True,
                         text=True).stdout
    found = []
    for line in out.splitlines():
        p, pp, cmd = line.strip().split(None, 2)
        if int(pp) == pid:
            found.append((int(p), cmd))
    return found


@live_only
class BridgeSurvivesHerdrCoreLive(unittest.TestCase):
    def setUp(self):
        self.hc_session = f"test-hb-{short_id()}"
        self.hc = find_tool("hc", "~/.local/bin/hc")
        env = mock.patch.dict(os.environ, {"HC_SESSION": self.hc_session})
        env.start()
        self.addCleanup(env.stop)
        # herdr-core keeps a state dir per session after it stops
        self.addCleanup(shutil.rmtree, Path.home() / ".local/state/herdr-core" / self.hc_session,
                        ignore_errors=True)
        self.addCleanup(lambda: subprocess.run([self.hc, "server", "stop"], capture_output=True))
        self.state = tempfile.mkdtemp(prefix="hb")
        self.log = os.path.join(self.state, "bridge.log")
        self.ws = ThrowawayWorkspace(self, agent="claude", status="idle")
        self.core = HcConnect(self.ws.herdr.socket_path)
        self.addCleanup(lambda: self.core.close())
        self.bridge = subprocess.Popen(
            [sys.executable, "-m", "herdr_bridge", "--socket", self.ws.herdr.socket_path,
             "--workspace", self.ws.workspace_id, "--log", self.log],
            env=dict(os.environ, HERDR_PLUGIN_STATE_DIR=self.state, PYTHONPATH=ROOT), cwd=ROOT)
        self.addCleanup(self.stop_bridge)
        self.assertTrue(wait_until(lambda: len(self.live_mirrors(self.ws.pane_id)) == 1, 20),
                        self.logged())
        [self.address] = self.live_mirrors(self.ws.pane_id)

    def stop_bridge(self):
        if self.bridge.poll() is None:
            self.bridge.terminate()
            self.bridge.wait(15)

    def logged(self) -> str:
        try:
            return Path(self.log).read_text()
        except OSError:
            return ""

    def live_mirrors(self, pane_id) -> list:
        try:
            return [m["address"] for m in self.core.list_mirrors(
                {"source": "herdr-tui", "herdr_pane": pane_id}, include_finished=False)]
        except Exception:  # this test's own connection is lost too when herdr-core restarts
            self.core.reconnect()
            return []

    def recovers(self, lose):
        """Lose herdr-core with `lose()`; the bridge is back within a few seconds, with the same
        mirror, and new panes and dismissals work again."""
        before = self.logged().count("herdr-core is back")
        lost_at = time.monotonic()
        lose()
        self.assertTrue(wait_until(lambda: self.logged().count("herdr-core is back") > before, 15),
                        self.logged())
        took = time.monotonic() - lost_at
        print(f"\n  back after {took:.1f}s", file=sys.stderr)
        self.assertLess(took, 8)
        self.assertEqual(self.bridge.poll(), None)
        self.assertTrue(wait_until(lambda: self.live_mirrors(self.ws.pane_id) == [self.address], 10),
                        self.live_mirrors(self.ws.pane_id))

        # a pane opened afterwards is mirrored
        r = self.ws.herdr("pane", "split", self.ws.pane_id, "--direction", "right", "--no-focus")
        new = r["pane"]["pane_id"]
        self.assertTrue(wait_until(lambda: len(self.live_mirrors(new)) == 1, 15), self.logged())
        # a mirror closed from an app is noticed (dismissed, not left behind)
        self.core.call("terminal.kill", {"terminal": self.address})
        self.assertTrue(wait_until(lambda: f"mirror {self.address} of pane" in self.logged()
                                   and "dismissed" in self.logged(), 10), self.logged())
        self.assertTrue(wait_until(lambda: not self.live_mirrors(self.ws.pane_id), 5))

    def test_recovers_when_its_hc_connect_children_end(self):
        conns = [p for p, cmd in children(self.bridge.pid) if cmd.endswith("hc connect")]
        self.assertEqual(len(conns), 2, children(self.bridge.pid))

        def lose():
            for pid in conns:
                os.kill(pid, signal.SIGTERM)
        self.recovers(lose)

    def test_recovers_when_its_herdr_core_restarts(self):
        def lose():
            subprocess.run([self.hc, "server", "restart"], check=True, capture_output=True)
        self.recovers(lose)


if __name__ == "__main__":
    unittest.main()
