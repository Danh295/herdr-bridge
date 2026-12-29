"""Opt-in: the herdr adapter's live events, and the bridge following a throwaway pane's lifecycle."""
import queue
import threading
import time
import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import HerdrSocket
from herdr_bridge.ports import PaneClosed, PanePresent
from tests.live.harness import FAKE_AGENT, ThrowawayWorkspace, live_only


class EventPump:
    """Runs port.events() in a thread; `wait_for(pred)` returns the first matching event."""

    def __init__(self, test, port):
        self.events = port.events()
        self.q = queue.Queue()
        self.seen = []
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        try:
            for e in self.events:
                self.q.put(e)
        except Exception:
            pass

    def wait_for(self, pred, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            try:
                e = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            self.seen.append(e)
            if pred(e):
                return e
        raise AssertionError(f"no matching event within {timeout}s; saw {self.seen}")


def new_pane(ws):
    """Split the throwaway workspace's pane; returns the new (plain shell) pane id."""
    return ws.herdr("pane", "split", ws.pane_id, "--direction", "right")["pane"]["pane_id"]


@live_only
class HerdrAdapterEvents(unittest.TestCase):
    def setUp(self):
        self.ws = ThrowawayWorkspace(self)
        self.pump = EventPump(self, HerdrSocket(self.ws.herdr.socket_path,
                                                workspace_id=self.ws.workspace_id))
        self.pump.wait_for(lambda e: isinstance(e, PanePresent) and e.pane.pane_id == self.ws.pane_id)

    def test_created_agent_detected_and_closed_events_for_a_throwaway_pane(self):
        pane_id = new_pane(self.ws)
        created = self.pump.wait_for(lambda e: isinstance(e, PanePresent) and e.pane.pane_id == pane_id)
        self.assertIsNone(created.pane.agent)  # a plain shell so far
        self.assertEqual(created.pane.workspace_label, self.ws.label)

        self.ws.herdr("pane", "run", pane_id, FAKE_AGENT)
        self.ws.herdr("pane", "report-agent", "--source", "herdr-bridge-test", "--agent", "codex",
                      "--state", "working", pane_id)
        detected = self.pump.wait_for(
            lambda e: isinstance(e, PanePresent) and e.pane.pane_id == pane_id and e.pane.agent)
        self.assertEqual(detected.pane.agent, "codex")

        self.ws.herdr("pane", "close", pane_id)
        self.pump.wait_for(lambda e: e == PaneClosed(pane_id))

    def test_closing_the_workspace_closes_its_panes(self):
        second = new_pane(self.ws)
        self.pump.wait_for(lambda e: isinstance(e, PanePresent) and e.pane.pane_id == second)

        self.ws.close()

        closed = {self.pump.wait_for(lambda e: isinstance(e, PaneClosed)).pane_id,
                  self.pump.wait_for(lambda e: isinstance(e, PaneClosed)).pane_id}
        self.assertEqual(closed, {self.ws.pane_id, second})


@live_only
class BridgeFollowsLifecycle(unittest.TestCase):
    def test_mirror_appears_for_a_new_agent_pane_and_goes_when_the_pane_closes(self):
        ws = ThrowawayWorkspace(self, agent="claude", status="idle")
        core = HcConnect(ws.herdr.socket_path)
        self.addCleanup(core.close)
        herdr = HerdrSocket(ws.herdr.socket_path, workspace_id=ws.workspace_id)
        bridge = Bridge(herdr, core)
        threading.Thread(target=bridge.run, daemon=True).start()
        # leave nothing behind even if an assertion fails
        self.addCleanup(lambda: [self._rm(core, a) for a in list(bridge.mirrors.values())])
        # closing the workspace should make the bridge drop the remaining mirrors itself
        self.addCleanup(lambda: (ws.close(), self._settle(lambda: not bridge.mirrors)))

        self._wait(lambda: ws.pane_id in bridge.mirrors)
        first_mirror = bridge.mirrors[ws.pane_id]

        pane_id = new_pane(ws)
        self._wait(lambda: pane_id in bridge.mirrors)  # a shell pane gets a mirror too
        shell_mirror = bridge.mirrors[pane_id]
        self.assertTrue(core.get(shell_mirror)["name"].endswith(".shell"))
        ws.herdr("pane", "run", pane_id, FAKE_AGENT)
        ws.herdr("pane", "report-agent", "--source", "herdr-bridge-test", "--agent", "claude",
                 "--state", "working", pane_id)
        self._wait(lambda: pane_id in bridge.tracked and bridge.tracked[pane_id].app == "claude")
        address = bridge.mirrors[pane_id]
        labels = {"herdr_pane": pane_id}
        self.assertEqual([m["address"] for m in core.list_mirrors(labels)], [address])
        # the shell's mirror gained the agent's status in place: same address, same name
        self.assertEqual(address, shell_mirror)
        self.assertTrue(core.get(address)["name"].endswith(".shell"))

        ws.herdr("pane", "close", pane_id)
        self._wait(lambda: pane_id not in bridge.mirrors)
        self.assertEqual(core.list_mirrors(labels), [])
        self.assertIn(ws.pane_id, bridge.mirrors)  # the other mirror is untouched
        self.assertEqual(bridge.mirrors[ws.pane_id], first_mirror)

    @staticmethod
    def _rm(core, address):
        try:
            core.remove_mirror(address)
        except Exception:
            pass

    @staticmethod
    def _settle(pred, timeout=8.0):
        end = time.time() + timeout
        while not pred() and time.time() < end:
            time.sleep(0.3)

    @staticmethod
    def _wait(pred, timeout=15.0):
        end = time.time() + timeout
        while not pred():
            if time.time() > end:
                raise AssertionError("condition not reached in time")
            time.sleep(0.3)


if __name__ == "__main__":
    unittest.main()
