"""While the desktop app is open, a bridge Space keeps the app's own arrangement: only blocks of
mirrors that came or went change (spaces.keep_arrangement / merge_spaces(keep=True))."""
import unittest

from herdr_bridge.spaces import keep_arrangement, merge_spaces


def block(bid, terminal, **extra):
    return dict({"type": "block", "id": bid, "content": {"terminal": terminal}}, **extra)


APP_ROOT = {  # the app's arrangement: a stacked pair, with weights the user dragged
    "type": "row", "id": "tb1", "children": [
        block("pA", "t1", size={"weight": 1.4}),
        {"type": "column", "id": "user-split", "size": {"weight": 0.6}, "children": [
            block("pB", "t2", size={"weight": 0.5}),
            block("pC", "t3", size={"weight": 1.5})]}]}

TUI_ROOT = {  # the TUI's arrangement of the same three: side by side
    "type": "row", "id": "tb1", "children": [block("pA", "t1"), block("pB", "t2"),
                                            block("pC", "t3")]}


class KeepArrangement(unittest.TestCase):
    def test_same_mirrors_keep_the_app_tree_exactly(self):
        self.assertEqual(keep_arrangement(APP_ROOT, TUI_ROOT), APP_ROOT)

    def test_a_new_mirror_is_added_at_the_end_of_the_root(self):
        wanted = dict(TUI_ROOT, children=TUI_ROOT["children"] + [block("pD", "t4")])
        root = keep_arrangement(APP_ROOT, wanted)
        self.assertEqual(root["children"][:2], APP_ROOT["children"])
        self.assertEqual(root["children"][2], block("pD", "t4"))

    def test_a_gone_mirror_is_removed_and_its_split_collapses(self):
        wanted = dict(TUI_ROOT, children=[block("pA", "t1"), block("pC", "t3")])
        root = keep_arrangement(APP_ROOT, wanted)
        self.assertEqual(root["children"], [block("pA", "t1", size={"weight": 1.4}),
                                            block("pC", "t3", size={"weight": 0.6})])

    def test_a_replaced_mirror_keeps_its_place_with_the_new_address(self):
        wanted = dict(TUI_ROOT, children=[block("pA", "t1"), block("pB", "t9"),
                                          block("pC", "t3")])
        root = keep_arrangement(APP_ROOT, wanted)
        self.assertEqual(root["children"][1]["children"][0], block("pB", "t9",
                                                                   size={"weight": 0.5}))

    def test_the_users_own_mod_blocks_stay(self):
        app = dict(APP_ROOT, children=APP_ROOT["children"] + [
            {"type": "block", "id": "mine", "content": {"mod": "files"}}])
        root = keep_arrangement(app, TUI_ROOT)
        self.assertIn({"type": "block", "id": "mine", "content": {"mod": "files"}},
                      root["children"])

    def test_a_terminal_the_bridge_did_not_make_stays_where_it_is(self):
        app = dict(APP_ROOT, children=[block("app1", "t8")] + APP_ROOT["children"])
        wanted = dict(TUI_ROOT, children=[block("pA", "t1"), block("pC", "t3")])
        root = keep_arrangement(app, wanted, ours={"pA", "pB", "pC"})
        self.assertEqual([c["id"] for c in root["children"]], ["app1", "pA", "pC"])

    def test_a_mirror_the_app_gave_a_block_of_its_own_is_not_added_twice(self):
        app = dict(APP_ROOT, children=[APP_ROOT["children"][1], block("app1", "t1")])
        root = keep_arrangement(app, TUI_ROOT, ours={"pA", "pB", "pC"})
        self.assertEqual([c["id"] for c in root["children"]], ["user-split", "pA"])

    def test_all_gone_but_one_still_leaves_a_row_root(self):
        wanted = dict(TUI_ROOT, children=[block("pB", "t2"), block("pE", "t5")])
        root = keep_arrangement(APP_ROOT, wanted)
        self.assertEqual(root["type"], "row")
        self.assertEqual(root["id"], "tb1")
        self.assertEqual([c["id"] for c in root["children"]], ["pB", "pE"])


class MergeKeep(unittest.TestCase):
    def space(self, root):
        return {"id": "sp1", "name": "W", "folder": "/w", "tabs": [{"id": "tb1", "name": "main",
                                                                   "root": root}]}

    def test_keep_preserves_the_app_tree_and_without_it_the_tui_wins(self):
        doc = {"spaces": [self.space(APP_ROOT)]}
        desired = {"sp1": self.space(TUI_ROOT)}
        kept = merge_spaces(doc, desired, {"sp1"}, keep=True)
        self.assertEqual(kept["spaces"][0]["tabs"][0]["root"], APP_ROOT)
        rewritten = merge_spaces(doc, desired, {"sp1"})
        self.assertEqual(rewritten["spaces"][0]["tabs"][0]["root"], TUI_ROOT)

    def test_keep_still_creates_new_spaces_from_the_tui(self):
        merged = merge_spaces({"spaces": []}, {"sp1": self.space(TUI_ROOT)}, set(), keep=True)
        self.assertEqual(merged["spaces"][0]["tabs"][0]["root"], TUI_ROOT)


if __name__ == "__main__":
    unittest.main()
