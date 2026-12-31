"""A bridge Space arranges its blocks like the workspace's panes in the TUI."""
import unittest
from dataclasses import replace

from herdr_bridge.herdr_adapter import EventTranslator, panes_from_snapshot
from herdr_bridge.ports import AppPresence, TuiPresence, LayoutChanged, PaneClosed, PanePresent, Place
from herdr_bridge.spaces import DOC, _leaves
from tests.test_bridge_spaces import Case, pane


def placed(pane_id, x, y, w, h, tab="w1:t1", **kw):
    return replace(pane(pane_id, **kw), place=Place(tab, x, y, w, h))


def outline(node):
    """A node as nested tuples: ("row", child, ...), or the block's terminal address."""
    if node["type"] == "block":
        return node["content"]["terminal"]
    return (node["type"],) + tuple(outline(c) for c in node["children"])


def weights(node):
    return [c["size"]["weight"] for c in node["children"]]


# Real layout (herdr 0.9.5): two panes stacked on the left, one tall pane on the right.
STACKED = [("w1:p1", 0, 0, 64, 25), ("w1:p2", 0, 25, 64, 25), ("w1:p3", 64, 0, 122, 50)]


class Layout(Case):
    def root(self):
        return self.spaces()["Portfolio"]["tabs"][0]["root"]

    def show(self, *rects):
        self.handle(*(PanePresent(placed(*r)) for r in rects))

    def test_two_stacked_panes_beside_a_tall_one(self):
        self.show(*STACKED)
        self.assertEqual(outline(self.root()), ("row", ("column", "t1", "t2"), "t3"))

    def test_sizes_follow_the_panes_proportions(self):
        self.show(*STACKED)
        left, right = weights(self.root())
        self.assertAlmostEqual(left / right, 64 / 122, places=2)
        top, bottom = weights(self.root()["children"][0])
        self.assertEqual(top, bottom)

    def test_the_order_announced_does_not_matter(self):
        self.show(*reversed(STACKED))  # p3 is t1, p2 is t2, p1 is t3
        self.assertEqual(outline(self.root()), ("row", ("column", "t3", "t2"), "t1"))

    def test_three_side_by_side_stay_one_flat_row(self):
        self.show(("w1:p1", 0, 0, 50, 50), ("w1:p2", 50, 0, 50, 50), ("w1:p3", 100, 0, 50, 50))
        self.assertEqual(outline(self.root()), ("row", "t1", "t2", "t3"))

    def test_panes_only_stacked_keep_a_row_at_the_root(self):
        self.show(("w1:p1", 0, 0, 100, 25), ("w1:p2", 0, 25, 100, 25))
        self.assertEqual(outline(self.root()), ("row", ("column", "t1", "t2")))

    def test_deeper_nesting(self):
        self.show(("w1:p1", 0, 0, 100, 20), ("w1:p2", 0, 20, 50, 30),
                  ("w1:p3", 50, 20, 50, 15), ("w1:p4", 50, 35, 50, 15))
        self.assertEqual(outline(self.root()),
                         ("row", ("column", "t1", ("row", "t2", ("column", "t3", "t4")))))

    def test_a_plain_shell_leaves_no_gap(self):
        self.show(STACKED[0], STACKED[2])  # the pane below p1 is a shell: no mirror
        self.assertEqual(outline(self.root()), ("row", "t1", "t2"))

    def test_panes_of_different_tabs_are_never_mixed(self):
        self.show(*STACKED)
        self.handle(PanePresent(placed("w1:p9", 0, 0, 186, 50, tab="w1:t2")))
        self.assertEqual(outline(self.root()), ("row", ("column", "t1", "t2"), "t3"))
        self.assertEqual(outline(self.spaces()["Portfolio"]["tabs"][1]["root"]), ("row", "t4"))

    def test_a_pane_without_a_place_still_gets_a_block(self):
        self.show(*STACKED)
        self.handle(PanePresent(pane("w1:p9")))
        self.assertIn("t4", str(self.root()))

    def test_every_node_id_is_unique(self):
        self.show(*STACKED)
        ids = []

        def walk(n):
            ids.append(n["id"])
            for c in n.get("children", []):
                walk(c)
        walk(self.root())
        self.assertEqual(len(ids), len(set(ids)))

    def test_rearranging_the_panes_rearranges_the_space(self):
        self.show(*STACKED)
        self.handle(LayoutChanged({"w1:p1": Place("w1:t1", 0, 0, 62, 50),
                                   "w1:p2": Place("w1:t1", 62, 0, 62, 50),
                                   "w1:p3": Place("w1:t1", 124, 0, 62, 50)}))
        self.assertEqual(outline(self.root()), ("row", "t1", "t2", "t3"))

    def test_closing_one_of_the_stack_collapses_the_column(self):
        self.show(*STACKED)
        self.handle(PaneClosed("w1:p2"))
        self.assertEqual(outline(self.root()), ("row", "t1", "t3"))

    def test_a_proportional_window_resize_writes_nothing(self):
        self.show(("w1:p1", 0, 0, 60, 50), ("w1:p2", 60, 0, 60, 50))
        writes = len(self.core.doc_writes)
        self.handle(LayoutChanged({"w1:p1": Place("w1:t1", 0, 0, 90, 40),
                                   "w1:p2": Place("w1:t1", 90, 0, 90, 40)}))
        self.assertEqual(len(self.core.doc_writes), writes)


