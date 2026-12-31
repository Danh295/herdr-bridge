"""Each herdr tab is its own tab in the workspace's app Space."""
import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import (AppPresence, LayoutChanged, ListingComplete, PaneClosed,
                                PanePresent, Place, Tab, TabsChanged, TuiPresence)
from herdr_bridge.spaces import DOC, _leaves, block_id, space_id, tab_id
from tests.test_bridge_space_layout import placed
from tests.test_bridge_spaces import Case, pane


def outline(node):
    """A node as nested tuples: ("row", child, ...), a block's terminal address, or None for a
    block that isn't a terminal (the user's own)."""
    if node["type"] == "block":
        return node.get("content", {}).get("terminal")
    return (node["type"],) + tuple(outline(c) for c in node["children"])


def tabs(*specs, ws="w1"):
    """TabsChanged for (tab id, label) pairs, in herdr's order."""
    return TabsChanged(tuple(Tab(t, ws, label, n) for n, (t, label) in enumerate(specs, 1)))


CODE, LOGS, TESTS = ("w1:t1", "code"), ("w1:t2", "logs"), ("w1:t3", "tests")
USER_BLOCK = {"type": "block", "id": "uMOD", "content": {"mod": "notes"}}


def alone(pane_id, tab):
    return PanePresent(placed(pane_id, 0, 0, 100, 50, tab=tab))


class Tabs(Case):
    def space(self):
        return self.spaces()["Portfolio"]

    def app_tabs(self):
        """(name, outline of its root) per tab of the Portfolio Space, in order."""
        return [(t["name"], outline(t["root"])) for t in self.space()["tabs"]]

    def ids(self):
        return {t["name"]: t["id"] for t in self.space()["tabs"]}

    def edit_tab(self, name, change):
        """Change one tab of the Space as the app would (`change(tab)` edits it in place)."""
        version, value = self.core.docs[DOC]
        tab = next(t for t in value["spaces"][0]["tabs"] if t["name"] == name)
        change(tab)
        self.core.docs[DOC] = (version + 1, value)

    def add_user_block(self, name):
        self.edit_tab(name, lambda t: t["root"]["children"].append(dict(USER_BLOCK)))

    def three_tabs(self):
        self.handle(tabs(CODE, LOGS, TESTS), alone("w1:p1", "w1:t1"), alone("w1:p2", "w1:t2"),
                    alone("w1:p3", "w1:t3"))


