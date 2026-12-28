import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import AgentPane, PaneClosed, Size
from tests.fakes import FakeCore, FakeHerdr, play


def pane(pane_id="w1:p1", label="Portfolio", agent="claude", status="blocked", size=(177, 50),
         terminal_id=""):
    return AgentPane(pane_id, label, agent, status, Size(*size), terminal_id=terminal_id)


def run(events, session="personal"):
    core = FakeCore()
    play(Bridge(FakeHerdr(events, session=session), core))
    return core


class AgentPanePresentAtStart(unittest.TestCase):
    def test_gets_one_mirror_named_labelled_sized_and_announcing_status(self):
        core = run([pane("w4:p7", "herdr setup", "claude", "blocked", (88, 48), "t-77")])

        [m] = core.mirrors.values()
        self.assertEqual(m.name, "personal.herdr-setup.claude")
        self.assertEqual(m.labels, {"source": "herdr-tui", "herdr_session": "personal",
                                    "herdr_pane": "w4:p7", "mirror_version": "3"})
        self.assertEqual(m.size, Size(88, 48))
        self.assertEqual(m.pane_id, "w4:p7")
        self.assertEqual((m.app, m.state), ("claude", "blocked"))
        self.assertEqual(m.terminal_id, "t-77")  # the mirror attaches to the pane's terminal

    def test_the_real_bridge_never_takes_over_the_panes_attach_slot(self):
        core = run([pane()])

        [m] = core.mirrors.values()
        self.assertFalse(m.takeover)  # a test bridge must not lose the race to it either way

    def test_a_workspace_limited_test_bridge_takes_over_the_attach_slot(self):
        herdr = FakeHerdr([pane()], session="personal")
        herdr.workspace_id = "w1"
        core = FakeCore()
        play(Bridge(herdr, core))

        [m] = core.mirrors.values()
        self.assertTrue(m.takeover)

    def test_non_agent_panes_get_no_mirror(self):
        core = run([pane("w7:p1", agent=None, status="unknown"), pane("w7:p2", agent="agy")])

        self.assertEqual([m.pane_id for m in core.mirrors.values()], ["w7:p2"])

    def test_unknown_status_is_announced_as_idle(self):
        core = run([pane(status="unknown")])

        [m] = core.mirrors.values()
        self.assertEqual(m.state, "idle")

    def test_herdr_states_are_announced_as_is(self):
        for status in ("working", "blocked", "done", "idle"):
            with self.subTest(status=status):
                [m] = run([pane(status=status)]).mirrors.values()
                self.assertEqual(m.state, status)

    def test_a_mirror_that_fails_to_start_does_not_stop_the_others(self):
        class FlakyCore(FakeCore):
            def create_mirror(self, spec):
                if spec.pane_id == "w1:p1":
                    raise RuntimeError("spawn_failed")
                return super().create_mirror(spec)

        core = FlakyCore()
        play(Bridge(FakeHerdr([pane("w1:p1"), pane("w2:p1", label="other")]), core))

        self.assertEqual([m.pane_id for m in core.mirrors.values()], ["w2:p1"])


