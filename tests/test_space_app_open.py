"""The desktop app and the bridge editing one Space while the app is open: the bridge must leave
the app's own terminals alone, and must not flatten the TUI's arrangement as mirrors arrive."""
import copy
import dataclasses
import json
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

MOD = {"type": "block", "id": "files", "content": {"mod": "files"}}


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

    def edit_root(self, root):
        """The user rearranges the Space in the app."""
        version, value = self.core.docs[DOC]
        value = copy.deepcopy(value)
        value["spaces"][0]["tabs"][0]["root"] = dict(root, id=self.root()["id"])
        self.core.docs[DOC] = (version + 1, value)

    def restart(self):
        """The bridge died without a clean stop; the next one hasn't listed every pane yet."""
        self.start()
        self.bridge._spaces_ready = False

    def listed(self):
        self.bridge._spaces_ready = True
        self.bridge._sync_spaces()

    def test_a_new_mirror_leaves_the_users_blocks_where_they_put_them(self):
        self.bridge.handle(PanePresent(LEFT))
        self.edit_root({"type": "column", "children": [MOD, self.root()["children"][0]]})
        self.bridge.handle(PanePresent(TOP))
        root = self.root()
        self.assertEqual(root["type"], "column")
        self.assertEqual(root["children"][0], MOD)
        self.assertEqual([c["content"].get("terminal") for c in root["children"][1:]],
                         ["t1", "t2"])

    def test_a_restart_with_the_app_open_keeps_the_arrangement_made_in_the_app(self):
        self.bridge.handle(PanePresent(LEFT))
        self.bridge.handle(PanePresent(TOP))
        left, top = self.root()["children"]
        self.edit_root({"type": "column", "children": [top, left]})
        self.restart()
        for p in (LEFT, TOP):
            self.bridge.handle(PanePresent(p))
        self.listed()
        self.assertEqual(self.root()["type"], "column")
        self.assertEqual([c["id"] for c in self.root()["children"]], [top["id"], left["id"]])

    def test_after_an_upgrade_blocks_of_panes_that_closed_meanwhile_are_removed(self):
        other = dataclasses.replace(LEFT, pane_id="w2:p1", workspace_id="w2",
                                    place=Place("w2:t1", 0, 0, 180, 48))
        for p in (LEFT, TOP, other):
            self.bridge.handle(PanePresent(p))
        path = self.bridge.spaces.state_path  # as a bridge that didn't record block ids left it
        state = json.loads(path.read_text())
        del state["blocks"]
        path.write_text(json.dumps(state))
        self.restart()
        self.bridge.handle(PanePresent(LEFT))
        self.listed()
        self.assertEqual(len(self.core.docs[DOC][1]["spaces"]), 1)
        self.assertEqual(len(self.root()["children"]), 1)

    def test_a_space_with_only_the_users_mod_left_stays(self):
        self.bridge.handle(PanePresent(LEFT))
        self.edit_root({"type": "row", "children": self.root()["children"] + [MOD]})
        self.bridge.handle(PaneClosed(LEFT.pane_id))
        self.assertEqual(self.root()["children"], [MOD])

    def test_a_block_the_app_made_for_a_mirror_goes_with_the_mirror(self):
        self.bridge.handle(PanePresent(LEFT))
        self.bridge.handle(PanePresent(TOP))
        left, top = self.root()["children"]  # minimized and restored: the app's own block now
        self.edit_root({"type": "row", "children": [left, dict(top, id="adopt:p:t2")]})
        self.bridge.handle(PaneClosed(TOP.pane_id))
        self.assertEqual(shape(self.root()), ("row", ["t1"]))

    def test_only_mirrors_whose_own_pane_changed_size_wait_for_the_app(self):
        from herdr_bridge.ports import AppPresence
        core = FakeCore()
        bridge = Bridge(FakeHerdr(), core)
        bridge.handle(AppPresence(True))
        bridge.handle(PanePresent(LEFT))
        bridge.handle(PanePresent(pane("w1:p2", 60, 0, 120, 48)))
        core.expected.clear()
        bridge.handle(PanePresent(TOP))
        bridge.handle(PanePresent(BOTTOM))  # splits p2's pane; p1's stays as it is
        self.assertEqual({a for a, _ in core.expected}, {"t2", "t3"})

    def test_a_mirror_moved_to_another_space_waits_for_the_app(self):
        from herdr_bridge.ports import AppPresence
        core = FakeCore()
        bridge = Bridge(FakeHerdr(), core)
        bridge.handle(AppPresence(True))
        bridge.handle(PanePresent(LEFT))
        core.expected.clear()
        bridge.handle(PanePresent(dataclasses.replace(LEFT, workspace_id="w2")))
        self.assertEqual(core.expected, [("t1", True)])  # alone in both: the same share of each


if __name__ == "__main__":
    unittest.main()
