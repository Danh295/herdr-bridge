"""Opt-in: the mirror program against a real herdr, hc and a throwaway fake agent
(HERDR_BRIDGE_LIVE_TESTS=1). Everything made here is `test-*` / `test-bridge-*` and is cleaned up."""
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from herdr_bridge.control import control_path, send_status
from herdr_bridge.core_adapter import HcConnect, find_tool
from herdr_bridge.ports import MirrorSpec, Size
from tests.live.harness import ThrowawayWorkspace, live_only, remove_terminal_later, short_id
from tests.live.viewer import SizedViewer, wait_until


@live_only
class MirrorProgramLive(unittest.TestCase):
    def setUp(self):
        state = tempfile.mkdtemp(prefix="hb")
        env = mock.patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": state})
        env.start()
        self.addCleanup(env.stop)
        self.ws = ThrowawayWorkspace(self)
        self.core = HcConnect(self.ws.herdr.socket_path)
        self.addCleanup(self.core.close)
        self.ctl = control_path(self.ws.herdr.socket_path, self.ws.pane_id)
        labels = {"source": "herdr-tui", "herdr_session": "test", "herdr_pane": self.ws.pane_id}
        self.addr = self.core.create_mirror(MirrorSpec(
            f"test-{short_id()}", labels, Size(81, 23), self.ws.pane_id, "claude", "blocked",
            self.ws.terminal_id, takeover=True))
        remove_terminal_later(self, self.core, self.addr)
        self.assertTrue(wait_until(lambda: self.core.get(self.addr).get("status")), "no status")

    def status(self):
        return (self.core.get(self.addr).get("status") or {}).get("state")

    def hc(self, *args):
        return subprocess.run([find_tool("hc", "~/.local/bin/hc"), *args], capture_output=True,
                              text=True, check=True).stdout

    def test_status_sent_on_the_control_channel_shows_up_and_output_is_not_corrupted(self):
        self.assertEqual(self.status(), "blocked")
        self.assertTrue(wait_until(lambda: os.path.exists(self.ctl)))
        for state in ("working", "idle", "working", "done"):  # while the agent keeps printing
            send_status(self.ctl, state, "claude")
        self.assertTrue(wait_until(lambda: self.status() == "done"), self.status())
        self.assertTrue(wait_until(lambda: "tick " in self.hc("read", self.addr), 12))
        screen = self.hc("read", self.addr)
        self.assertNotIn("7501", screen)
        self.assertNotIn("7501", self.ws.read())

    def test_resizing_the_mirrors_terminal_resizes_the_agent(self):
        viewer = SizedViewer(self, self.addr, 91, 31)
        self.assertTrue(wait_until(lambda: self.ws.reported_size() == (91, 31), 12),
                        self.ws.reported_size())
        viewer.resize(70, 20)
        self.assertTrue(wait_until(lambda: self.ws.reported_size() == (70, 20), 12),
                        self.ws.reported_size())

    def test_input_typed_into_the_mirror_reaches_the_agent(self):
        viewer = SizedViewer(self, self.addr, 91, 31)
        wait_until(lambda: self.ws.reported_size() == (91, 31), 12)
        viewer.send_text("hello-from-mirror\r")
        self.assertIn("got: hello-from-mirror", self.ws.wait_output("got: hello-from-mirror", 10))

    def test_mirror_keeps_streaming_the_shell_when_the_agent_exits(self):
        viewer = SizedViewer(self, self.addr, 91, 31)
        wait_until(lambda: self.ws.reported_size() == (91, 31), 12)
        viewer.send_text("\x03")  # ctrl-c ends the fake agent; the pane's shell stays
        viewer.send_text("echo shell-$((20+22))\r")
        self.assertIn("shell-42", self.ws.wait_output("shell-42", 10))
        self.assertTrue(wait_until(lambda: "shell-42" in self.hc("read", self.addr), 12))
        self.assertEqual(self.core.get(self.addr)["state"], "live")

    def test_mirror_exits_when_the_inner_attach_exits(self):
        self.assertEqual(self.core.get(self.addr)["state"], "live")
        self.ws.close()  # the throwaway pane goes away, so `herdr terminal attach` exits
        self.assertTrue(wait_until(lambda: self.core.get(self.addr)["state"] != "live", 12))


if __name__ == "__main__":
    unittest.main()
