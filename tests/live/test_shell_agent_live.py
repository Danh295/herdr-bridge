"""Opt-in (HERDR_BRIDGE_LIVE_TESTS=1): one mirror across shell -> agent, and a different agent
taking a pane over, against the real herdr and hc. Throwaway `test-bridge-*` workspaces only;
the bridge is limited to that workspace."""
import threading
import time
import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import HerdrSocket
from tests.live.harness import ThrowawayWorkspace, live_only
from tests.live.viewer import wait_until


@live_only
class OneMirrorAcrossShellAndAgentLive(unittest.TestCase):
    def setUp(self):
        self.ws = ThrowawayWorkspace(self, agent="claude", status="idle")
        self.core = HcConnect(self.ws.herdr.socket_path)
        self.bridge = Bridge(HerdrSocket(self.ws.herdr.socket_path,
                                         workspace_id=self.ws.workspace_id), self.core)
        self.thread = threading.Thread(target=self.bridge.run, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_bridge)
        self.assertTrue(wait_until(lambda: self.ws.pane_id in self.bridge.mirrors, 15))

    def stop_bridge(self):
        self.bridge.stop()
        self.thread.join(15)
        self.core.close()

    def status(self, address):
        return self.core.get(address).get("status") or {}

    def report(self, pane_id, agent, state):
        self.ws.herdr("pane", "report-agent", "--source", "herdr-bridge-test", "--agent", agent,
                      "--state", state, pane_id)

    def test_an_agent_reported_on_a_mirrored_shell_gains_its_status_at_the_same_address(self):
        self.ws.split()
        shell = lambda: next((p for p in self.bridge.mirrors if p != self.ws.pane_id), None)
        self.assertTrue(wait_until(lambda: shell() is not None, 15))
        pane_id = shell()
        address = self.bridge.mirrors[pane_id]
        time.sleep(1.5)  # the shell's first status report lands; it must leave it status-less
        self.assertEqual(self.status(address), {})

        start = time.time()
        self.report(pane_id, "claude", "working")
        self.assertTrue(wait_until(lambda: self.status(address).get("app") == "claude", 5),
                        self.status(address))
        took = time.time() - start
        print(f"\n  shell -> agent: status on the same mirror after {took:.2f} s")
        self.assertLess(took, 1.5)
        self.assertEqual(self.bridge.mirrors[pane_id], address)
        self.assertTrue(self.core.get(address)["name"].endswith(".shell"))
        self.assertEqual(self.core.get(address)["state"], "live")

    def test_a_killed_shell_mirror_stays_gone_until_an_agent_starts_in_its_pane(self):
        self.ws.split()
        shell = lambda: next((p for p in self.bridge.mirrors if p != self.ws.pane_id), None)
        self.assertTrue(wait_until(lambda: shell() is not None, 15))
        pane_id = shell()
        old = self.bridge.mirrors[pane_id]
        time.sleep(1.5)  # the shell's first status report lands
        self.core.call("terminal.kill", {"terminal": old})  # as if closed from the app
        self.assertTrue(wait_until(lambda: pane_id in self.bridge.dismissed, 5))
        self.assertFalse(wait_until(lambda: pane_id in self.bridge.mirrors, 4))

        start = time.time()
        self.report(pane_id, "claude", "working")
        self.assertTrue(wait_until(lambda: pane_id in self.bridge.mirrors, 5),
                        list(self.bridge.dismissed))
        print(f"\n  dismissed shell -> agent: mirror back after {time.time() - start:.2f} s")
        new = self.bridge.mirrors[pane_id]
        self.assertNotEqual(new, old)
        self.assertTrue(wait_until(lambda: self.status(new).get("app") == "claude", 5))
        time.sleep(3)
        self.assertEqual(self.bridge.mirrors.get(pane_id), new, list(self.bridge.dismissed))
        record = self.core.get(new)
        self.assertEqual(record["state"], "live")
        # named for claude: the first pane's mirror holds the plain name, so this one is cut + "-2"
        self.assertRegex(record["name"], r"\.cl(a(u(de?)?)?)?-2$")

    def test_a_killed_agent_mirror_returns_when_its_agent_leaves_and_starts_again(self):
        self.ws.split()
        shell = lambda: next((p for p in self.bridge.mirrors if p != self.ws.pane_id), None)
        self.assertTrue(wait_until(lambda: shell() is not None, 15))
        pane_id = shell()
        old = self.bridge.mirrors[pane_id]
        self.report(pane_id, "claude", "working")
        self.assertTrue(wait_until(lambda: self.status(old).get("app") == "claude", 5))
        self.core.call("terminal.kill", {"terminal": old})
        self.assertTrue(wait_until(lambda: pane_id in self.bridge.dismissed, 5))
        # (the CLI wants the pane id before the options, unlike its usage line)
        self.ws.herdr("pane", "release-agent", pane_id, "--source", "herdr-bridge-test",
                      "--agent", "claude")
        self.assertFalse(wait_until(lambda: pane_id in self.bridge.mirrors, 2))

        self.report(pane_id, "claude", "working")  # the same agent, starting again
        self.assertTrue(wait_until(lambda: pane_id in self.bridge.mirrors, 5),
                        list(self.bridge.dismissed))
        new = self.bridge.mirrors[pane_id]
        self.assertTrue(wait_until(lambda: self.status(new).get("state") == "working", 5))

    def test_a_different_agent_taking_a_pane_over_ends_with_a_live_mirror_for_it(self):
        old = self.bridge.mirrors[self.ws.pane_id]
        time.sleep(1.5)
        # herdr's agent-detected already fired for this pane: only the status event names codex
        self.report(self.ws.pane_id, "codex", "working")
        self.assertTrue(wait_until(lambda: self.bridge.mirrors.get(self.ws.pane_id) not in (None, old),
                                   10), (self.bridge.mirrors, list(self.bridge.dismissed)))
        new = self.bridge.mirrors[self.ws.pane_id]
        time.sleep(3)  # a replacement used to exit by itself within ~250 ms
        self.assertEqual(self.bridge.mirrors.get(self.ws.pane_id), new, list(self.bridge.dismissed))
        record = self.core.get(new)
        self.assertEqual(record["state"], "live")
        self.assertEqual((record.get("status") or {}).get("app"), "codex")
        self.assertTrue(record["name"].endswith(".codex"), record["name"])


if __name__ == "__main__":
    unittest.main()
