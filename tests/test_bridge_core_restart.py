"""herdr-core restarting (an update, a crash) ends the bridge's connection to it. The bridge waits
for it to come back, then takes up its live mirrors again as a starting bridge does (ticket 08)."""
import logging
import unittest
from dataclasses import replace

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import (AppPresence, MirrorEnded, MirrorInfo, PaneClosed, Size,
                                StatusChanged)
from herdr_bridge.spaces import DOC
from tests.fakes import FakeCore, StreamingHerdr, start, wait_until
from tests.test_bridge_shell_agent import agent
from tests.test_bridge_shells import shell

RETRY = 0.02


def blocks(core):
    """Every block's terminal address in the Spaces doc."""
    return blocks_of(core.docs.get(DOC, (0, None))[1])


def blocks_of(value):
    out = []

    def walk(node):
        if isinstance(node, dict):
            content = node.get("content")
            if isinstance(content, dict) and content.get("terminal"):
                out.append(content["terminal"])
            for child in node.get("children") or []:
                walk(child)
    for space in (value or {}).get("spaces", []):
        for tab in space.get("tabs", []):
            walk(tab.get("root"))
    return out


class Running:
    """A running bridge over two panes: claude in w1:p1 (mirror t1), a shell in w1:p2 (t2)."""

    def __init__(self, test, panes=None):
        self.core = FakeCore()
        self.herdr = StreamingHerdr(panes or [agent("claude", "working", "w1:p1"), shell("w1:p2")])
        self.stopped = []
        self.bridge = Bridge(self.herdr, self.core, core_retry=RETRY,
                             on_stopping=lambda: self.stopped.append(True))
        self.thread = start(self.bridge)
        test.addCleanup(self.stop)
        assert wait_until(lambda: len(self.bridge.mirrors) == len(self.herdr.panes))
        assert wait_until(lambda: sorted(blocks(self.core)) == sorted(self.bridge.mirrors.values()))

    def stop(self):
        self.herdr.close()
        self.thread.join(5)

    def lose_core(self):
        self.core.lose_connection()
        assert wait_until(lambda: not self.bridge.mirrors)  # it no longer holds them

    def core_back(self):
        relists = self.herdr.relists
        self.core.down = False
        assert wait_until(lambda: self.herdr.relists > relists)

    def end_in_gap(self, address):
        """A mirror that ends while herdr-core is away: hc keeps it as finished."""
        spec = self.core.mirrors.pop(address)
        self.core.leftovers.append(MirrorInfo(address, spec.name, spec.pane_id, False,
                                              spec.labels["mirror_version"], spec.app))


class AfterHerdrCoreComesBack(unittest.TestCase):
    def setUp(self):
        self.r = Running(self)

    def test_live_mirrors_keep_their_addresses(self):
        self.r.lose_core()
        self.r.core_back()
        self.assertTrue(wait_until(lambda: self.r.bridge.mirrors == {"w1:p1": "t1", "w1:p2": "t2"}))
        self.assertEqual((len(self.r.core.created), self.r.core.removed), (2, []))

    def test_live_mirrors_are_never_removed_while_it_is_away(self):
        self.r.lose_core()
        self.r.stop()  # herdr stops before herdr-core is back: nothing it could remove
        self.assertEqual(set(self.r.core.mirrors), {"t1", "t2"})

    def test_a_pane_opened_meanwhile_is_mirrored(self):
        self.r.lose_core()
        self.r.herdr.panes["w1:p3"] = shell("w1:p3")
        self.r.herdr.send(shell("w1:p3"))  # announced while herdr-core is away
        self.r.core_back()
        self.assertTrue(wait_until(lambda: "w1:p3" in self.r.bridge.mirrors))
        self.assertTrue(wait_until(lambda: len(blocks(self.r.core)) == 3))

    def test_a_pane_closed_meanwhile_loses_its_mirror_and_block(self):
        self.r.lose_core()
        del self.r.herdr.panes["w1:p2"]
        self.r.herdr.send(PaneClosed("w1:p2"))
        self.r.core_back()
        self.assertTrue(wait_until(lambda: "t2" in self.r.core.removed))
        self.assertEqual(self.r.bridge.mirrors, {"w1:p1": "t1"})
        self.assertTrue(wait_until(lambda: blocks(self.r.core) == ["t1"]))

    def test_its_status_follows_the_pane_again(self):
        self.r.lose_core()
        self.r.core_back()
        self.assertTrue(wait_until(lambda: "w1:p1" in self.r.bridge.mirrors))
        self.r.herdr.send(StatusChanged("w1:p1", "blocked", "claude"))
        self.assertTrue(wait_until(
            lambda: self.r.core.statuses.get("t1", [None])[-1] == ("blocked", "claude")))

    def test_a_mirror_closed_from_the_app_afterwards_is_dismissed(self):
        self.r.lose_core()
        self.r.core_back()
        self.assertTrue(wait_until(lambda: len(self.r.bridge.mirrors) == 2))
        self.r.core.end_mirror("t1")  # the new subscription reports it
        self.assertTrue(wait_until(lambda: "w1:p1" in self.r.bridge.dismissed))
        self.assertTrue(wait_until(lambda: blocks(self.r.core) == ["t2"]))


