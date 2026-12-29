"""Ticket 05: a dismissed mirror made for a shell pane returns when an agent starts there."""
import unittest
from dataclasses import replace

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import (LayoutChanged, PaneClosed, PanePresent, PaneResized, Place, Size,
                                StatusChanged)
from tests.fakes import AnchorFakeCore, FakeHerdr
from tests.test_bridge_shells import shell


def agent(name="claude", status="working", pane_id="w1:p1", terminal_id="t-5"):
    return replace(shell(pane_id, terminal_id=terminal_id), agent=name, status=status)


class Setup:
    """A bridge whose mirror of w1:p1 (t1, made for `first`) was closed from the app."""

    def __init__(self, first=None, close=True):
        self.core = AnchorFakeCore()
        self.herdr = FakeHerdr([], session="personal")
        self.bridge = Bridge(self.herdr, self.core)
        self.core.set_mirror_ended_handler(self.bridge.handle)
        self.handle(PanePresent(first or shell()))
        if close:
            self.core.end_mirror("t1")

    def handle(self, *events):
        for e in events:
            self.bridge.handle(e)

    def created(self):
        return len(self.core.created)

    def mirror(self):
        [m] = self.core.by_pane("w1:p1")
        return m


class ADismissedShellMirror(unittest.TestCase):
    def test_stays_gone_through_layout_size_and_shell_status_events(self):
        s = Setup()
        s.handle(LayoutChanged({"w1:p1": Place("t", 0, 0, 1, 1)}),
                 PaneResized("w1:p1", Size(70, 20)),
                 StatusChanged("w1:p1", "unknown"), StatusChanged("w1:p1", "idle"),
                 StatusChanged("w1:p1", "blocked"), StatusChanged("w1:p1", "done"),
                 PanePresent(shell()))
        self.assertEqual(s.created(), 1)
        self.assertEqual(s.bridge.mirrors, {})

    def test_returns_when_an_agent_starts_named_and_announced_for_it(self):
        s = Setup()
        s.handle(PanePresent(agent("claude", "working")))  # herdr's agent-detected
        m = s.mirror()
        self.assertEqual((m.name, m.app, m.state), ("personal.portfolio.claude", "claude", "working"))
        self.assertEqual(s.bridge.mirrors, {"w1:p1": "t2"})

    def test_returns_attached_to_the_panes_current_terminal(self):
        s = Setup(shell(terminal_id="t-5"))
        s.handle(PanePresent(agent("claude", "working", terminal_id="t-6")))
        self.assertEqual(s.mirror().terminal_id, "t-6")

    def test_returns_at_the_panes_latest_size(self):
        s = Setup()
        s.handle(PaneResized("w1:p1", Size(70, 20)), StatusChanged("w1:p1", "idle", "codex"))
        self.assertEqual(s.mirror().size, Size(70, 20))

    def test_returns_when_a_later_agent_starts_seen_only_from_its_status(self):
        # the pane's first agent came and went before the dismissal: no new agent-detected event
        s = Setup()
        s.handle(StatusChanged("w1:p1", "working", "codex"))
        m = s.mirror()
        self.assertEqual((m.name, m.app, m.state, m.terminal_id),
                         ("personal.portfolio.codex", "codex", "working", "t-5"))

    def test_the_last_status_of_an_agent_leaving_does_not_bring_it_back(self):
        # herdr names the released agent in its last status event (status unknown)
        s = Setup()
        s.handle(StatusChanged("w1:p1", "unknown", "claude"))
        self.assertEqual(s.created(), 1)

    def test_closing_the_pane_clears_the_dismissal(self):
        s = Setup()
        s.handle(PaneClosed("w1:p1"), StatusChanged("w1:p1", "working", "claude"))
        self.assertEqual(s.created(), 1)
        self.assertNotIn("w1:p1", s.bridge.dismissed)


class ADismissedAgentMirror(unittest.TestCase):
    def setUp(self):
        self.s = Setup(agent("claude", "working"))

    def test_its_agent_leaving_as_herdr_reports_it_then_starting_again_brings_it_back(self):
        # herdr's last status event for a released agent still names it
        self.s.handle(StatusChanged("w1:p1", "unknown", "claude"))
        self.assertEqual(self.s.created(), 1)
        self.s.handle(StatusChanged("w1:p1", "working", "claude"))
        self.assertEqual(self.s.created(), 2)

    def test_a_late_agent_detected_for_an_agent_already_gone_does_not_bring_it_back(self):
        # herdr's agent-detected is read against a snapshot taken after the agent left
        self.s.handle(StatusChanged("w1:p1", "unknown", "claude"),
                      PanePresent(agent("claude", "unknown")))
        self.assertEqual(self.s.created(), 1)
        self.s.handle(StatusChanged("w1:p1", "working", "claude"))
        self.assertEqual(self.s.created(), 2)

    def test_its_agent_exiting_keeps_it_gone(self):
        self.s.handle(StatusChanged("w1:p1", "unknown"), PanePresent(shell()))
        self.assertEqual(self.s.created(), 1)

    def test_after_its_agent_exits_the_same_agent_starting_again_brings_it_back(self):
        self.s.handle(StatusChanged("w1:p1", "unknown"), StatusChanged("w1:p1", "working", "claude"))
        m = self.s.mirror()
        self.assertEqual((m.app, m.state), ("claude", "working"))

    def test_after_its_agent_exits_blocked_brings_it_back(self):
        self.s.handle(StatusChanged("w1:p1", "unknown"), StatusChanged("w1:p1", "blocked", "claude"))
        self.assertEqual(self.s.mirror().state, "blocked")

    def test_a_different_agent_starting_brings_it_back_for_that_agent(self):
        self.s.handle(StatusChanged("w1:p1", "working", "codex"))
        m = self.s.mirror()
        self.assertEqual((m.name, m.app, m.state), ("personal.portfolio.codex", "codex", "working"))

    def test_its_agent_exiting_before_the_close_makes_the_same_agent_starting_bring_it_back(self):
        s = Setup(agent("claude", "working"), close=False)
        s.handle(StatusChanged("w1:p1", "unknown"))  # claude exits; the mirror stays (idle)
        s.core.end_mirror("t1")
        s.handle(StatusChanged("w1:p1", "working", "claude"))
        self.assertEqual((s.mirror().app, s.mirror().state), ("claude", "working"))

    def test_its_agent_seen_gone_by_a_snapshot_before_the_close_counts_as_exited(self):
        s = Setup(agent("claude", "working"), close=False)
        s.handle(PanePresent(shell()))
        s.core.end_mirror("t1")
        s.handle(StatusChanged("w1:p1", "working", "claude"))
        self.assertEqual(s.created(), 2)

    def test_its_own_agent_working_or_idle_keeps_it_gone(self):
        self.s.handle(StatusChanged("w1:p1", "working", "claude"), StatusChanged("w1:p1", "idle", "claude"))
        self.assertEqual(self.s.created(), 1)


if __name__ == "__main__":
    unittest.main()
