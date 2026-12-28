"""Ticket 06: a mirror that ends without the bridge asking is a dismissed mirror."""
import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.core_adapter import mirror_end
from herdr_bridge.ports import (AgentPane, AnchorDied, MirrorEnded, PaneClosed, PanePresent, PaneResized, Size,
                                StatusChanged)
from tests.fakes import AnchorFakeCore, FakeHerdr


def pane(pane_id="w1:p1", agent="claude", status="idle", size=(100, 40), label="Portfolio",
         terminal_id="term_1"):
    return AgentPane(pane_id, label, agent, status, Size(*size), terminal_id=terminal_id)


class Setup:
    def __init__(self, *panes):
        self.core = AnchorFakeCore()
        self.herdr = FakeHerdr()
        self.bridge = Bridge(self.herdr, self.core)
        # run() registers the handlers; do it by hand so events can be fed one at a time
        self.core.set_mirror_ended_handler(self.bridge.handle)
        for p in panes:
            self.bridge.handle(PanePresent(p))

    def handle(self, *events):
        for e in events:
            self.bridge.handle(e)


class Dismissal(unittest.TestCase):
    def test_a_mirror_killed_externally_is_not_recreated(self):
        s = Setup(pane())
        s.core.end_mirror("t1")

        self.assertEqual(len(s.core.created), 1)
        self.assertEqual(s.core.mirrors, {})
        self.assertEqual(s.bridge.mirrors, {})

    def test_the_dismissed_mirrors_anchor_is_stopped_and_its_death_does_not_restart_it(self):
        s = Setup(pane())
        s.core.end_mirror("t1")
        self.assertEqual(s.core.anchors, {})

        s.core.set_anchor_died_handler(lambda a: s.handle(AnchorDied(a)))
        s.core.on_anchor_died("t1")  # its hc attach ends with the terminal

        self.assertEqual(s.core.anchors, {})
        self.assertEqual(len(s.core.created), 1)

    def test_the_finished_terminal_is_cleaned_up(self):
        class Finished(AnchorFakeCore):
            def end_mirror(self, address):  # a killed terminal lingers as finished until removed
                spec = self.mirrors.pop(address)
                self.finished = {address: spec}
                self.on_mirror_ended(MirrorEnded(address, "killed"))

            def remove_mirror(self, address):
                self.removed.append(address)
                self.finished.pop(address)

        s = Setup()
        s.core = Finished()
        s.bridge = Bridge(s.herdr, s.core)
        s.core.set_mirror_ended_handler(s.bridge.handle)
        s.handle(PanePresent(pane()))
        s.core.end_mirror("t1")

        self.assertEqual(s.core.removed, ["t1"])
        self.assertEqual(s.core.finished, {})

    def test_a_failing_cleanup_of_the_ended_terminal_is_not_fatal(self):
        s = Setup(pane())
        s.core.remove_mirror = lambda a: (_ for _ in ()).throw(RuntimeError("not_found"))
        s.core.end_mirror("t1")
        s.handle(StatusChanged("w1:p1", "blocked"))

        self.assertEqual(len(s.core.created), 2)

    def test_status_working_idle_or_unknown_keeps_it_dismissed(self):
        s = Setup(pane(status="working"))
        s.core.end_mirror("t1")
        s.handle(StatusChanged("w1:p1", "idle"), StatusChanged("w1:p1", "working"),
                 StatusChanged("w1:p1", "unknown"))

        self.assertEqual(len(s.core.created), 1)
        self.assertEqual(s.core.statuses, {})

    def test_blocked_recreates_the_mirror_and_its_anchor(self):
        s = Setup(pane(status="working", size=(88, 48)))
        s.core.end_mirror("t1")
        s.handle(PaneResized("w1:p1", Size(90, 50)), StatusChanged("w1:p1", "blocked"))

        [first, second] = s.core.created
        self.assertEqual((second.name, second.pane_id, second.app, second.state, second.size),
                         (first.name, "w1:p1", "claude", "blocked", Size(90, 50)))
        self.assertEqual(s.core.anchors, {"t2": Size(90, 50)})
        self.assertEqual(s.bridge.mirrors, {"w1:p1": "t2"})

    def test_a_revived_mirror_attaches_to_the_panes_real_terminal(self):
        s = Setup(pane(status="working", terminal_id="term_a1"))
        s.core.end_mirror("t1")
        s.handle(StatusChanged("w1:p1", "blocked"))

        self.assertEqual(s.core.created[-1].terminal_id, "term_a1")

    def test_done_recreates_the_mirror(self):
        s = Setup(pane(status="working"))
        s.core.end_mirror("t1")
        s.handle(StatusChanged("w1:p1", "done"))

        self.assertEqual(s.core.created[-1].state, "done")

    def test_a_revived_mirror_follows_status_again_and_can_be_dismissed_again(self):
        s = Setup(pane())
        s.core.end_mirror("t1")
        s.handle(StatusChanged("w1:p1", "blocked"), StatusChanged("w1:p1", "working"))
        self.assertEqual(s.core.statuses, {"t2": [("working", "claude")]})

        s.core.end_mirror("t2")
        s.handle(StatusChanged("w1:p1", "idle"))
        self.assertEqual(len(s.core.created), 2)
        s.handle(StatusChanged("w1:p1", "done"))
        self.assertEqual(len(s.core.created), 3)

    def test_the_pane_stays_tracked_for_status_while_dismissed(self):
        s = Setup(pane())
        s.core.end_mirror("t1")

        self.assertEqual(s.herdr.tracked, {"w1:p1"})

    def test_the_pane_announced_again_does_not_revive_unless_blocked_or_done(self):
        s = Setup(pane(status="working"))
        s.core.end_mirror("t1")
        s.handle(PanePresent(pane(status="working")), PanePresent(pane(status="idle")),
                 PanePresent(pane(agent=None, status="unknown")))
        self.assertEqual(len(s.core.created), 1)

        s.handle(PanePresent(pane(status="blocked")))
        self.assertEqual(len(s.core.created), 2)

    def test_closing_the_pane_clears_the_dismissal_and_leaves_nothing_behind(self):
        s = Setup(pane())
        s.core.end_mirror("t1")
        s.handle(PaneClosed("w1:p1"))

        self.assertEqual(s.herdr.tracked, set())
        self.assertEqual(s.core.anchors, {})
        s.handle(StatusChanged("w1:p1", "blocked"))  # stale event for a gone pane
        self.assertEqual(len(s.core.created), 1)

        s.handle(PanePresent(pane(status="idle")))  # a new pane with the same id starts fresh
        self.assertEqual(len(s.core.created), 2)

    def test_a_mirror_the_bridge_removed_itself_is_not_a_dismissal(self):
        s = Setup(pane())
        s.handle(PaneClosed("w1:p1"))
        s.core.end_mirror("t1")  # core reports the end of what the bridge asked to remove

        s.handle(PanePresent(pane(status="blocked")))
        self.assertEqual(len(s.core.created), 2)  # a fresh pane, mirrored normally

    def test_the_end_of_an_unknown_terminal_is_ignored(self):
        s = Setup(pane())
        s.handle(MirrorEnded("t99"))

        self.assertEqual(s.bridge.mirrors, {"w1:p1": "t1"})

    def test_the_real_agent_is_never_touched_and_other_panes_keep_their_mirrors(self):
        s = Setup(pane("w1:p1"), pane("w1:p2", label="x"))
        s.core.end_mirror("t1")

        self.assertEqual(s.bridge.mirrors, {"w1:p2": "t2"})
        self.assertEqual(set(s.core.anchors), {"t2"})

    def test_run_registers_and_unregisters_the_handler(self):
        core = AnchorFakeCore()
        bridge = Bridge(FakeHerdr([pane()]), core)
        seen = []
        orig = core.set_mirror_ended_handler
        core.set_mirror_ended_handler = lambda h: (seen.append(h is not None), orig(h))
        bridge.run()

        self.assertEqual(seen, [True, False])


