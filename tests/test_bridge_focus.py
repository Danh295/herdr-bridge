"""Size follows the laptop focus: the bridge tells every mirror its TUI pane's size and which
laptop screen is in front; leftovers from an older bridge are replaced (fake ports)."""
import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.focus import FocusWatcher, focus_of
from herdr_bridge.ports import (MIRROR_VERSION, AgentPane, FocusChanged, ListingComplete, MirrorInfo, PaneResized,
                                Size)
from tests.fakes import AnchorFakeCore, FakeHerdr, play


def pane(pane_id="w1:p1", size=(88, 48)):
    return AgentPane(pane_id, "Portfolio", "claude", "idle", Size(*size))


def run(events, leftovers=()):
    core = AnchorFakeCore()
    core.leftovers = list(leftovers)
    bridge = play(Bridge(FakeHerdr(events), core))
    return bridge, core


class BridgeView(unittest.TestCase):
    def test_a_new_mirror_is_told_its_tui_size(self):
        _, core = run([pane()])
        self.assertEqual(core.views, {"t1": [(Size(88, 48), None)]})

    def test_focus_changes_reach_every_mirror(self):
        _, core = run([pane("w1:p1"), pane("w1:p2", (40, 20)), FocusChanged("app"),
                       FocusChanged("app"), FocusChanged("tui")])
        self.assertEqual(core.views["t1"][1:], [(None, "app"), (None, "tui")])
        self.assertEqual(core.views["t2"][1:], [(None, "app"), (None, "tui")])

    def test_a_mirror_made_after_a_focus_change_gets_the_focus_too(self):
        _, core = run([FocusChanged("tui"), pane()])
        self.assertEqual(core.views, {"t1": [(Size(88, 48), "tui")]})

    def test_a_pane_resize_sends_the_new_tui_size(self):
        _, core = run([pane(), FocusChanged("tui"), PaneResized("w1:p1", Size(60, 30))])
        self.assertEqual(core.views["t1"][-1], (Size(60, 30), "tui"))
        self.assertEqual(core.anchors["t1"], Size(60, 30))

    def test_an_adopted_mirror_is_told_its_tui_size(self):
        _, core = run([pane(), ListingComplete()],
                      [MirrorInfo("t9", "x.old.claude", "w1:p1", True, "3")])
        self.assertEqual(core.created, [])
        self.assertEqual(core.views, {"t9": [(Size(88, 48), None)]})

    def test_a_leftover_from_an_older_bridge_is_replaced_not_adopted(self):
        bridge, core = run([pane(), ListingComplete()],
                           [MirrorInfo("t9", "x.old.claude", "w1:p1", True, "")])
        self.assertEqual(core.removed, ["t9"])
        self.assertEqual(len(core.created), 1)
        self.assertEqual(core.created[0].labels["mirror_version"], "3")
        self.assertEqual(bridge.mirrors, {"w1:p1": "t1"})

    def test_a_version_2_leftover_attaching_by_agent_is_replaced_once(self):
        bridge, core = run([pane(), ListingComplete()],
                           [MirrorInfo("t9", "x.old.claude", "w1:p1", True, "2")])
        self.assertEqual(core.removed, ["t9"])
        self.assertEqual([m.labels["mirror_version"] for m in core.created], ["3"])
        self.assertEqual(bridge.mirrors, {"w1:p1": "t1"})


class StubWatcher:
    def __init__(self, running=None):
        self.running = running
        self.app_reported = None

    def app_running(self):
        return self.running

    def start(self, *handlers):
        pass

    def stop(self):
        pass


