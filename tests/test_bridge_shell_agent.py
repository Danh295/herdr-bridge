"""One mirror per pane across shell -> agent -> shell: the first agent gains a status on the
shell's mirror in place; a different agent replaces it."""
import unittest
from dataclasses import replace

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import ListingComplete, MirrorEnded, PanePresent, StatusChanged
from tests.fakes import AnchorFakeCore, FakeCore, FakeHerdr, play
from tests.test_bridge_shells import shell


def agent(name="claude", status="working", pane_id="w1:p1"):
    return replace(shell(pane_id), agent=name, status=status)


class Setup:
    """A bridge that mirrors one shell pane (w1:p1, mirror t1)."""

    def __init__(self, first=None):
        self.core = FakeCore()
        self.herdr = FakeHerdr([], session="personal")
        self.bridge = Bridge(self.herdr, self.core)
        self.handle(PanePresent(first or shell()))

    def handle(self, *events):
        for e in events:
            self.bridge.handle(e)

    def mirror(self, pane_id="w1:p1"):
        [m] = self.core.by_pane(pane_id)
        return m


class AnAgentStartingInAMirroredShell(unittest.TestCase):
    def setUp(self):
        self.s = Setup()
        self.s.handle(PanePresent(agent("claude", "working")))  # herdr's agent-detected

    def test_keeps_the_mirrors_address_and_shell_name(self):
        self.assertEqual(self.s.bridge.mirrors, {"w1:p1": "t1"})
        self.assertEqual(len(self.s.core.created), 1)
        self.assertEqual(self.s.bridge.tracked["w1:p1"].name, "personal.portfolio.shell")

    def test_announces_its_status_with_that_agent(self):
        self.assertEqual(self.s.core.statuses["t1"], [("working", "claude")])

    def test_its_status_changes_follow(self):
        self.s.handle(StatusChanged("w1:p1", "blocked", "claude"))
        self.assertEqual(self.s.core.statuses["t1"][-1], ("blocked", "claude"))

    def test_when_it_exits_the_mirror_stays_and_is_idle(self):
        self.s.handle(PanePresent(shell()))
        self.assertEqual(self.s.bridge.mirrors, {"w1:p1": "t1"})
        self.assertEqual(self.s.core.statuses["t1"][-1], ("idle", "claude"))

    def test_the_same_agent_again_keeps_the_mirror(self):
        self.s.handle(PanePresent(shell()), StatusChanged("w1:p1", "working", "claude"))
        self.assertEqual(self.s.bridge.mirrors, {"w1:p1": "t1"})
        self.assertEqual(self.s.core.statuses["t1"][-1], ("working", "claude"))

    def test_a_different_agent_replaces_it_named_for_the_new_agent(self):
        self.s.handle(PanePresent(shell()), PanePresent(agent("codex", "working")))
        self.assertEqual(self.s.core.removed, ["t1"])
        m = self.s.mirror()
        self.assertEqual((m.name, m.app, m.state), ("personal.portfolio.codex", "codex", "working"))


class LaterAgentStartsWithoutAnAgentDetectedEvent(unittest.TestCase):
    """herdr's agent-detected fires once per pane; only the status event names later agents."""

    def test_a_first_agent_seen_only_by_its_status_gains_the_status_in_place(self):
        s = Setup()
        s.handle(StatusChanged("w1:p1", "working", "claude"))
        self.assertEqual(s.bridge.mirrors, {"w1:p1": "t1"})
        self.assertEqual(s.core.statuses["t1"], [("working", "claude")])

    def test_a_second_different_agent_is_noticed_and_replaces_the_mirror(self):
        s = Setup()
        s.handle(PanePresent(agent("claude", "working")), StatusChanged("w1:p1", "unknown", None),
                 StatusChanged("w1:p1", "working", "codex"))
        self.assertEqual(s.core.removed, ["t1"])
        m = s.mirror()
        self.assertEqual((m.name, m.app, m.state, m.terminal_id),
                         ("personal.portfolio.codex", "codex", "working", "t-5"))
        self.assertIn("w1:p1", s.herdr.tracked)

    def test_a_status_without_an_agent_name_changes_nothing_on_a_shell_mirror(self):
        s = Setup()
        s.handle(StatusChanged("w1:p1", "working"))
        self.assertEqual(s.core.statuses, {})

    def test_an_agent_pane_whose_agent_is_named_again_keeps_its_mirror(self):
        s = Setup(agent("claude", "idle"))
        s.handle(StatusChanged("w1:p1", "working", "claude"))
        self.assertEqual(s.bridge.mirrors, {"w1:p1": "t1"})
        self.assertEqual(s.core.statuses["t1"], [("working", "claude")])


