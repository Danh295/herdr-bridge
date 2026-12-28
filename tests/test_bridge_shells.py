"""Shell panes get a mirror too: listed in their Space, never in the Inbox (no status)."""
import unittest
from dataclasses import replace

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import (MIRROR_VERSION, AgentPane, AppPresence, ListingComplete,
                                MirrorEnded, MirrorInfo, PaneClosed, PanePresent, Place, Size,
                                StatusChanged, TuiPresence)
from herdr_bridge.spaces import DOC
from tests.fakes import AnchorFakeCore, FakeCore, FakeHerdr, play
from tests.test_bridge_space_layout import STACKED, outline
from tests.test_bridge_spaces import Case, pane


def shell(pane_id="w1:p1", label="Portfolio", terminal_id="t-5"):
    return AgentPane(pane_id, label, None, "unknown", Size(90, 30), terminal_id=terminal_id)


def run(events, session="personal"):
    core = FakeCore()
    play(Bridge(FakeHerdr(events, session=session), core))
    return core


class ShellPaneGetsAMirror(unittest.TestCase):
    def test_a_shell_pane_gets_a_mirror_with_no_app_or_status_named_shell(self):
        core = run([shell("w4:p2", "herdr setup", "t-9")])

        [m] = core.mirrors.values()
        self.assertEqual(m.name, "personal.herdr-setup.shell")
        self.assertEqual((m.app, m.state), (None, None))
        self.assertEqual((m.pane_id, m.terminal_id, m.size), ("w4:p2", "t-9", Size(90, 30)))

    def test_a_shell_named_like_another_gets_the_next_suffix(self):
        core = run([shell("w1:p1"), shell("w1:p2"), shell("w1:p3")])

        self.assertEqual([m.name for m in core.created], [
            "personal.portfolio.shell", "personal.portfolio.shell-2", "personal.portfolio.shell-3"])

    def test_a_shell_and_an_agent_in_one_pane_list_each_get_their_mirror(self):
        core = run([shell("w1:p1"), AgentPane("w1:p2", "Portfolio", "claude", "working", Size(90, 30))])

        self.assertEqual({m.pane_id: (m.app, m.state) for m in core.mirrors.values()},
                         {"w1:p1": (None, None), "w1:p2": ("claude", "working")})


class NothingPushesAStatusToAShellMirror(unittest.TestCase):
    def assert_no_status(self, core, bridge=None):
        self.assertEqual(core.statuses, {})
        if bridge is not None:
            self.assertTrue(all(t.state is None for t in bridge.tracked.values()))

    def test_not_on_creation(self):
        self.assert_no_status(run([shell()]))

    def test_not_on_the_first_status_report_or_later_ones(self):
        # track_pane announces the pane's current status once: herdr says "unknown" for a shell
        core = run([shell(), StatusChanged("w1:p1", "unknown"), StatusChanged("w1:p1", "idle")])
        self.assert_no_status(core)

    def test_not_when_the_layout_is_read_again(self):
        core = run([shell(), shell(), replace(shell(), inner_size=Size(70, 20))])
        self.assert_no_status(core)
        self.assertEqual(len(core.created), 1)

    def test_not_on_adoption(self):
        core = AnchorFakeCore()
        core.leftovers = [MirrorInfo("t9", "personal.portfolio.shell", "w1:p1", True, MIRROR_VERSION)]
        bridge = play(Bridge(FakeHerdr([shell(), ListingComplete()], session="personal"), core))

        self.assertEqual(bridge.mirrors, {"w1:p1": "t9"})
        self.assert_no_status(core, bridge)


class ARestartedBridgeKeepsALiveShellMirror(unittest.TestCase):
    def test_same_mirror_no_status_no_duplicate_no_orphan(self):
        core = AnchorFakeCore()
        play(Bridge(FakeHerdr([shell(), ListingComplete()], session="personal"), core))
        [(address, spec)] = core.mirrors.items()

        # the first bridge died without its clean stop; a new one starts over the same panes
        bridge = play(Bridge(FakeHerdr([shell(), StatusChanged("w1:p1", "unknown"),
                                        ListingComplete()], session="personal"), core))

        self.assertEqual(bridge.mirrors, {"w1:p1": address})
        self.assertEqual(bridge.tracked["w1:p1"].name, spec.name)
        self.assertEqual(len(core.created), 1)
        self.assertEqual(core.removed, [])
        self.assertEqual(core.statuses, {})


