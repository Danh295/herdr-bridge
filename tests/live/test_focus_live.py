"""Opt-in: the agent's size follows the laptop screen in front (HERDR_BRIDGE_LIVE_TESTS=1).

A bridge limited to a throwaway workspace, a hand-driven focus watcher, and `hc attach` viewers
standing in for the desktop app and the phone. The fake agent's own `stty size` is the truth.
"""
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
from tests.live.viewer import SizedViewer, wait_until

WAIT = 14  # the fake agent prints its size every 2s


class ManualFocus:
    def __init__(self):
        self.handler = None

    def start(self, handler, on_app=None, on_tui=None):
        self.handler = handler

    def stop(self):
        pass

    def set(self, focus):
        self.handler(focus)


@live_only
class SizeFollowsFocus(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": tempfile.mkdtemp(prefix="hb")})
        env.start()
        self.addCleanup(env.stop)
        self.ws = ThrowawayWorkspace(self, status="idle")
        herdr = HerdrSocket(self.ws.herdr.socket_path, workspace_id=self.ws.workspace_id)
        self.core = HcConnect(self.ws.herdr.socket_path)
        self.addCleanup(self.core.close)
        self.focus = ManualFocus()
        self.bridge = Bridge(herdr, self.core, focus_watcher=self.focus)
        thread = threading.Thread(target=self.bridge.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.bridge.stop)
        self.assertTrue(wait_until(lambda: self.ws.pane_id in self.bridge.tracked, WAIT))
        self.address = self.bridge.tracked[self.ws.pane_id].address
        t = self.bridge.tracked[self.ws.pane_id].size
        self.tui = (t.cols, t.rows)

    def agent_is(self, size):
        ok = wait_until(lambda: self.ws.reported_size() == size, WAIT)
        self.assertTrue(ok, f"agent {self.ws.reported_size()}, wanted {size}")

    def agent_stays(self, size, seconds=5):
        end = time.time() + seconds
        while time.time() < end:
            self.assertEqual(self.ws.reported_size(), size)
            time.sleep(0.5)

    def test_tui_app_and_phone(self):
        self.focus.set("tui")
        self.agent_is(self.tui)
        desktop = SizedViewer(self, self.address, 70, 15)  # the open app picks the mirror up
        self.agent_stays(self.tui)
        self.focus.set("app")
        self.agent_is((70, 15))
        self.focus.set("tui")
        self.agent_is(self.tui)
        phone = SizedViewer(self, self.address, 45, 30)  # past the attach grace: the phone
        self.agent_is((45, 30))
        phone.stop()
        self.agent_is(self.tui)
        desktop.stop()
        self.agent_stays(self.tui, 4)


if __name__ == "__main__":
    unittest.main()