class ALateAgentDetectedForAnAgentAlreadyGone(unittest.TestCase):
    """herdr's agent-detected can be read against a snapshot taken after the agent left: it
    names the agent with status unknown (docs/FINDINGS.md, ticket 05)."""

    def test_gives_a_live_shell_mirror_no_status(self):
        s = Setup()
        s.handle(StatusChanged("w1:p1", "unknown", "claude"), PanePresent(agent("claude", "unknown")))
        self.assertEqual(s.core.statuses, {})
        self.assertIsNone(s.bridge.tracked["w1:p1"].app)
        self.assertEqual((s.bridge.mirrors, len(s.core.created)), ({"w1:p1": "t1"}, 1))

    def test_does_not_replace_an_idle_mirror_kept_for_another_agent(self):
        s = Setup(agent("claude", "working"))
        s.handle(StatusChanged("w1:p1", "unknown", "claude"), PanePresent(agent("codex", "unknown")))
        self.assertEqual((s.bridge.mirrors, len(s.core.created)), ({"w1:p1": "t1"}, 1))
        self.assertEqual(s.core.statuses["t1"][-1], ("idle", "claude"))

    def test_the_agents_next_real_status_still_gains_it(self):
        s = Setup()
        s.handle(PanePresent(agent("claude", "unknown")), StatusChanged("w1:p1", "working", "claude"))
        self.assertEqual(s.core.statuses["t1"], [("working", "claude")])
        self.assertEqual(s.bridge.mirrors, {"w1:p1": "t1"})


class DismissedMirrorsAndAgentNames(unittest.TestCase):
    def test_a_dismissed_mirror_revives_for_the_agent_its_status_names(self):
        s = Setup(agent("claude", "idle"))
        s.core.end_mirror("t1")  # closed from the app
        s.handle(MirrorEnded("t1", "killed"), StatusChanged("w1:p1", "blocked", "codex"))
        m = s.mirror()
        self.assertEqual((m.name, m.app, m.state), ("personal.portfolio.codex", "codex", "blocked"))
        self.assertEqual(len(s.core.created), 2)


class ARestartedBridgeKeepsAnyLiveMirrorOfAnExistingPane(unittest.TestCase):
    def restart(self, before, after):
        core = AnchorFakeCore()
        play(Bridge(FakeHerdr([before, ListingComplete()], session="personal"), core))
        [(address, spec)] = core.mirrors.items()
        # the first bridge died without its clean stop; a new one starts over the same pane
        bridge = play(Bridge(FakeHerdr([after, ListingComplete()], session="personal"), core))
        self.assertEqual(bridge.mirrors, {"w1:p1": address})
        self.assertEqual(bridge.tracked["w1:p1"].name, spec.name)
        self.assertEqual((len(core.created), core.removed), (1, []))
        return core, address

    def test_a_shell_mirror_whose_pane_now_runs_an_agent_announces_that_agent(self):
        core, address = self.restart(shell(), agent("claude", "blocked"))
        self.assertEqual(core.statuses[address], [("blocked", "claude")])

    def test_an_agent_mirror_whose_pane_is_now_a_shell_is_idle(self):
        core, address = self.restart(agent("claude", "working"), shell())
        self.assertEqual(core.statuses[address], [("idle", "claude")])

    def test_a_shell_mirror_whose_agent_came_and_went_is_idle(self):
        core = AnchorFakeCore()
        play(Bridge(FakeHerdr([shell(), agent("claude", "working"), ListingComplete()],
                              session="personal"), core))
        bridge = play(Bridge(FakeHerdr([shell(), ListingComplete()], session="personal"), core))
        self.assertEqual(core.statuses["t1"][-1], ("idle", "claude"))
        self.assertEqual(bridge.tracked["w1:p1"].app, "claude")

    def test_a_mirror_kept_for_a_different_agent_announces_the_new_one(self):
        core, address = self.restart(agent("claude", "idle"), agent("codex", "working"))
        self.assertEqual(core.statuses[address], [("working", "codex")])


if __name__ == "__main__":
    unittest.main()