class ADismissedShellMirror(unittest.TestCase):
    def setUp(self):
        from tests.test_bridge_dismissed import Setup
        self.s = Setup(shell())
        self.s.core.end_mirror("t1")  # closed from the app

    def test_a_blocked_or_done_report_does_not_bring_it_back_without_status(self):
        self.s.handle(StatusChanged("w1:p1", "blocked"), StatusChanged("w1:p1", "done"))
        self.assertEqual(len(self.s.core.created), 1)
        self.assertEqual(self.s.bridge.mirrors, {})

    def test_its_log_does_not_promise_blocked_or_done(self):
        with self.assertLogs("herdr_bridge", "INFO") as cm:
            self.s.handle(PanePresent(shell()))
        self.assertNotIn("blocked or done", "\n".join(cm.output))


class ShellBlocksInSpaces(Case):
    def test_a_shell_pane_has_a_block_in_its_workspaces_space(self):
        self.handle(PanePresent(pane("w1:p1")), PanePresent(pane("w1:p2", agent=None, status="unknown")))
        self.assertEqual(self.blocks(self.spaces()["Portfolio"]), ["t1", "t2"])

    def test_a_workspace_with_only_shell_panes_gets_a_space(self):
        self.handle(PanePresent(pane("w2:p1", "w2", "notes", agent=None, status="unknown")))
        self.assertEqual(self.blocks(self.spaces()["notes"]), ["t1"])

    def test_closing_the_shell_pane_removes_its_mirror_and_block(self):
        self.handle(PanePresent(pane("w1:p1")), PanePresent(pane("w1:p2", agent=None, status="unknown")),
                    PaneClosed("w1:p2"))
        self.assertEqual(list(self.core.mirrors), ["t1"])
        self.assertEqual(self.blocks(self.spaces()["Portfolio"]), ["t1"])

    def test_closing_a_shells_only_workspaces_last_pane_removes_its_space(self):
        self.handle(PanePresent(pane("w1:p1")),
                    PanePresent(pane("w2:p1", "w2", "notes", agent=None, status="unknown")),
                    PaneClosed("w2:p1"))
        self.assertEqual(set(self.spaces()), {"Portfolio"})


class SplitsBesideAShell(Case):
    """STACKED: p1 over p2 on the left, p3 tall on the right; here p3 is a shell."""

    def setUp(self):
        super().setUp()
        for pid, x, y, w, h in STACKED:
            agent = None if pid == "w1:p3" else "claude"
            self.handle(PanePresent(replace(pane(pid, agent=agent, status="idle" if agent else "unknown"),
                                            place=Place("w1:t1", x, y, w, h))))
        self.herdr.tab_layouts = [{
            "tab_id": "w1:t1", "workspace_id": "",
            "panes": [{"pane_id": p, "rect": {"x": x, "y": y, "width": w, "height": h}}
                      for p, x, y, w, h in STACKED],
            "splits": [{"id": "root", "direction": "right", "ratio": 64 / 186,
                        "rect": {"x": 0, "y": 0, "width": 186, "height": 50}},
                       {"id": "left", "direction": "down", "ratio": 0.5,
                        "rect": {"x": 0, "y": 0, "width": 64, "height": 50}}]}]

    def make_app_columns_equal(self):
        version, value = self.core.docs[DOC]
        root = value["spaces"][0]["tabs"][0]["root"]
        for child in root["children"]:
            child["size"] = {"weight": 1}
        self.core.docs[DOC] = (version + 1, value)

    def test_the_shells_block_sits_as_in_the_tui(self):
        self.assertEqual(outline(self.spaces()["Portfolio"]["tabs"][0]["root"]),
                         ("row", ("column", "t1", "t2"), "t3"))

    def test_a_split_beside_a_mirrored_shell_takes_the_apps_proportions(self):
        self.make_app_columns_equal()
        self.handle(TuiPresence(False), AppPresence(True), TuiPresence(True))
        [(pane_id, direction, amount)] = self.herdr.resizes
        self.assertEqual(direction, "right")
        self.assertAlmostEqual(amount, 0.5 - 64 / 186, places=3)

    def test_a_split_beside_a_dismissed_shell_keeps_its_ratio(self):
        self.core.end_mirror("t3")  # closed from the app
        self.bridge.handle(MirrorEnded("t3", "killed"))
        self.make_app_columns_equal()
        self.handle(TuiPresence(False), AppPresence(True), TuiPresence(True))
        self.assertNotIn("w1:p3", self.bridge.mirrors)
        self.assertEqual(self.herdr.resizes, [])


if __name__ == "__main__":
    unittest.main()
