"""Opt-in: a mirror killed from outside stays dismissed until blocked/done, and the real agent is
untouched (HERDR_BRIDGE_LIVE_TESTS=1). Everything made here is `test-bridge-*` and cleaned up."""
import os
import re
import tempfile
import threading
import unittest
from unittest import mock

from herdr_bridge.bridge import Bridge
from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import HerdrSocket
from tests.live.harness import ThrowawayWorkspace, live_only
from tests.live.viewer import wait_until


@live_only
class DismissedMirrorLive(unittest.TestCase):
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
        self.first = self.bridge.mirrors[self.ws.pane_id]

    def _cleanup(self):
        self.ws.close()  # the bridge removes its mirrors when the pane goes
        wait_until(lambda: not self.bridge.mirrors, 8)
        for addr in set(self.bridge.mirrors.values()) | {self.first, getattr(self, "second", None)}:
            if addr:
                try:
                    self.core.remove_mirror(addr)
                except Exception:
                    pass

    def ticks(self):
        return len(re.findall(r"tick ", self.ws.read()))

    def test_killed_mirror_stays_gone_until_blocked_and_the_agent_keeps_running(self):
        before = self.ws.read().rsplit("tick ", 1)[-1]
        self.core.call("terminal.kill", {"terminal": self.first})  # as if from the phone app

        self.assertTrue(wait_until(lambda: self.ws.pane_id not in self.bridge.mirrors, 5))
        self.assertTrue(wait_until(lambda: self.ws.pane_id in self.bridge.dismissed, 2))
        self.assertTrue(wait_until(  # the finished terminal is cleaned up
            lambda: self.first not in [t["address"] for t in
                                       self.core.list_mirrors({"herdr_pane": self.ws.pane_id})], 5))

        # the real agent keeps ticking
        self.assertTrue(wait_until(lambda: self.ws.read().rsplit("tick ", 1)[-1] != before, 8))

        # working/unknown (idle) chatter does not revive it (herdr would turn working->idle into done)
        self.ws.report("working")
        self.ws.report("unknown")
        self.assertFalse(wait_until(lambda: self.ws.pane_id in self.bridge.mirrors, 4))

        self.ws.report("blocked")
        self.assertTrue(wait_until(lambda: self.ws.pane_id in self.bridge.mirrors, 10))
        self.second = self.bridge.mirrors[self.ws.pane_id]
        self.assertNotEqual(self.second, self.first)
        self.assertTrue(wait_until(
            lambda: (self.core.get(self.second).get("status") or {}).get("state") == "blocked", 5))
        self.assertNotIn(self.ws.pane_id, self.bridge.dismissed)

    def test_closing_the_pane_while_dismissed_leaves_nothing_behind(self):
        self.core.call("terminal.kill", {"terminal": self.first})
        self.assertTrue(wait_until(lambda: self.ws.pane_id in self.bridge.dismissed, 5))

        self.ws.close()

        self.assertTrue(wait_until(lambda: self.ws.pane_id not in self.bridge.dismissed, 8))
        self.assertEqual(self.core.list_mirrors({"herdr_pane": self.ws.pane_id}), [])


if __name__ == "__main__":
    unittest.main()