class MirrorEndParsing(unittest.TestCase):
    def line(self, kind, terminal="t18", data=None):
        import json
        return json.dumps({"jsonrpc": "2.0", "method": "event", "params": {
            "data": data or {}, "seq": 5, "terminal": terminal, "type": kind}})

    def test_a_kill_from_an_app_says_killed(self):
        # data as hc sent it for an `hc kill` (docs/FINDINGS.md, ticket 06)
        data = {"exit_code": None, "finished_ms": 1, "reason": "killed", "signal": 1}
        self.assertEqual(mirror_end(self.line("finished", data=data)),
                         MirrorEnded("t18", "killed", None))

    def test_a_mirror_that_exited_by_itself_says_exited_with_its_code(self):
        self.assertEqual(mirror_end(self.line("finished", data={"exit_code": 1})),
                         MirrorEnded("t18", "exited", 1))
        self.assertEqual(mirror_end(self.line("finished")), MirrorEnded("t18", "exited", None))

    def test_removed_names_the_terminal(self):
        self.assertEqual(mirror_end(self.line("removed")), MirrorEnded("t18", "removed", None))

    def test_other_events_and_noise_are_ignored(self):
        for kind in ("created", "foreground", "status", "title"):
            self.assertIsNone(mirror_end(self.line(kind)))
        self.assertIsNone(mirror_end("not json"))
        self.assertIsNone(mirror_end('{"id":2,"result":{}}'))
        self.assertIsNone(mirror_end('{"method":"heartbeat","params":{}}'))


if __name__ == "__main__":
    unittest.main()


class CleanStopWithDismissedMirrors(unittest.TestCase):
    def test_clean_stop_releases_the_status_tracking_of_dismissed_panes(self):
        s = Setup(pane("w1:p1"), pane("w1:p2", label="other"))
        s.core.end_mirror("t1")  # w1:p1 dismissed: still tracked for revival
        self.assertIn("w1:p1", s.herdr.tracked)

        s.bridge._clean_stop()

        self.assertEqual(s.herdr.tracked, set())
        self.assertEqual(s.core.mirrors, {})

    def test_no_revival_after_a_clean_stop(self):
        s = Setup(pane())
        s.core.end_mirror("t1")
        s.bridge._clean_stop()

        s.handle(StatusChanged("w1:p1", "blocked"))

        self.assertEqual(len(s.core.created), 1)