class PaneLifecycle(unittest.TestCase):
    def test_a_pane_that_becomes_an_agent_pane_later_gets_a_mirror(self):
        core = run([pane("w1:p2", agent=None, status="unknown"), pane("w1:p2", agent="claude")])

        [m] = core.mirrors.values()
        self.assertEqual((m.pane_id, m.app), ("w1:p2", "claude"))

    def test_a_plain_shell_pane_gets_no_mirror(self):
        core = run([pane("w1:p2", agent=None, status="unknown")])

        self.assertEqual(core.mirrors, {})

    def test_closing_a_pane_removes_its_mirror(self):
        core = run([pane("w1:p1"), pane("w1:p2", label="other"), PaneClosed("w1:p1")])

        self.assertEqual([m.pane_id for m in core.mirrors.values()], ["w1:p2"])

    def test_closing_an_unmirrored_pane_is_harmless(self):
        core = run([pane("w1:p2", agent=None, status="unknown"), PaneClosed("w1:p2"),
                    PaneClosed("w9:p9")])

        self.assertEqual(core.mirrors, {})

    def test_agent_exiting_keeps_the_mirror(self):
        core = run([pane("w1:p1"), pane("w1:p1", agent=None, status="unknown")])

        self.assertEqual([m.pane_id for m in core.mirrors.values()], ["w1:p1"])

    def test_agent_restarted_in_the_same_pane_reuses_its_mirror(self):
        core = run([pane("w1:p1"), pane("w1:p1", agent=None, status="unknown"),
                    pane("w1:p1", agent="claude", status="working")])

        self.assertEqual(len(core.created), 1)
        self.assertEqual(len(core.mirrors), 1)

    def test_a_pane_announced_twice_gets_one_mirror(self):
        core = run([pane("w1:p1"), pane("w1:p1")])

        self.assertEqual(len(core.created), 1)

    def test_pane_closed_then_reopened_under_the_same_id_gets_a_fresh_mirror(self):
        core = run([pane("w1:p1"), PaneClosed("w1:p1"), pane("w1:p1")])

        self.assertEqual(len(core.created), 2)
        self.assertEqual(len(core.mirrors), 1)

    def test_a_failed_removal_does_not_stop_the_bridge_and_is_not_retried_forever(self):
        class StubbornCore(FakeCore):
            def remove_mirror(self, address):
                raise RuntimeError("hc is down")

        core = StubbornCore()
        play(Bridge(FakeHerdr([pane("w1:p1"), PaneClosed("w1:p1"), pane("w2:p1", label="x")]), core))

        self.assertEqual(len(core.created), 2)

    def test_a_mirror_that_failed_to_start_is_retried_when_the_pane_is_announced_again(self):
        class FlakyOnce(FakeCore):
            fail = True

            def create_mirror(self, spec):
                if self.fail:
                    self.fail = False
                    raise RuntimeError("spawn_failed")
                return super().create_mirror(spec)

        core = FlakyOnce()
        play(Bridge(FakeHerdr([pane("w1:p1"), pane("w1:p1")]), core))

        self.assertEqual(len(core.mirrors), 1)


class MirrorNames(unittest.TestCase):
    def names(self, core):
        return [m.name for m in core.created]

    def test_same_workspace_and_agent_get_distinct_names(self):
        core = run([pane("w1:p1"), pane("w1:p2")])

        self.assertEqual(self.names(core), ["personal.portfolio.claude", "personal.portfolio.claude-2"])

    def test_a_third_collision_gets_the_next_suffix(self):
        core = run([pane("w1:p1"), pane("w1:p2"), pane("w1:p3")])

        self.assertEqual(self.names(core)[2], "personal.portfolio.claude-3")

    def test_suffixed_names_still_fit_in_32_characters(self):
        long = "a" * 40
        core = run([pane("w1:p1", label=long), pane("w1:p2", label=long)])

        self.assertTrue(all(len(n) <= 32 for n in self.names(core)))
        self.assertEqual(len(set(self.names(core))), 2)

    def test_a_closed_panes_name_can_be_reused(self):
        core = run([pane("w1:p1"), PaneClosed("w1:p1"), pane("w1:p2")])

        self.assertEqual(self.names(core), ["personal.portfolio.claude", "personal.portfolio.claude"])

    def test_the_name_of_a_kept_mirror_stays_taken_after_its_agent_exits(self):
        core = run([pane("w1:p1"), pane("w1:p1", agent=None, status="unknown"), pane("w1:p2")])

        self.assertEqual(self.names(core), ["personal.portfolio.claude", "personal.portfolio.claude-2"])

    def test_a_different_agent_in_the_same_pane_replaces_the_mirror_under_its_new_name(self):
        core = run([pane("w1:p1", agent="claude"), pane("w1:p1", agent="codex", status="working")])

        [m] = core.mirrors.values()
        self.assertEqual((m.name, m.app, m.state), ("personal.portfolio.codex", "codex", "working"))
        self.assertEqual(self.names(core), ["personal.portfolio.claude", "personal.portfolio.codex"])

    def test_the_same_agent_restarting_keeps_its_mirror(self):
        core = run([pane("w1:p1", agent="claude"), pane("w1:p1", agent=None, status="unknown"),
                    pane("w1:p1", agent="claude")])

        self.assertEqual(self.names(core), ["personal.portfolio.claude"])

    def test_mirrors_from_different_sessions_get_different_names(self):
        names = {run([pane()], session=s).created[0].name for s in ("personal", "work")}

        self.assertEqual(names, {"personal.portfolio.claude", "work.portfolio.claude"})

if __name__ == "__main__":
    unittest.main()