def snapshot(*rects):
    return {"workspaces": [{"workspace_id": "w1", "label": "P"}],
            "panes": [{"pane_id": r[0], "workspace_id": "w1", "agent": "claude"} for r in rects],
            "layouts": [{"workspace_id": "w1", "tab_id": "w1:t1", "zoomed": False, "panes": [
                {"pane_id": p, "rect": {"x": x, "y": y, "width": w, "height": h}}
                for p, x, y, w, h in rects]}]}


class FromHerdr(unittest.TestCase):
    def test_a_snapshot_pane_carries_its_place(self):
        got = {p.pane_id: p.place for p in panes_from_snapshot(snapshot(*STACKED))}
        self.assertEqual(got["w1:p2"], Place("w1:t1", 0, 25, 64, 25))

    def test_swapping_two_equal_panes_is_a_layout_change(self):  # no size changes at all
        a, b = ("w1:p1", 0, 0, 64, 25), ("w1:p2", 0, 25, 64, 25)
        t = EventTranslator(lambda: [])
        t.seed(panes_from_snapshot(snapshot(a, b)))
        swapped = snapshot(("w1:p2", 0, 0, 64, 25), ("w1:p1", 0, 25, 64, 25))["layouts"]
        self.assertEqual(t.resync(swapped), [LayoutChanged({
            "w1:p1": Place("w1:t1", 0, 25, 64, 25), "w1:p2": Place("w1:t1", 0, 0, 64, 25)})])
        self.assertEqual(t.resync(swapped), [])


if __name__ == "__main__":
    unittest.main()


