"""herdr-core restarting (an update, a crash) ends the bridge's connection to it. The bridge waits
for it to come back, then takes up its live mirrors again as a starting bridge does (ticket 08)."""
import logging
import unittest
from dataclasses import replace

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import MirrorEnded, MirrorInfo, PaneClosed, StatusChanged
from herdr_bridge.spaces import DOC
from tests.fakes import FakeCore, StreamingHerdr, start, wait_until
from tests.test_bridge_shell_agent import agent
from tests.test_bridge_shells import shell

RETRY = 0.02


def blocks(core):
    """Every block's terminal address in the Spaces doc."""
    out = []

    def walk(node):
        if isinstance(node, dict):
            content = node.get("content")
            if isinstance(content, dict) and content.get("terminal"):
                out.append(content["terminal"])
            for child in node.get("children") or []:
                walk(child)
    for space in (core.docs.get(DOC, (0, None))[1] or {}).get("spaces", []):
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