class AppTabs(Tabs):

    def test_two_herdr_tabs_with_one_pane_each_are_two_app_tabs(self):
        self.handle(tabs(CODE, LOGS), alone("w1:p1", "w1:t1"), alone("w1:p2", "w1:t2"))
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1")), ("logs", ("row", "t2"))])

    def test_tabs_follow_herdrs_order_not_the_order_panes_appear(self):
        self.handle(tabs(CODE, LOGS), alone("w1:p2", "w1:t2"), alone("w1:p1", "w1:t1"))
        self.assertEqual([n for n, _ in self.app_tabs()], ["code", "logs"])

    def test_a_herdr_tab_without_a_mirrored_pane_has_no_app_tab(self):
        self.handle(tabs(CODE, LOGS, TESTS), alone("w1:p1", "w1:t1"), alone("w1:p3", "w1:t3"))
        self.assertEqual([n for n, _ in self.app_tabs()], ["code", "tests"])

    def test_renaming_and_reordering_keep_every_tab_id(self):
        self.three_tabs()
        before = self.ids()
        self.handle(tabs(TESTS, ("w1:t1", "src"), LOGS))
        self.assertEqual([n for n, _ in self.app_tabs()], ["tests", "src", "logs"])
        self.assertEqual(self.ids(), {"tests": before["tests"], "src": before["code"],
                                      "logs": before["logs"]})

    def test_closing_the_first_herdr_tab_changes_no_other_tab_id(self):
        self.three_tabs()
        before = self.ids()
        self.handle(PaneClosed("w1:p1"), tabs(LOGS, TESTS))
        self.assertEqual(self.ids(), {"logs": before["logs"], "tests": before["tests"]})

    def test_a_new_tab_before_the_others_changes_no_tab_id(self):
        self.three_tabs()
        before = self.ids()
        self.handle(tabs(("w1:t4", "new"), CODE, LOGS, TESTS), alone("w1:p4", "w1:t4"))
        self.assertEqual([n for n, _ in self.app_tabs()], ["new", "code", "logs", "tests"])
        self.assertEqual({k: v for k, v in self.ids().items() if k != "new"}, before)

    def test_a_restarted_bridge_gives_every_tab_the_same_id(self):
        self.handle(tabs(CODE, LOGS, TESTS), alone("w1:p2", "w1:t2"), alone("w1:p3", "w1:t3"))
        self.handle(alone("w1:p1", "w1:t1"))  # the first tab gets its mirror last
        before = self.ids()
        self.bridge = Bridge(self.herdr, self.core)  # prunes nothing until the listing is done
        self.handle(tabs(CODE, LOGS, TESTS), alone("w1:p1", "w1:t1"))
        self.assertEqual(self.ids(), before)
        self.handle(alone("w1:p2", "w1:t2"), alone("w1:p3", "w1:t3"), ListingComplete())
        self.assertEqual(self.ids(), before)

    def test_the_users_blocks_stay_in_their_tab_when_the_first_tab_closes(self):
        self.three_tabs()
        self.add_user_block("logs")
        self.handle(PaneClosed("w1:p1"), tabs(LOGS, TESTS))
        self.assertEqual(self.app_tabs(), [("logs", ("row", "t2", None)), ("tests", ("row", "t3"))])

    def test_closing_a_tab_with_the_users_blocks_in_it_keeps_just_those(self):
        self.three_tabs()
        self.add_user_block("logs")
        self.handle(PaneClosed("w1:p2"), tabs(CODE, TESTS))
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1")), ("tests", ("row", "t3")),
                                           ("logs", ("row", None))])

    def test_the_users_own_tab_is_kept_after_the_bridges(self):
        self.handle(tabs(CODE), alone("w1:p1", "w1:t1"))
        version, value = self.core.docs[DOC]
        value["spaces"][0]["tabs"].insert(0, {"id": "tbU", "name": "mine", "root": {
            "type": "row", "id": "tbU", "children": [dict(USER_BLOCK)]}})
        self.core.docs[DOC] = (version + 1, value)
        self.handle(tabs(CODE, LOGS), alone("w1:p2", "w1:t2"))
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1")), ("logs", ("row", "t2")),
                                           ("mine", ("row", None))])

    def test_the_users_blocks_are_kept_when_the_workspace_goes(self):
        self.three_tabs()
        self.add_user_block("logs")
        self.handle(PaneClosed("w1:p1"), PaneClosed("w1:p2"), PaneClosed("w1:p3"))
        self.assertEqual(self.app_tabs(), [("logs", ("row", None))])

    def test_tabs_keep_their_ids_after_every_mirror_went_and_came_back_reordered(self):
        self.three_tabs()
        self.add_user_block("logs")
        before = self.ids()
        self.handle(PaneClosed("w1:p1"), PaneClosed("w1:p2"), PaneClosed("w1:p3"))
        self.bridge.spaces.sync([])  # as the clean stop does
        self.handle(tabs(TESTS, LOGS, CODE), alone("w1:p3", "w1:t3"), alone("w1:p2", "w1:t2"),
                    alone("w1:p1", "w1:t1"))
        self.assertEqual(self.ids(), before)
        self.assertEqual([n for n, o in self.app_tabs() if None in o], ["logs"])

    def test_a_tab_herdr_stopped_listing_before_its_pane_closed_keeps_name_and_place(self):
        self.three_tabs()
        self.add_user_block("logs")
        writes = len(self.core.doc_writes)
        self.handle(tabs(CODE, TESTS))
        self.assertEqual(len(self.core.doc_writes), writes)
        self.handle(PaneClosed("w1:p2"))
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1")), ("tests", ("row", "t3")),
                                           ("logs", ("row", None))])

    def test_the_users_own_tab_is_left_exactly_as_it_is(self):
        self.handle(tabs(CODE), alone("w1:p1", "w1:t1"))
        mine = {"id": "tbU", "name": "mine", "root": {"type": "row", "id": "tbU", "children": [
            {"type": "column", "id": "sU", "children": [dict(USER_BLOCK),
                                                        dict(USER_BLOCK, id="uMOD2")]}]}}
        version, value = self.core.docs[DOC]
        value["spaces"][0]["tabs"].append(mine)
        self.core.docs[DOC] = (version + 1, value)
        self.handle(alone("w1:p2", "w1:t1"))
        self.assertEqual(self.space()["tabs"][-1], mine)

    def test_a_tab_kept_for_the_users_blocks_is_still_the_bridges(self):
        self.three_tabs()
        self.add_user_block("logs")
        self.handle(PaneClosed("w1:p2"), tabs(CODE, TESTS))
        self.handle(alone("w1:p4", "w1:t1"))  # a later full sync
        version, value = self.core.docs[DOC]  # the user drags a mirror into the kept tab
        code, _, logs = value["spaces"][0]["tabs"]
        logs["root"]["children"].append(code["root"]["children"].pop())
        self.core.docs[DOC] = (version + 1, value)
        self.handle(tabs(("w1:t1", "src"), TESTS))
        self.assertEqual(self.app_tabs(), [("src", ("row", "t1", "t4")), ("tests", ("row", "t3")),
                                           ("logs", ("row", None))])

    def test_a_pane_moved_to_another_tab_keeps_its_mirror(self):
        self.handle(tabs(CODE, LOGS), alone("w1:p1", "w1:t1"),
                    PanePresent(placed("w1:p2", 0, 0, 50, 50, tab="w1:t2")),
                    PanePresent(placed("w1:p3", 50, 0, 50, 50, tab="w1:t2")))
        self.handle(LayoutChanged({"w1:p3": Place("w1:t1", 50, 0, 50, 50),
                                   "w1:p1": Place("w1:t1", 0, 0, 50, 50),
                                   "w1:p2": Place("w1:t2", 0, 0, 100, 50)}))
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1", "t3")), ("logs", ("row", "t2"))])
        self.assertEqual(len(self.core.created), 3)

    def test_a_pane_whose_tab_is_not_known_yet_shows_then_moves(self):
        self.handle(tabs(CODE, LOGS), alone("w1:p1", "w1:t1"), PanePresent(pane("w1:p2")))
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1", "t2"))])
        self.handle(LayoutChanged({"w1:p2": Place("w1:t2", 0, 0, 100, 50)}))
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1")), ("logs", ("row", "t2"))])

    def test_panes_before_any_tab_is_known_share_one_tab_that_becomes_the_first(self):
        self.handle(PanePresent(pane("w1:p1")))
        [first] = self.space()["tabs"]
        self.handle(tabs(CODE), LayoutChanged({"w1:p1": Place("w1:t1", 0, 0, 100, 50)}))
        self.assertEqual(self.ids(), {"code": first["id"]})

    def test_nothing_is_written_when_nothing_changed(self):
        self.three_tabs()
        writes = len(self.core.doc_writes)
        self.handle(tabs(CODE, LOGS, TESTS), alone("w1:p2", "w1:t2"))
        self.assertEqual(len(self.core.doc_writes), writes)

    def test_only_mirrors_whose_own_block_changed_count_as_resized(self):
        self.handle(tabs(CODE, LOGS), alone("w1:p1", "w1:t1"),
                    PanePresent(placed("w1:p2", 0, 0, 50, 50, tab="w1:t2")),
                    PanePresent(placed("w1:p3", 50, 0, 50, 50, tab="w1:t2")))
        self.handle(LayoutChanged({"w1:p2": Place("w1:t2", 0, 0, 30, 50),
                                   "w1:p3": Place("w1:t2", 30, 0, 70, 50)}))
        self.assertEqual(self.bridge.spaces.resized, {"t2", "t3"})


