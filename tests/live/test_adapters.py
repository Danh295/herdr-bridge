"""Opt-in: real herdr and hc adapters against throwaway resources (HERDR_BRIDGE_LIVE_TESTS=1)."""
import time
import unittest

from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import HerdrSocket
from herdr_bridge.ports import MirrorSpec, PanePresent, Size
from tests.live.harness import ThrowawayWorkspace, live_only, remove_terminal_later, short_id


@live_only
class HerdrAdapter(unittest.TestCase):
    def test_lists_the_throwaway_agent_pane_with_status_and_inner_size(self):
        ws = ThrowawayWorkspace(self, agent="claude", status="blocked")
        herdr = HerdrSocket(ws.herdr.socket_path, workspace_id=ws.workspace_id)

        [pane] = herdr.agent_panes()

        self.assertEqual((pane.pane_id, pane.workspace_label), (ws.pane_id, ws.label))
        self.assertEqual((pane.agent, pane.status), ("claude", "blocked"))
        self.assertEqual(pane.inner_size, Size(*ws.reported_size()))

    def test_inner_size_in_a_split_tab_matches_what_the_agent_sees(self):
        ws = ThrowawayWorkspace(self)
        ws.split()
        time.sleep(2.5)  # the fake agent prints its size every 2s
        herdr = HerdrSocket(ws.herdr.socket_path, workspace_id=ws.workspace_id)

        [pane] = [p for p in herdr.agent_panes() if p.pane_id == ws.pane_id]

        self.assertEqual(pane.inner_size, Size(*ws.reported_size()))

    def test_event_stream_starts_with_pane_present(self):
        ws = ThrowawayWorkspace(self)
        events = HerdrSocket(ws.herdr.socket_path, workspace_id=ws.workspace_id).events()
        try:
            first = next(events)
        finally:
            events.close()
        self.assertIsInstance(first, PanePresent)
        self.assertEqual(first.pane.pane_id, ws.pane_id)


@live_only
class CoreAdapter(unittest.TestCase):
    def setUp(self):
        self.ws = ThrowawayWorkspace(self)
        self.core = HcConnect(self.ws.herdr.socket_path)
        self.addCleanup(self.core.close)

    def test_creates_a_labelled_sized_mirror_with_status_and_removes_it(self):
        name = f"test-{short_id()}"
        labels = {"source": "herdr-tui", "herdr_session": "test", "herdr_pane": self.ws.pane_id}

        addr = self.core.create_mirror(MirrorSpec(name, labels, Size(81, 23), self.ws.pane_id,
                                                  "claude", "blocked", self.ws.terminal_id, takeover=True))
        remove_terminal_later(self, self.core, addr)
        t = self._wait_for_status(addr)

        self.assertEqual(t["name"], name)
        self.assertEqual(t["labels"], labels)
        self.assertEqual((t["cols"], t["rows"]), (81, 23))
        self.assertEqual((t["status"]["state"], t["status"]["app"]), ("blocked", "claude"))
        self.assertEqual([m["address"] for m in self.core.list_mirrors(labels)], [addr])

        self.core.remove_mirror(addr)
        self.assertEqual(self.core.list_mirrors(labels), [])

    def test_refuses_to_remove_terminals_it_did_not_label(self):
        name = f"test-{short_id()}"
        addr = self.core.call("terminal.run", {"argv": ["sleep", "60"], "name": name,
                                               "no_parent": True, "no_notify": True})["address"]

        def cleanup():  # a test-* terminal we made: kill + rm directly
            self.core.call("terminal.kill", {"terminal": addr})
            self.core.call("terminal.rm", {"terminal": addr})
        self.addCleanup(cleanup)

        with self.assertRaises(PermissionError):
            self.core.remove_mirror(addr)
        self.assertEqual(self.core.get(addr)["state"], "live")

    def _wait_for_status(self, addr, timeout=10.0):
        end = time.time() + timeout
        while True:
            t = self.core.get(addr)
            if t.get("status") or time.time() > end:
                return t
            time.sleep(0.3)


if __name__ == "__main__":
    unittest.main()
