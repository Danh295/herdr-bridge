"""tests/live/compare.py: what counts as the app matching herdr."""
import unittest

from herdr_bridge.spaces import block_id, space_id
from tests.live.compare import compare

SNAPSHOT = {
    "workspaces": [{"workspace_id": "w1", "label": "Work"}],
    "tabs": [{"tab_id": "w1:t2", "workspace_id": "w1", "label": "logs", "number": 2},
             {"tab_id": "w1:t1", "workspace_id": "w1", "label": "code", "number": 1}],
    "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1"}, {"pane_id": "w1:p2", "tab_id": "w1:t2"}],
}
LIVE = {"w1:p1": "t1", "w1:p2": "t2"}


def tab(name, *panes):
    return {"name": name, "root": {"type": "row", "children": [
        {"type": "block", "id": block_id("s", "w1", p), "content": {"terminal": t}}
        for p, t in panes]}}


def matches(*tabs, live=LIVE):
    doc = {"spaces": [{"id": space_id("s", "w1"), "tabs": list(tabs)}]}
    (_, want, got), = compare("s", SNAPSHOT, doc, live)
    return want == got


class Compare(unittest.TestCase):
    CODE, LOGS = tab("code", ("w1:p1", "t1")), tab("logs", ("w1:p2", "t2"))

    def test_the_same_tabs_match_and_the_users_own_are_ignored(self):
        self.assertTrue(matches(self.CODE, self.LOGS, {"name": "mine", "root": None}))

    def test_squeezed_reordered_renamed_or_missing_tabs_differ(self):
        for tabs in ([tab("main", ("w1:p1", "t1"), ("w1:p2", "t2"))], [self.LOGS, self.CODE],
                     [self.CODE, tab("main", ("w1:p2", "t2"))], [self.CODE], []):
            self.assertFalse(matches(*tabs), tabs)

    def test_a_block_whose_mirror_is_gone_differs(self):
        self.assertFalse(matches(self.CODE, self.LOGS, live={"w1:p1": "t1"}))