class WithFocusDetection(unittest.TestCase):
    def run_bridge(self, events, watcher=None):
        core = AnchorFakeCore()
        bridge = play(Bridge(FakeHerdr(events), core, focus_watcher=watcher or StubWatcher()))
        return bridge, core

    def test_no_anchors_the_mirror_owns_the_size(self):
        bridge, core = self.run_bridge([pane(), PaneResized("w1:p1", Size(60, 30))])
        self.assertEqual(core.anchors, {})
        self.assertEqual(core.views["t1"][-1], (Size(60, 30), None))

    def test_a_space_write_opens_no_grace_that_could_take_an_open_phone_for_the_app(self):
        from herdr_bridge.ports import AppPresence
        other = AgentPane("w2:p1", "Other", "claude", "idle", Size(80, 40))
        _, core = self.run_bridge([FocusChanged("tui"), AppPresence(True), pane(), other])
        self.assertEqual(core.graces, [])

    def test_only_mirrors_whose_space_changed_wait_for_the_app_to_catch_up(self):
        from herdr_bridge.ports import AppPresence
        other = AgentPane("w2:p1", "Other", "claude", "idle", Size(80, 40))
        _, core = self.run_bridge([FocusChanged("tui"), pane("w1:p1"), other, AppPresence(True),
                                   pane("w1:p2")])
        self.assertEqual(core.expected, [("t1", True), ("t3", True)])
        _, early = self.run_bridge([AppPresence(True), pane()])
        self.assertEqual(early.expected, [("t1", True)])  # also before any focus is known

    def test_a_mirror_adopted_with_the_app_closed_waits_for_nothing(self):
        core = AnchorFakeCore()
        core.leftovers = [MirrorInfo("t9", "x.old.claude", "w1:p1", True, MIRROR_VERSION)]
        play(Bridge(FakeHerdr([pane()]), core, focus_watcher=StubWatcher(running=False)))
        self.assertEqual(core.expected, [("t9", False)])

    def test_the_app_quitting_ends_the_wait(self):
        from herdr_bridge.ports import AppPresence
        _, core = self.run_bridge([FocusChanged("tui"), AppPresence(True), pane(),
                                   AppPresence(False)])
        self.assertEqual(core.expected, [("t1", True), ("t1", False)])
        _, closed = self.run_bridge([FocusChanged("tui"), pane()])
        self.assertEqual(closed.expected, [])

    def test_the_app_launching_opens_a_grace_on_every_mirror(self):
        from herdr_bridge.ports import AppPresence
        _, core = self.run_bridge([FocusChanged("tui"), pane("w1:p1"), pane("w1:p2"),
                                   AppPresence(True)])
        self.assertIn(("t1", 8.0), core.graces)
        self.assertIn(("t2", 8.0), core.graces)
        _, quiet = self.run_bridge([pane("w1:p1"), AppPresence(True)])
        self.assertEqual(quiet.graces, [])  # no focus known: mirrors follow the outer size

    def test_an_app_already_running_at_start_keeps_its_arrangement_from_the_first_sync(self):
        watcher = StubWatcher(running=True)
        bridge, _ = self.run_bridge([pane()], watcher)
        self.assertTrue(bridge.app_open)
        self.assertTrue(watcher.app_reported)


class Watcher(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.front = "com.googlecode.iterm2"
        self.seen = []
        self.w = FocusWatcher(front=lambda: self.front, settle=1.0, clock=lambda: self.now)

    def poll(self, at, front=None):
        self.now = at
        if front is not None:
            self.front = front
        self.w.poll(self.seen.append)

    def test_maps_the_desktop_app_to_app_and_anything_else_to_tui(self):
        self.assertEqual(focus_of("dev.herdr.app"), "app")
        self.assertEqual(focus_of("com.googlecode.iterm2"), "tui")
        self.assertEqual(focus_of("com.google.Chrome"), "tui")
        self.assertIsNone(focus_of(None))

    def test_first_reading_is_reported_at_once(self):
        self.poll(0)
        self.assertEqual(self.seen, ["tui"])

    def test_a_change_is_reported_once_it_has_settled(self):
        self.poll(0)
        self.poll(0.5, "dev.herdr.app")
        self.poll(1.0)
        self.assertEqual(self.seen, ["tui"])
        self.poll(1.6)
        self.assertEqual(self.seen, ["tui", "app"])
        self.poll(2.0)
        self.assertEqual(self.seen, ["tui", "app"])

    def test_a_brief_switch_is_not_reported(self):
        self.poll(0)
        self.poll(0.5, "dev.herdr.app")
        self.poll(1.0, "com.googlecode.iterm2")
        self.poll(3.0)
        self.assertEqual(self.seen, ["tui"])

    def test_desktop_app_start_and_quit_are_reported_at_once(self):
        running = [False]
        apps = []
        w = FocusWatcher(front=lambda: None, app_running=lambda: running[0], clock=lambda: 0,
                         slow_every=1)
        w.poll(self.seen.append, apps.append)
        running[0] = True
        w.poll(self.seen.append, apps.append)
        w.poll(self.seen.append, apps.append)
        running[0] = None  # can't tell: nothing reported
        w.poll(self.seen.append, apps.append)
        running[0] = False
        w.poll(self.seen.append, apps.append)
        self.assertEqual(apps, [False, True, False])

    def test_unknown_front_app_is_ignored(self):
        self.front = None
        self.poll(0)
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