class WhileTheAppRuns(Tabs):
    def test_the_apps_arrangement_within_a_tab_is_kept(self):
        self.handle(tabs(CODE, LOGS), AppPresence(True),
                    PanePresent(placed("w1:p1", 0, 0, 50, 50, tab="w1:t1")),
                    PanePresent(placed("w1:p2", 50, 0, 50, 50, tab="w1:t1")),
                    alone("w1:p3", "w1:t2"))
        self.edit_tab("code", lambda t: t["root"]["children"].reverse())
        self.handle(LayoutChanged({"w1:p1": Place("w1:t1", 0, 0, 30, 50),
                                   "w1:p2": Place("w1:t1", 30, 0, 70, 50)}),
                    tabs(("w1:t1", "src"), LOGS))
        self.assertEqual(self.app_tabs(), [("src", ("row", "t2", "t1")), ("logs", ("row", "t3"))])

    def test_a_pane_moved_to_another_herdr_tab_moves_in_the_app(self):
        self.handle(tabs(CODE, LOGS), AppPresence(True), alone("w1:p1", "w1:t1"),
                    PanePresent(placed("w1:p2", 0, 0, 50, 50, tab="w1:t2")),
                    PanePresent(placed("w1:p3", 50, 0, 50, 50, tab="w1:t2")))
        self.handle(LayoutChanged({"w1:p3": Place("w1:t1", 50, 0, 50, 50)}))
        terminals = [sorted(b["content"]["terminal"] for b in _leaves(t["root"]).values())
                     for t in self.space()["tabs"]]
        self.assertEqual(terminals, [["t1", "t3"], ["t2"]])

    def test_a_mirror_dragged_to_the_users_own_tab_shows_only_there(self):
        self.handle(tabs(CODE, LOGS), AppPresence(True), alone("w1:p1", "w1:t1"),
                    alone("w1:p2", "w1:t2"))
        version, value = self.core.docs[DOC]
        mirror = value["spaces"][0]["tabs"][1]["root"]["children"].pop()  # t2, out of logs
        value["spaces"][0]["tabs"][1]["root"]["children"].append(dict(USER_BLOCK))
        value["spaces"][0]["tabs"].append({"id": "tbU", "name": "mine", "root": {
            "type": "row", "id": "tbU", "children": [mirror]}})
        self.core.docs[DOC] = (version + 1, value)
        self.handle(alone("w1:p4", "w1:t1"))  # any later sync
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1", "t3")), ("logs", ("row", None)),
                                           ("mine", ("row", "t2"))])
        self.handle(AppPresence(False))  # still not twice once the TUI's arrangement is back
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1", "t3")), ("logs", ("row", None)),
                                           ("mine", ("row", "t2"))])
        self.handle(PaneClosed("w1:p2"))  # and gone with its pane; the user's tab stays
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1", "t3")), ("logs", ("row", None)),
                                           ("mine", ("row",))])

    def test_a_mirror_dragged_to_another_bridge_tab_goes_back_to_its_herdr_tab(self):
        self.handle(tabs(CODE, LOGS), AppPresence(True), alone("w1:p1", "w1:t1"),
                    PanePresent(placed("w1:p2", 0, 0, 50, 50, tab="w1:t2")),
                    PanePresent(placed("w1:p3", 50, 0, 50, 50, tab="w1:t2")))
        version, value = self.core.docs[DOC]
        code, logs = value["spaces"][0]["tabs"]
        code["root"]["children"].append(logs["root"]["children"].pop())  # t3 into code
        self.core.docs[DOC] = (version + 1, value)
        self.handle(tabs(CODE, ("w1:t2", "log")))
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1")), ("log", ("row", "t2", "t3"))])

    def test_the_tui_takes_no_proportions_from_the_users_own_tab(self):
        rects = [("w1:p1", 0, 0, 30, 50), ("w1:p2", 30, 0, 30, 50), ("w1:p3", 60, 0, 40, 50)]
        self.handle(tabs(CODE), *(PanePresent(placed(*r, tab="w1:t1")) for r in rects))
        self.herdr.tab_layouts = [{
            "tab_id": "w1:t1", "workspace_id": "w1",
            "panes": [{"pane_id": p, "rect": {"x": x, "y": y, "width": w, "height": h}}
                      for p, x, y, w, h in rects],
            "splits": [{"id": "a", "direction": "right", "ratio": 0.6,
                        "rect": {"x": 0, "y": 0, "width": 100, "height": 50}},
                       {"id": "b", "direction": "right", "ratio": 0.5,
                        "rect": {"x": 0, "y": 0, "width": 60, "height": 50}}]}]
        version, value = self.core.docs[DOC]  # two of three mirrors into the user's own tab
        code = value["spaces"][0]["tabs"][0]
        moved = code["root"]["children"][:2]
        code["root"]["children"] = code["root"]["children"][2:]
        moved[0]["size"], moved[1]["size"] = {"weight": 0.5}, {"weight": 1.5}
        value["spaces"][0]["tabs"].append({"id": "tbU", "name": "mine", "root": {
            "type": "row", "id": "tbU", "children": moved}})
        self.core.docs[DOC] = (version + 1, value)
        self.handle(TuiPresence(False), AppPresence(True), TuiPresence(True))
        self.assertEqual(self.herdr.resizes, [])

    def test_the_tui_opening_takes_each_tabs_proportions_from_its_own_app_tab(self):
        rects = {"w1:t1": [("w1:p1", 0, 0, 50, 50), ("w1:p2", 50, 0, 50, 50)],
                 "w1:t2": [("w1:p3", 0, 0, 50, 50), ("w1:p4", 50, 0, 50, 50)]}
        self.handle(tabs(CODE, LOGS), *(PanePresent(placed(*r, tab=t))
                                        for t, rs in rects.items() for r in rs))
        self.herdr.tab_layouts = [{
            "tab_id": t, "workspace_id": "w1",
            "panes": [{"pane_id": p, "rect": {"x": x, "y": y, "width": w, "height": h}}
                      for p, x, y, w, h in rs],
            "splits": [{"id": "s", "direction": "right", "ratio": 0.5,
                        "rect": {"x": 0, "y": 0, "width": 100, "height": 50}}]}
            for t, rs in rects.items()]

        def weights(a, b):
            def change(tab):
                tab["root"]["children"][0]["size"] = {"weight": a}
                tab["root"]["children"][1]["size"] = {"weight": b}
            return change
        self.edit_tab("code", weights(0.5, 1.5))
        self.edit_tab("logs", weights(1.5, 0.5))
        self.handle(TuiPresence(False), AppPresence(True), TuiPresence(True))
        self.assertEqual(sorted((p, d) for p, d, _ in self.herdr.resizes),
                         [("w1:p2", "left"), ("w1:p3", "right")])
        self.assertEqual({round(a, 2) for _, _, a in self.herdr.resizes}, {0.25})


