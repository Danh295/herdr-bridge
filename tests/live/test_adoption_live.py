"""Opt-in: adoption, clean stop and crash cleanup against a real herdr, hc and throwaway fake agents
(HERDR_BRIDGE_LIVE_TESTS=1). Everything made here is `test-*` / `test-bridge-*` and cleaned up;
the bridge always runs limited to the throwaway workspace (--workspace)."""
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from herdr_bridge.bridge import Bridge
from herdr_bridge.control import control_path
from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import HerdrSocket
from herdr_bridge.ports import MIRROR_VERSION, MirrorSpec, Size
from tests.live.harness import ThrowawayWorkspace, live_only, remove_terminal_later, short_id
from tests.live.viewer import wait_until

ROOT = str(Path(__file__).resolve().parents[2])


class AdoptionCase(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="hb")
        env = mock.patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": self.state})
        env.start()
        self.addCleanup(env.stop)
        self.ws = ThrowawayWorkspace(self, agent="claude", status="idle")
        self.socket = self.ws.herdr.socket_path
        self.herdr = HerdrSocket(self.socket, workspace_id=self.ws.workspace_id)
        self.core = HcConnect(self.socket)
        self.addCleanup(self.core.close)

    def mirrors_of(self, pane_id):
        return [m for m in self.core.list_mirrors({"source": "herdr-tui", "herdr_pane": pane_id},
                                                  include_finished=False)]

    def make_mirror(self, ws, name=None) -> str:
        """A mirror left behind by an 'earlier bridge' for ws's pane (labelled for this session)."""
        labels = {"source": "herdr-tui", "herdr_session": self.herdr.session,
                  "herdr_pane": ws.pane_id, "mirror_version": MIRROR_VERSION}
        pane = next(p for p in HerdrSocket(self.socket, workspace_id=ws.workspace_id).agent_panes()
                    if p.pane_id == ws.pane_id)
        addr = self.core.create_mirror(MirrorSpec(
            name or f"test-{short_id()}", labels, pane.inner_size, ws.pane_id, "claude", "idle",
            ws.terminal_id, takeover=True))
        remove_terminal_later(self, self.core, addr)
        return addr

    def start_bridge(self) -> Bridge:
        bridge = Bridge(self.herdr, self.core)
        thread = threading.Thread(target=bridge.run, daemon=True)
        thread.start()
        self.addCleanup(lambda: (bridge.stop(), thread.join(10)))
        return bridge


@live_only
class AdoptionLive(AdoptionCase):
    def test_a_leftover_mirror_of_an_existing_pane_is_adopted_and_anchored(self):
        leftover = self.make_mirror(self.ws)
        bridge = self.start_bridge()

        self.assertTrue(wait_until(lambda: self.ws.pane_id in bridge.mirrors, 15))
        self.assertEqual(bridge.mirrors[self.ws.pane_id], leftover)
        self.assertEqual([m["address"] for m in self.mirrors_of(self.ws.pane_id)], [leftover])
        self.assertTrue(wait_until(lambda: leftover in self.core._anchors, 5))

    def test_duplicate_leftovers_leave_exactly_one(self):
        a, b = self.make_mirror(self.ws), self.make_mirror(self.ws)
        bridge = self.start_bridge()

        self.assertTrue(wait_until(lambda: self.ws.pane_id in bridge.mirrors, 15))
        self.assertTrue(wait_until(lambda: len(self.mirrors_of(self.ws.pane_id)) == 1, 10))
        self.assertIn(bridge.mirrors[self.ws.pane_id], (a, b))

    def test_a_live_mirror_of_a_pane_outside_the_workspace_filter_is_untouched(self):
        other = ThrowawayWorkspace(self, agent="claude", status="idle")
        theirs = self.make_mirror(other)  # same session label, pane in another workspace
        bridge = self.start_bridge()

        self.assertTrue(wait_until(lambda: self.ws.pane_id in bridge.mirrors, 15))
        self.assertNotEqual(bridge.mirrors[self.ws.pane_id], theirs)  # none to adopt: created
        self.assertEqual(self.core.get(theirs)["state"], "live")
        bridge.stop()
        self.assertTrue(wait_until(lambda: not bridge.mirrors, 10))
        self.assertEqual(self.core.get(theirs)["state"], "live")  # nor does clean stop touch it

    def test_an_unlabelled_test_terminal_is_untouched_by_adoption_and_stop(self):
        name = f"test-unlabelled-{short_id()}"
        t = self.core.call("terminal.run", {"argv": ["sleep", "300"], "name": name,
                                            "cwd": str(Path.home()), "no_parent": True,
                                            "no_notify": True})["address"]

        def cleanup():  # our own terminal, named test-*: removed here, not via the bridge's guard
            try:
                self.core.call("terminal.kill", {"terminal": t})
            except Exception:
                pass
            try:
                self.core.call("terminal.rm", {"terminal": t})
            except Exception:
                pass
        self.addCleanup(cleanup)
        bridge = self.start_bridge()

        self.assertTrue(wait_until(lambda: self.ws.pane_id in bridge.mirrors, 15))
        self.assertEqual(self.core.get(t)["state"], "live")
        bridge.stop()
        self.assertTrue(wait_until(lambda: not bridge.mirrors, 10))
        self.assertEqual(self.core.get(t)["state"], "live")
        self.assertEqual(self.core.get(t)["name"], name)