class WhileTheAppRuns(Case):
    """Rules: both open -> independent arrangements; the app opened later shows the TUI's; the
    app quitting writes the TUI's back for its next launch."""

    def root(self):
        return self.spaces()["Portfolio"]["tabs"][0]["root"]

    def set_app_root(self, root):
        version, value = self.core.docs[DOC]
        value["spaces"][0]["tabs"][0]["root"] = root
        self.core.docs[DOC] = (version + 1, value)

    def test_tui_changes_do_not_rewrite_the_apps_arrangement_while_it_runs(self):
        self.handle(*(PanePresent(placed(*r)) for r in STACKED))  # app closed: TUI arrangement
        self.assertEqual(outline(self.root()), ("row", ("column", "t1", "t2"), "t3"))
        self.handle(AppPresence(True))
        app_root = {"type": "row", "id": self.root()["id"], "children": [  # user rearranges
            {"type": "block", "id": b["id"], "content": b["content"]}
            for b in self.root()["children"][0]["children"] + [self.root()["children"][1]]]}
        self.set_app_root(app_root)
        self.handle(LayoutChanged({"w1:p3": Place("w1:t1", 0, 0, 186, 10)}))  # TUI moves panes
        self.assertEqual(outline(self.root()), ("row", "t1", "t2", "t3"))
        self.handle(PanePresent(placed("w1:p4", 0, 10, 186, 40)))  # a new agent still shows
        self.assertEqual(outline(self.root()), ("row", "t1", "t2", "t3", "t4"))
        self.handle(PaneClosed("w1:p2"))
        self.assertEqual(outline(self.root()), ("row", "t1", "t3", "t4"))

    def flat_app_root(self, *terminals):
        ids = {b["content"]["terminal"]: bid for bid, b in _leaves(self.root()).items()}
        return {"type": "row", "id": self.root()["id"], "children": [
            {"type": "block", "id": ids[t], "content": {"terminal": t}} for t in terminals]}

    def test_agents_appearing_while_the_app_runs_go_where_the_tui_has_them(self):
        self.handle(AppPresence(True), *(PanePresent(placed(*r)) for r in STACKED))
        self.assertEqual(outline(self.root()), ("row", ("column", "t1", "t2"), "t3"))

    def test_the_app_quitting_writes_the_tuis_arrangement_back(self):
        self.handle(*(PanePresent(placed(*r)) for r in STACKED), AppPresence(True))
        self.set_app_root(self.flat_app_root("t3", "t1", "t2"))
        self.handle(LayoutChanged({"w1:p3": Place("w1:t1", 64, 0, 122, 50)}))
        self.assertEqual(outline(self.root()), ("row", "t3", "t1", "t2"))
        self.handle(AppPresence(False))
        self.assertEqual(outline(self.root()), ("row", ("column", "t1", "t2"), "t3"))


class TuiOpensAfterTheApp(Case):
    """Rule: the TUI opened after the app takes the app's proportions (not its structure)."""

    def setUp(self):
        super().setUp()
        self.handle(*(PanePresent(placed(*r)) for r in STACKED))  # ("row", ("column", t1, t2), t3)
        self.herdr.tab_layouts = [{
            "tab_id": "w1:t1", "workspace_id": "",
            "panes": [{"pane_id": p, "rect": {"x": x, "y": y, "width": w, "height": h}}
                      for p, x, y, w, h in STACKED],
            "splits": [{"id": "root", "direction": "right", "ratio": 64 / 186,
                        "rect": {"x": 0, "y": 0, "width": 186, "height": 50}},
                       {"id": "left", "direction": "down", "ratio": 0.5,
                        "rect": {"x": 0, "y": 0, "width": 64, "height": 50}}]}]
        # in the app the user made the left column as wide as the right pane
        version, value = self.core.docs[DOC]
        root = value["spaces"][0]["tabs"][0]["root"]
        root["children"][0]["size"] = {"weight": 1}
        root["children"][1]["size"] = {"weight": 1}
        self.core.docs[DOC] = (version + 1, value)

    def test_opening_the_tui_while_the_app_runs_takes_its_proportions(self):
        self.handle(TuiPresence(False), AppPresence(True), TuiPresence(True))
        [(pane_id, direction, amount)] = self.herdr.resizes
        self.assertIn(pane_id, ("w1:p1", "w1:p2"))  # either's right edge is the boundary
        self.assertEqual(direction, "right")
        self.assertAlmostEqual(amount, 0.5 - 64 / 186, places=3)

    def test_nothing_happens_without_the_app_or_on_the_first_reading(self):
        self.handle(TuiPresence(False), TuiPresence(True))  # app not running
        self.handle(AppPresence(True))
        bridge2 = self.bridge
        bridge2.tui_open = None
        self.handle(TuiPresence(True))  # bridge (re)start with the TUI already open
        self.assertEqual(self.herdr.resizes, [])