class AMirrorThatEndsWhileHerdrCoreIsAway(unittest.TestCase):
    """Any mirror end the bridge didn't ask for is a dismissal (brief decision F)."""

    def setUp(self):
        self.r = Running(self)
        self.r.lose_core()

    def test_is_dismissed_and_leaves_no_dead_block(self):
        self.r.end_in_gap("t1")
        self.r.core_back()
        self.assertTrue(wait_until(lambda: "t1" in self.r.core.removed))
        self.assertTrue(wait_until(lambda: blocks(self.r.core) == ["t2"]))
        self.assertEqual(self.r.bridge.mirrors, {"w1:p2": "t2"})
        self.assertIn("w1:p1", self.r.bridge.dismissed)
        self.assertEqual(len(self.r.core.created), 2)  # not recreated

    def test_one_removed_outright_is_dismissed_too(self):
        del self.r.core.mirrors["t2"]
        self.r.core_back()
        self.assertTrue(wait_until(lambda: blocks(self.r.core) == ["t1"]))
        self.assertIn("w1:p2", self.r.bridge.dismissed)

    def test_comes_back_like_any_dismissed_mirror(self):
        self.r.end_in_gap("t1")
        self.r.core_back()
        self.assertTrue(wait_until(lambda: "w1:p1" in self.r.bridge.dismissed))
        self.r.herdr.send(StatusChanged("w1:p1", "blocked", "claude"))
        self.assertTrue(wait_until(lambda: "w1:p1" in self.r.bridge.mirrors))

    def test_whose_pane_closed_too_leaves_nothing_behind(self):
        self.r.end_in_gap("t1")
        del self.r.herdr.panes["w1:p1"]
        self.r.herdr.send(PaneClosed("w1:p1"))
        self.r.core_back()
        self.assertTrue(wait_until(lambda: blocks(self.r.core) == ["t2"]))
        self.assertNotIn("w1:p1", self.r.bridge.dismissed)
        self.assertNotIn("w1:p1", self.r.herdr.tracked)


class AMirrorDismissedBeforeHerdrCoreWentAway(unittest.TestCase):
    def test_stays_dismissed(self):
        r = Running(self)
        r.core.end_mirror("t2")
        assert wait_until(lambda: "w1:p2" in r.bridge.dismissed)
        r.lose_core()
        r.core_back()
        self.assertTrue(wait_until(lambda: r.bridge.mirrors == {"w1:p1": "t1"}))
        self.assertIn("w1:p2", r.bridge.dismissed)
        self.assertEqual(len(r.core.created), 2)

    def test_is_forgotten_if_its_pane_closes_meanwhile(self):
        r = Running(self)
        r.core.end_mirror("t2")
        assert wait_until(lambda: "w1:p2" in r.bridge.dismissed)
        r.lose_core()
        del r.herdr.panes["w1:p2"]
        r.herdr.send(PaneClosed("w1:p2"))
        r.core_back()
        self.assertTrue(wait_until(lambda: r.bridge.mirrors == {"w1:p1": "t1"}))
        self.assertNotIn("w1:p2", r.bridge.dismissed)
        self.assertNotIn("w1:p2", r.herdr.tracked)


class TheSpacesWhileTakingUpMirrorsAgain(unittest.TestCase):
    """Until herdr has listed every pane again, no block of a mirror not taken up yet goes, so
    a re-adoption doesn't rebuild the Space block by block (and lose the app's arrangement)."""

    def check(self, app_open):
        r = Running(self, [shell("w1:p1"), shell("w1:p2"), shell("w1:p3")])
        if app_open:
            r.herdr.send(AppPresence(True))
        r.lose_core()
        writes = len(r.core.doc_writes)
        r.core_back()
        self.assertTrue(wait_until(lambda: len(r.bridge.mirrors) == 3))
        wait_until(lambda: False, 5 * RETRY)
        for _, value in r.core.doc_writes[writes:]:
            self.assertEqual(sorted(blocks_of(value)), ["t1", "t2", "t3"])

    def test_keep_every_block_while_the_app_runs(self):
        self.check(app_open=True)

    def test_keep_every_block_without_the_app(self):
        self.check(app_open=False)