def legacy_space(session, *pane_terminals, extra=()):
    """A Space as v0.2.0 / 176baac wrote it: every mirror in one tab `main`."""
    tid = tab_id(session, "w1")
    return {"id": space_id(session, "w1"),
            "name": "Portfolio", "folder": "/work/a", "tabs": [{
                "id": tid, "name": "main", "root": {"type": "row", "id": tid, "children": [
                    {"type": "block", "id": block_id(session, "w1", p), "content": {"terminal": t}}
                    for p, t in pane_terminals] + list(extra)}}]}


class Upgrade(Tabs):
    """A Space written by a bridge that put every herdr tab in one tab `main`."""

    def seed_legacy(self, *pane_terminals, extra=(), blocks=True):
        import json
        sp = legacy_space(self.session, *pane_terminals, extra=extra)
        self.core.docs[DOC] = (3, {"spaces": [sp]})
        state = {"session": self.session, "ids": [sp["id"]]}
        if blocks:
            state["blocks"] = sorted(b["id"] for b in _leaves(sp["tabs"][0]["root"]).values()
                                     if "terminal" in b["content"])
        self.bridge.spaces.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.bridge.spaces.state_path.write_text(json.dumps(state))
        return sp

    def all_blocks(self):
        return sorted(bid for t in self.space()["tabs"] for bid in _leaves(t["root"]))

    def test_a_main_tab_becomes_one_tab_per_herdr_tab(self):
        old = self.seed_legacy(("w1:p1", "t1"), ("w1:p2", "t2"), extra=[dict(USER_BLOCK)])
        self.handle(tabs(CODE, LOGS), alone("w1:p1", "w1:t1"), alone("w1:p2", "w1:t2"))
        self.assertEqual(self.app_tabs(), [("code", ("row", "t1", None)), ("logs", ("row", "t2"))])
        self.assertEqual(self.space()["tabs"][0]["id"], old["tabs"][0]["id"])
        self.assertEqual(self.all_blocks(), sorted({block_id("default", "w1", "w1:p1"),
                                                    block_id("default", "w1", "w1:p2"), "uMOD"}))

    def test_with_the_app_open_nothing_is_duplicated_or_left_over(self):
        self.seed_legacy(("w1:p1", "t1"), ("w1:p2", "t2"), ("w1:p3", "t3"),
                         extra=[dict(USER_BLOCK)])
        self.bridge._spaces_ready = False  # a starting bridge, before every pane is listed
        self.handle(AppPresence(True), tabs(CODE, LOGS), alone("w1:p1", "w1:t1"),
                    alone("w1:p2", "w1:t2"), PanePresent(placed("w1:p3", 50, 0, 50, 50, tab="w1:t1")))
        self.bridge._spaces_ready = True
        self.handle(ListingComplete())
        names = [(n, sorted(map(str, o[1:]))) for n, o in self.app_tabs()]
        self.assertEqual(names, [("code", ["None", "t1", "t3"]), ("logs", ["t2"])])
        self.assertEqual(len(self.all_blocks()), 4)

    def test_adopted_mirrors_move_to_their_tabs_with_the_app_open(self):
        from herdr_bridge.ports import MIRROR_VERSION, MirrorInfo
        self.seed_legacy(("w1:p1", "t7"), ("w1:p2", "t8"), extra=[dict(USER_BLOCK)])
        self.core.leftovers = [MirrorInfo("t7", "a", "w1:p1", True, MIRROR_VERSION),
                               MirrorInfo("t8", "b", "w1:p2", True, MIRROR_VERSION)]
        self.bridge = Bridge(self.herdr, self.core)
        self.bridge._load_leftovers()
        self.handle(AppPresence(True), tabs(CODE, LOGS), alone("w1:p2", "w1:t2"),
                    alone("w1:p1", "w1:t1"), ListingComplete())
        self.assertEqual(self.core.created, [])
        self.assertEqual(self.app_tabs(), [("code", ("row", "t7", None)), ("logs", ("row", "t8"))])
        self.assertEqual(len(self.all_blocks()), 3)


if __name__ == "__main__":
    unittest.main()
