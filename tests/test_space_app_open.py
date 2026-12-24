"""The desktop app and the bridge editing one Space while the app is open: the bridge must leave
the app's own terminals alone, and must not flatten the TUI's arrangement as mirrors arrive."""
import copy
import os
import tempfile
import unittest
from unittest import mock

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import AgentPane, PaneClosed, PanePresent, Place, Size
from herdr_bridge.spaces import DOC
from tests.fakes import FakeCore, FakeHerdr


def pane(pane_id, x, y, width, height):
    return AgentPane(pane_id, "W", "claude", "idle", Size(80, 40), workspace_id="w1", cwd="/w",
                     place=Place("w1:t1", x, y, width, height))


LEFT = pane("w1:p1", 0, 0, 60, 48)
TOP = pane("w1:p2", 60, 0, 120, 20)
BOTTOM = pane("w1:p3", 60, 20, 120, 28)


def shape(node):
    """The tree as nested lists of terminal addresses: ("row", [...]) / ("column", [...])."""
    if node["type"] == "block":
        return node["content"].get("terminal")
    return (node["type"], [shape(c) for c in node["children"]])


class AppOpen(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": tempfile.mkdtemp()})
        env.start()
        self.addCleanup(env.stop)
        self.core = FakeCore()
        self.start()

    def start(self):
        self.bridge = Bridge(FakeHerdr(), self.core)
        self.bridge._spaces_ready = True
        self.bridge.app_open = True

    def root(self):
        return self.core.docs[DOC][1]["spaces"][0]["tabs"][0]["root"]

    def app_adopts(self, terminal):
        """The app gives its labelled terminal a pane again if it has none, halving the last one
        to make room. True if it had to."""
        version, value = self.core.docs[DOC]
        value = copy.deepcopy(value)
        children = value["spaces"][0]["tabs"][0]["root"]["children"]
        if any(c.get("content", {}).get("terminal") == terminal for c in children):
            return False
        half = children[-1].get("size", {}).get("weight", 1) / 2
        children[-1]["size"] = {"weight": half}
        children.append({"type": "block", "id": f"adopt:p:{terminal}", "size": {"weight": half},
                         "content": {"terminal": terminal}})
        self.core.docs[DOC] = (version + 1, value)
        return True

    def test_the_apps_own_terminal_is_not_fought_over(self):
        self.bridge.handle(PanePresent(LEFT))
        self.app_adopts("mine")
        for i in range(10):  # agents come and go in the TUI
            other = pane(f"w1:p{i + 5}", 60, 0, 120, 48)
            self.bridge.handle(PanePresent(other))
            self.assertFalse(self.app_adopts("mine"), "the bridge removed the app's terminal")
            self.bridge.handle(PaneClosed(other.pane_id))
            self.assertFalse(self.app_adopts("mine"), "the bridge removed the app's terminal")
        self.assertGreater(min(c.get("size", {}).get("weight", 1)
                               for c in self.root()["children"]), 0.1)

    def test_mirrors_arriving_one_by_one_keep_the_tui_arrangement(self):
        for p in (LEFT, TOP, BOTTOM):
            self.bridge.handle(PanePresent(p))
        self.assertEqual(shape(self.root()), ("row", ["t1", ("column", ["t2", "t3"])]))

    def test_a_clean_stop_leaves_the_apps_own_terminal_its_space(self):
        self.bridge.handle(PanePresent(LEFT))
        self.app_adopts("mine")
        self.bridge.handle(PaneClosed(LEFT.pane_id))
        self.assertEqual(shape(self.root()), ("row", ["mine"]))
        self.start()  # and the next bridge puts the TUI's panes before it
        for p in (LEFT, TOP, BOTTOM):
            self.bridge.handle(PanePresent(p))
        self.assertEqual(shape(self.root())[1][-1], "mine")
        self.assertEqual(shape(self.root())[1][1][0], "column")

    def test_the_app_quitting_keeps_its_own_terminal_after_the_tui_panes(self):
        self.bridge.handle(PanePresent(LEFT))
        self.app_adopts("mine")
        self.bridge.app_open = False
        self.bridge._sync_spaces()
        self.assertEqual(shape(self.root()), ("row", ["t1", "mine"]))


if __name__ == "__main__":
    unittest.main()
