"""Opt-in: anchors against a real herdr, hc and a throwaway fake agent (HERDR_BRIDGE_LIVE_TESTS=1).

The fake agent's own `stty size` (read back from its pane) is the ground truth for sizes.
Everything made here is `test-*` / `test-bridge-*` and is cleaned up, even on failure.
"""
import os
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from herdr_bridge.bridge import Bridge
from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import HerdrSocket
from herdr_bridge.ports import MirrorSpec, Size
from tests.live.harness import ThrowawayWorkspace, live_only, remove_terminal_later, short_id
from tests.live.viewer import SizedViewer, wait_until

WAIT = 14  # the fake agent prints its size every 2s


def agent_size_is(ws, cols, rows):
    return lambda: ws.reported_size() == (cols, rows)


class LiveCase(unittest.TestCase):
    def setUp(self):
        state = tempfile.mkdtemp(prefix="hb")
        env = mock.patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": state})
        env.start()
        self.addCleanup(env.stop)
        self.ws = ThrowawayWorkspace(self)
        self.herdr = HerdrSocket(self.ws.herdr.socket_path, workspace_id=self.ws.workspace_id)
        self.core = HcConnect(self.ws.herdr.socket_path)
        self.addCleanup(self.core.close)

    def inner_size(self) -> Size:
        [pane] = [p for p in self.herdr.agent_panes() if p.pane_id == self.ws.pane_id]
        return pane.inner_size

    def make_mirror(self) -> str:
        labels = {"source": "herdr-tui", "herdr_session": "test", "herdr_pane": self.ws.pane_id}
        addr = self.core.create_mirror(MirrorSpec(
            f"test-{short_id()}", labels, self.inner_size(), self.ws.pane_id, "claude", "blocked",
            self.ws.terminal_id, takeover=True))
        remove_terminal_later(self, self.core, addr)
        return addr


@live_only
class AnchorHoldsLaptopSize(LiveCase):
    def test_without_an_anchor_the_last_viewer_leaving_drops_the_agent_to_200x120(self):
        addr = self.make_mirror()
        viewer = SizedViewer(self, addr, 91, 31)
        self.assertTrue(wait_until(agent_size_is(self.ws, 91, 31), WAIT), self.ws.reported_size())

        viewer.stop()

        self.assertTrue(wait_until(agent_size_is(self.ws, 200, 120), WAIT), self.ws.reported_size())

    def test_with_an_anchor_the_agent_is_back_at_its_laptop_size_after_a_viewer_detaches(self):
        laptop = self.inner_size()
        addr = self.make_mirror()
        self.core.start_anchor(addr, laptop)
        self.assertTrue(wait_until(agent_size_is(self.ws, laptop.cols, laptop.rows), WAIT))

        viewer = SizedViewer(self, addr, 91, 31)
        self.assertTrue(wait_until(agent_size_is(self.ws, 91, 31), WAIT), self.ws.reported_size())
        viewer.stop()

        self.assertTrue(wait_until(agent_size_is(self.ws, laptop.cols, laptop.rows), WAIT),
                        self.ws.reported_size())

    def test_resizing_the_anchor_resizes_the_agent(self):
        addr = self.make_mirror()
        self.core.start_anchor(addr, self.inner_size())

        self.core.resize_anchor(addr, Size(100, 30))

        self.assertTrue(wait_until(agent_size_is(self.ws, 100, 30), WAIT), self.ws.reported_size())

    def test_stop_anchor_ends_the_hc_attach_process(self):
        addr = self.make_mirror()
        self.core.start_anchor(addr, self.inner_size())
        pid = self.core._anchors[addr].pid

        self.core.stop_anchor(addr)

        self.assertFalse(pid_alive(pid))


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True,
                          text=True).stdout.strip() not in ("", "Z")


@live_only
class BridgeKeepsAnchorAtInnerSize(LiveCase):
    """The whole path: herdr layout events -> bridge -> anchor -> the agent's own size."""

    def setUp(self):
        super().setUp()
        self.bridge = Bridge(self.herdr, self.core)
        thread = threading.Thread(target=self.bridge.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.bridge.stop)
        self.assertTrue(wait_until(lambda: self.bridge.tracked, 10), "no mirror made")
        self.tracked = self.bridge.tracked[self.ws.pane_id]
        self.addCleanup(self.cleanup_mirrors)

    def cleanup_mirrors(self):
        self.bridge.stop()
        time.sleep(0.3)
        for t in list(self.bridge.tracked.values()):
            try:
                self.core.stop_anchor(t.address)
                self.core.remove_mirror(t.address)
            except Exception:
                pass

    def agent_matches_inner_size(self):
        size = self.inner_size()
        return wait_until(agent_size_is(self.ws, size.cols, size.rows), WAIT)

    def test_alone_in_its_tab_the_agent_is_at_the_full_rect(self):
        self.assertTrue(self.agent_matches_inner_size(), self.ws.reported_size())

    def test_after_a_split_the_anchor_follows_and_the_agent_is_at_rect_minus_2(self):
        before = self.inner_size()
        self.ws.split()

        self.assertTrue(wait_until(lambda: self.inner_size() != before, 5))
        self.assertTrue(wait_until(lambda: self.tracked.size == self.inner_size(), 5))
        self.assertTrue(self.agent_matches_inner_size(), self.ws.reported_size())

    def test_zooming_and_unzooming_the_pane_is_followed(self):
        self.ws.split()
        self.assertTrue(wait_until(lambda: self.tracked.size == self.inner_size(), 5))
        split_size = self.tracked.size

        self.ws.herdr("pane", "zoom", self.ws.pane_id, "--on")
        self.assertTrue(wait_until(lambda: self.tracked.size != split_size, 5), "no resize on zoom")
        self.assertTrue(self.agent_matches_inner_size(), self.ws.reported_size())

        self.ws.herdr("pane", "zoom", self.ws.pane_id, "--off")
        self.assertTrue(wait_until(lambda: self.tracked.size == split_size, 5))
        self.assertTrue(self.agent_matches_inner_size(), self.ws.reported_size())

    def test_a_killed_anchor_is_restarted(self):
        addr = self.tracked.address
        old = self.core._anchors[addr]
        os.kill(old.pid, 15)

        self.assertTrue(wait_until(lambda: self.core._anchors.get(addr) not in (None, old), 8))
        self.assertTrue(self.agent_matches_inner_size(), self.ws.reported_size())


if __name__ == "__main__":
    unittest.main()