class ADismissedAgentMirrorWhoseAgentIsDone(unittest.TestCase):
    """It returns when its agent next becomes blocked or done; herdr listing the pane again, or
    the bridge reading its status again, is not that."""

    def setUp(self):
        self.r = Running(self, [agent("claude", "done", "w1:p1"), shell("w1:p2")])

    def settle(self):
        wait_until(lambda: False, 10 * RETRY)

    def test_stays_dismissed_after_herdr_core_comes_back(self):
        self.r.core.end_mirror("t1")
        assert wait_until(lambda: "w1:p1" in self.r.bridge.dismissed)
        self.r.lose_core()
        self.r.core_back()
        self.settle()
        self.assertIn("w1:p1", self.r.bridge.dismissed)
        self.assertEqual(self.r.bridge.mirrors, {"w1:p2": "t2"})

    def test_that_ended_while_it_was_away_stays_dismissed_when_its_status_is_read_again(self):
        self.r.lose_core()
        self.r.end_in_gap("t1")
        self.r.core_back()
        self.r.herdr.send(StatusChanged("w1:p1", "done"))  # what track_pane reads afterwards
        self.settle()
        self.assertIn("w1:p1", self.r.bridge.dismissed)
        self.assertEqual(len(self.r.core.created), 2)

    def test_returns_when_it_works_and_is_done_again(self):
        self.r.core.end_mirror("t1")
        self.r.herdr.send(StatusChanged("w1:p1", "working", "claude"),
                          StatusChanged("w1:p1", "done", "claude"))
        self.assertTrue(wait_until(lambda: "w1:p1" in self.r.bridge.mirrors))

    def test_returns_when_it_works_and_is_done_again_while_herdr_core_is_away(self):
        self.r.core.end_mirror("t1")
        assert wait_until(lambda: "w1:p1" in self.r.bridge.dismissed)
        self.r.lose_core()
        self.r.herdr.send(StatusChanged("w1:p1", "working", "claude"),
                          StatusChanged("w1:p1", "done", "claude"))
        wait_until(lambda: False, 5 * RETRY)  # both handled while herdr-core is still away
        self.r.core_back()  # herdr lists the pane again: done, as when it was dismissed
        self.assertTrue(wait_until(lambda: "w1:p1" in self.r.bridge.mirrors))


class HerdrCoreGoingAgainBeforeEveryMirrorIsTakenUp(unittest.TestCase):
    def test_a_mirror_that_ends_then_is_still_dismissed(self):
        r = Running(self)
        r.lose_core()
        r.herdr.hold_relist = True  # herdr is slow to list the panes again
        r.core_back()
        r.core.lose_connection()  # and herdr-core goes again meanwhile
        r.end_in_gap("t1")
        r.herdr.hold_relist = False
        r.core_back()
        self.assertTrue(wait_until(lambda: r.bridge.mirrors == {"w1:p2": "t2"}))
        self.assertTrue(wait_until(lambda: "w1:p1" in r.bridge.dismissed))
        self.assertEqual(len(r.core.created), 2)


class ADismissedPaneResizedWhileHerdrCoreIsAway(unittest.TestCase):
    def test_returns_at_its_new_size(self):
        r = Running(self)
        r.core.end_mirror("t2")
        assert wait_until(lambda: "w1:p2" in r.bridge.dismissed)
        r.lose_core()
        r.herdr.panes["w1:p2"] = replace(shell("w1:p2"), inner_size=Size(40, 12))
        r.core_back()
        wait_until(lambda: False, 5 * RETRY)
        r.herdr.send(StatusChanged("w1:p2", "working", "codex"))  # an agent starts there
        self.assertTrue(wait_until(lambda: "w1:p2" in r.bridge.mirrors))
        self.assertEqual(r.core.created[-1].size, Size(40, 12))


class WhileHerdrCoreStaysAway(unittest.TestCase):
    def setUp(self):
        self.r = Running(self)

    def test_it_retries_at_a_steady_pace_and_logs_little(self):
        with self.assertLogs("herdr_bridge", "DEBUG") as logs:
            self.r.lose_core()
            wait_until(lambda: False, 30 * RETRY)
        tries = self.r.core.reconnects
        self.assertGreaterEqual(len(tries), 10)
        self.assertLessEqual(len(tries), 31)
        gaps = [b - a for a, b in zip(tries, tries[1:])]
        self.assertGreaterEqual(min(gaps), RETRY * 0.9)  # never faster than the pace
        loud = [r for r in logs.records if r.levelname not in ("DEBUG",)]
        self.assertLessEqual(len(loud), 2, [r.getMessage() for r in loud])

    def test_it_says_it_is_still_waiting_now_and_then(self):
        self.r.bridge.core_wait_log = 10 * RETRY
        with self.assertLogs("herdr_bridge", "INFO") as logs:
            self.r.lose_core()
            wait_until(lambda: False, 35 * RETRY)
        waiting = [r for r in logs.records if "still waiting" in r.getMessage()]
        self.assertTrue(1 <= len(waiting) <= 4, len(waiting))

    def test_it_stops_cleanly_when_herdr_does(self):
        self.r.lose_core()
        self.r.stop()
        self.assertFalse(self.r.thread.is_alive())
        self.assertEqual(self.r.stopped, [True])

    def test_pane_events_meanwhile_make_no_herdr_core_calls(self):
        self.r.lose_core()
        with self.assertLogs("herdr_bridge", "WARNING") as logs:
            self.r.herdr.send(shell("w1:p3"), StatusChanged("w1:p1", "blocked", "claude"),
                              PaneClosed("w1:p2"), MirrorEnded("t1", "killed"))
            wait_until(lambda: False, 5 * RETRY)
            logging.getLogger("herdr_bridge").warning("end")  # (no assertNoLogs on 3.9)
        self.assertEqual([r.getMessage() for r in logs.records], ["end"])


if __name__ == "__main__":
    unittest.main()