@live_only
class CleanStopLive(AdoptionCase):
    def test_stop_removes_the_mirror_its_anchor_and_its_control_socket(self):
        bridge = self.start_bridge()
        self.assertTrue(wait_until(lambda: self.ws.pane_id in bridge.mirrors, 15))
        addr = bridge.mirrors[self.ws.pane_id]
        ctl = control_path(self.socket, self.ws.pane_id)
        self.assertTrue(wait_until(lambda: os.path.exists(ctl), 10))

        bridge.stop()

        self.assertTrue(wait_until(lambda: not self.mirrors_of(self.ws.pane_id), 10))
        self.assertNotIn(addr, self.core._anchors)
        self.assertTrue(wait_until(lambda: not os.path.exists(ctl), 5))

    def test_a_hard_killed_bridge_is_cleaned_up_by_the_next_start(self):
        env = dict(os.environ, HERDR_PLUGIN_STATE_DIR=self.state, PYTHONPATH=ROOT)
        cmd = [sys.executable, "-m", "herdr_bridge", "--socket", self.socket,
               "--workspace", self.ws.workspace_id, "--log", os.path.join(self.state, "b.log")]

        def run_bridge():
            p = subprocess.Popen(cmd, env=env, cwd=ROOT)
            self.addCleanup(lambda: (p.terminate(), p.wait(10)) if p.poll() is None else None)
            return p

        first = run_bridge()
        self.assertTrue(wait_until(lambda: len(self.mirrors_of(self.ws.pane_id)) == 1, 20))
        [before] = [m["address"] for m in self.mirrors_of(self.ws.pane_id)]
        first.kill()  # SIGKILL: no clean stop, the mirror is left behind
        first.wait(10)
        self.assertEqual([m["address"] for m in self.mirrors_of(self.ws.pane_id)], [before])

        second = run_bridge()
        self.assertTrue(wait_until(lambda: second.poll() is None, 5))
        wait_until(lambda: False, 6)  # give adoption time to settle (and to misbehave)
        after = [m["address"] for m in self.mirrors_of(self.ws.pane_id)]
        self.assertEqual(after, [before])  # same mirror, no duplicate
        # the anchor is back: the agent sits at the laptop size, not hc's 200x120 fallback
        [pane] = [p for p in self.herdr.agent_panes() if p.pane_id == self.ws.pane_id]
        self.assertTrue(wait_until(
            lambda: self.ws.reported_size() == (pane.inner_size.cols, pane.inner_size.rows), 14),
            self.ws.reported_size())

        second.terminate()  # a clean stop (SIGTERM) removes it again
        second.wait(15)
        self.assertTrue(wait_until(lambda: not self.mirrors_of(self.ws.pane_id), 10))


if __name__ == "__main__":
    unittest.main()
