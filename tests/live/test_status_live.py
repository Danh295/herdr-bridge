"""Opt-in: the bridge keeps a mirror's Inbox status in step with a throwaway pane's agent status
(HERDR_BRIDGE_LIVE_TESTS=1). Everything made here is `test-bridge-*` and is cleaned up."""
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from herdr_bridge.bridge import Bridge
from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import HerdrSocket
from tests.live.harness import ThrowawayWorkspace, live_only
from tests.live.viewer import wait_until

WITHIN = 2.0  # the ticket's budget: the mirror follows within ~2 seconds


@live_only
class MirrorStatusFollowsTheAgent(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": tempfile.mkdtemp(prefix="hb")})
        env.start()
        self.addCleanup(env.stop)
        self.ws = ThrowawayWorkspace(self, agent="claude", status="idle")
        self.core = HcConnect(self.ws.herdr.socket_path)
        self.addCleanup(self.core.close)
        self.bridge = Bridge(HerdrSocket(self.ws.herdr.socket_path, workspace_id=self.ws.workspace_id),
                             self.core)
        threading.Thread(target=self.bridge.run, daemon=True).start()
        self.addCleanup(self._cleanup)
        self.assertTrue(wait_until(lambda: self.ws.pane_id in self.bridge.mirrors, 15))
        self.addr = self.bridge.mirrors[self.ws.pane_id]
        self.assertTrue(wait_until(lambda: self.status() == "idle", 10), self.status())

    def _cleanup(self):
        self.ws.close()  # the bridge removes its mirrors when the panes go
        wait_until(lambda: not self.bridge.mirrors, 8)
        for addr in list(self.bridge.mirrors.values()) + [self.addr]:
            try:
                self.core.remove_mirror(addr)
            except Exception:
                pass

    def status(self):
        return (self.core.get(self.addr).get("status") or {}).get("state")

    def flip_and_time(self, report, expect):
        start = time.time()
        self.ws.report(report)
        self.assertTrue(wait_until(lambda: self.status() == expect, WITHIN, 0.05),
                        f"{report}: mirror shows {self.status()!r}, wanted {expect!r}")
        return time.time() - start

    def test_report_agent_changes_the_mirrors_status_within_two_seconds(self):
        latencies = [self.flip_and_time("working", "working"),
                     self.flip_and_time("blocked", "blocked")]
        # idle after an unseen working becomes done in herdr; the mirror must show what herdr shows
        self.flip_and_time("working", "working")
        self.ws.report("idle")
        want = None

        def follows():
            nonlocal want
            want = self.ws.herdr_status()
            return want in ("done", "idle") and self.status() == want
        self.assertTrue(wait_until(follows, WITHIN, 0.05), f"herdr {want!r}, mirror {self.status()!r}")
        print(f"status latencies (s): {[round(x, 2) for x in latencies]}")

    def test_unknown_shows_as_idle(self):
        self.flip_and_time("working", "working")
        self.flip_and_time("unknown", "idle")

    def test_a_pane_created_after_the_bridge_started_is_tracked_and_closing_it_stops_updates(self):
        from tests.live.harness import FAKE_AGENT
        pane_id = self.ws.herdr("pane", "split", self.ws.pane_id, "--direction", "right")["pane"]["pane_id"]
        self.ws.herdr("pane", "run", pane_id, FAKE_AGENT)
        self.ws.herdr("pane", "report-agent", "--source", "herdr-bridge-test", "--agent", "claude",
                      "--state", "idle", pane_id)
        self.assertTrue(wait_until(lambda: pane_id in self.bridge.mirrors, 15))
        addr = self.bridge.mirrors[pane_id]
        self.ws.herdr("pane", "report-agent", "--source", "herdr-bridge-test", "--agent", "claude",
                      "--state", "working", pane_id)
        self.assertTrue(wait_until(
            lambda: (self.core.get(addr).get("status") or {}).get("state") == "working", WITHIN, 0.05))

        self.ws.herdr("pane", "close", pane_id)
        self.assertTrue(wait_until(lambda: pane_id not in self.bridge.mirrors, 10))
        self.assertTrue(wait_until(lambda: pane_id not in self.bridge.herdr._status_subs, 3))


if __name__ == "__main__":
    unittest.main()
