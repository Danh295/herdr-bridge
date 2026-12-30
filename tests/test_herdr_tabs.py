"""herdr's tabs reach the bridge as TabsChanged: at start, on tab events and on the re-read."""
import unittest

from herdr_bridge.herdr_adapter import EventTranslator, tabs_from_snapshot
from herdr_bridge.ports import Tab, TabsChanged

# `session.snapshot` tabs as herdr 0.9.x gives them (trimmed); numbers are the tab order.
SNAPSHOT = {"tabs": [
    {"tab_id": "w1:t3", "workspace_id": "w1", "number": 2, "label": "logs"},
    {"tab_id": "w1:t1", "workspace_id": "w1", "number": 1, "label": "code"},
    {"tab_id": "w2:t1", "workspace_id": "w2", "number": 1, "label": "1"}]}
CODE, LOGS, OTHER = Tab("w1:t1", "w1", "code", 1), Tab("w1:t3", "w1", "logs", 2), \
    Tab("w2:t1", "w2", "1", 1)


class FromSnapshot(unittest.TestCase):
    def test_tabs_come_in_herdrs_order(self):
        self.assertEqual(tabs_from_snapshot(SNAPSHOT), (CODE, LOGS, OTHER))

    def test_a_bridge_limited_to_one_workspace_sees_only_its_tabs(self):
        self.assertEqual(tabs_from_snapshot(SNAPSHOT, "w2"), (OTHER,))


class TabEvents(unittest.TestCase):
    def setUp(self):
        self.now = (CODE, LOGS)
        self.t = EventTranslator(lambda: [], lambda: self.now)

    def test_the_startup_tabs_are_announced_once(self):
        self.assertEqual(self.t.seed_tabs(self.now), [TabsChanged((CODE, LOGS))])
        self.assertEqual(self.t.seed_tabs(self.now), [])

    def test_tab_events_announce_the_tabs_again(self):
        self.t.seed_tabs(self.now)
        for kind in ("tab_created", "tab_renamed", "tab_moved", "tab_closed"):
            self.now = self.now[::-1] if kind == "tab_moved" else self.now + (Tab(
                kind, "w1", kind, len(self.now) + 1),)
            self.assertEqual(self.t.translate({"event": kind, "data": {}}),
                             [TabsChanged(self.now)], kind)

    def test_the_periodic_reread_notices_a_renamed_tab(self):
        self.t.seed_tabs(self.now)
        renamed = (CODE, Tab("w1:t3", "w1", "errors", 2))
        self.assertEqual(self.t.resync([], renamed), [TabsChanged(renamed)])
        self.assertEqual(self.t.resync([], renamed), [])


if __name__ == "__main__":
    unittest.main()
