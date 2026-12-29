"""Ticket 07: adoption at start, clean stop, crash cleanup (fake ports)."""
import os
import socket
import tempfile
import threading
import time
import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import (MIRROR_VERSION, AgentPane, ListingComplete, MirrorInfo,
                                PaneClosed, PanePresent, Size, SocketClosed)
from herdr_bridge.core_adapter import HcConnect, unlink_if_unowned
from tests.fakes import AnchorFakeCore, FakeHerdr, play


def pane(pane_id="w1:p1", agent="claude", status="blocked", label="Portfolio", size=(88, 48)):
    return AgentPane(pane_id, label, agent, status if agent else "unknown", Size(*size))


def leftover(address, pane_id="w1:p1", live=True, name="x.old.claude", version=MIRROR_VERSION):
    return MirrorInfo(address, name, pane_id, live, version)


def start(events, leftovers=(), other_sessions=None, elsewhere=()):
    """Run a bridge over `events` with leftover mirrors in core; clean stop is skipped so the
    state after adoption can be inspected."""
    core = AnchorFakeCore()
    core.leftovers = list(leftovers)
    core.leftover_sessions = other_sessions or {}
    herdr = FakeHerdr(events)
    herdr.elsewhere = set(elsewhere)
    bridge = play(Bridge(herdr, core))
    return bridge, herdr, core


class Adoption(unittest.TestCase):
    def test_a_live_leftover_for_an_existing_agent_pane_is_adopted_not_recreated(self):
        bridge, herdr, core = start([pane(status="working"), ListingComplete()],
                                    [leftover("t9")])

        self.assertEqual(core.created, [])
        self.assertEqual(core.removed, [])
        self.assertEqual(bridge.mirrors, {"w1:p1": "t9"})
        self.assertEqual(bridge.tracked["w1:p1"].name, "x.old.claude")

    def test_an_adopted_mirror_is_anchored_tracked_and_gets_the_current_status(self):
        bridge, herdr, core = start([pane(status="working", size=(80, 24)), ListingComplete()],
                                    [leftover("t9")])

        self.assertEqual(core.anchors, {"t9": Size(80, 24)})
        self.assertEqual(herdr.tracked, {"w1:p1"})
        self.assertEqual(core.statuses, {"t9": [("working", "claude")]})

    def test_a_finished_leftover_is_removed_and_its_pane_gets_a_new_mirror(self):
        bridge, _, core = start([pane(), ListingComplete()], [leftover("t9", live=False)])

        self.assertEqual(core.removed, ["t9"])
        self.assertEqual(len(core.created), 1)
        self.assertEqual(list(bridge.mirrors.values()), ["t1"])

    def test_a_leftover_whose_pane_is_gone_is_removed_at_listing_complete(self):
        _, _, core = start([pane("w1:p1"), ListingComplete()],
                           [leftover("t8", "w1:p1"), leftover("t9", "w7:p7")])

        self.assertEqual(core.removed, ["t9"])

    def test_nothing_is_removed_before_the_listing_is_complete(self):
        _, _, core = start([pane("w1:p1")], [leftover("t9", "w7:p7")])

        self.assertEqual(core.removed, [])

    def test_a_leftover_whose_pane_is_now_a_shell_is_adopted(self):
        bridge, _, core = start([pane(agent=None), ListingComplete()], [leftover("t9")])

        self.assertEqual(core.removed, [])
        self.assertEqual(core.created, [])
        self.assertEqual(bridge.mirrors, {"w1:p1": "t9"})

    def test_duplicates_for_one_pane_keep_one_and_remove_the_rest(self):
        bridge, _, core = start([pane(), ListingComplete()],
                                [leftover("t7"), leftover("t8"), leftover("t9")])

        self.assertEqual(bridge.mirrors, {"w1:p1": "t7"})
        self.assertEqual(sorted(core.removed), ["t8", "t9"])
        self.assertEqual(core.created, [])

    def test_missing_mirrors_are_created_as_usual(self):
        bridge, _, core = start([pane("w1:p1"), pane("w1:p2", label="other"), ListingComplete()],
                                [leftover("t9", "w1:p1")])

        self.assertEqual(bridge.mirrors["w1:p1"], "t9")
        self.assertEqual(len(core.created), 1)
        self.assertEqual(core.created[0].pane_id, "w1:p2")

    def test_a_new_name_does_not_collide_with_a_leftover_not_yet_adopted(self):
        _, _, core = start([pane("w1:p2"), pane("w1:p1"), ListingComplete()],
                           [leftover("t9", "w1:p1", name="default.portfolio.claude")])

        self.assertEqual(core.created[0].name, "default.portfolio.claude-2")

    def test_other_sessions_mirrors_are_never_touched(self):
        bridge, _, core = start([pane(), ListingComplete()],
                                [leftover("t5", "w1:p1"), leftover("t6", "w9:p9", live=False)],
                                other_sessions={"t5": "other", "t6": "other"})

        self.assertEqual(core.removed, [])
        self.assertEqual(len(core.created), 1)  # t5 is not ours, so the pane gets its own mirror
        self.assertNotIn("t5", bridge.mirrors.values())

    def test_a_leftover_of_a_pane_outside_the_scope_is_left_alone(self):
        _, _, core = start([pane("w1:p1"), ListingComplete()], [leftover("t9", "w5:p1")],
                           elsewhere=["w5:p1"])

        self.assertEqual(core.removed, [])

    def test_an_unreadable_leftover_listing_just_means_no_adoption(self):
        core = AnchorFakeCore()
        core.session_mirrors = lambda session: 1 / 0
        play(Bridge(FakeHerdr([pane(), ListingComplete()]), core))

        self.assertEqual(len(core.created), 1)

    def test_an_adopted_mirror_is_removed_when_its_pane_closes(self):
        bridge, herdr, core = start([pane(), ListingComplete(), PaneClosed("w1:p1")],
                                    [leftover("t9")])

        self.assertEqual(core.removed, ["t9"])
        self.assertEqual(bridge.mirrors, {})
        self.assertEqual(core.anchors, {})


class CleanStop(unittest.TestCase):
    def test_socket_closed_removes_mirrors_stops_anchors_and_untracks(self):
        core = AnchorFakeCore()
        herdr = FakeHerdr([pane("w1:p1"), pane("w1:p2", label="b"), ListingComplete()])
        bridge = Bridge(herdr, core)
        bridge.run()  # events end with SocketClosed

        self.assertEqual(core.mirrors, {})
        self.assertEqual(sorted(core.removed), ["t1", "t2"])
        self.assertEqual(core.anchors, {})
        self.assertEqual(herdr.tracked, set())
        self.assertEqual(bridge.mirrors, {})

    def test_an_adopted_mirror_is_removed_on_stop_too(self):
        core = AnchorFakeCore()
        core.leftovers = [leftover("t9")]
        Bridge(FakeHerdr([pane(), ListingComplete()]), core).run()

        self.assertEqual(core.removed, ["t9"])
        self.assertEqual(core.anchors, {})

    def test_stop_makes_run_return_and_cleans_up(self):
        core = AnchorFakeCore()
        gate = threading.Event()

        class Herdr(FakeHerdr):
            def events(self):
                yield PanePresent(pane())
                gate.wait(5)  # the socket stays open until the test is done
                yield SocketClosed()

        bridge = Bridge(Herdr(), core)
        t = threading.Thread(target=bridge.run)
        t.start()
        end = time.time() + 5
        while not core.mirrors and time.time() < end:
            time.sleep(0.01)
        bridge.stop()
        t.join(5)
        gate.set()

        self.assertFalse(t.is_alive())
        self.assertEqual(core.mirrors, {})
        self.assertEqual(core.anchors, {})

    def test_announces_the_stop_before_removing_anything(self):
        core = AnchorFakeCore()
        seen = []
        Bridge(FakeHerdr([pane()]), core, on_stopping=lambda: seen.append(list(core.mirrors))).run()
        self.assertEqual(seen, [["t1"]])
        self.assertEqual(core.mirrors, {})

    def test_a_failing_removal_does_not_stop_the_rest(self):
        core = AnchorFakeCore()
        real = core.remove_mirror

        def remove(address):
            if address == "t1":
                raise RuntimeError("hc down")
            real(address)

        core.remove_mirror = remove
        Bridge(FakeHerdr([pane("w1:p1"), pane("w1:p2", label="b")]), core).run()

        self.assertEqual(core.removed, ["t2"])
        self.assertEqual(core.anchors, {})

    def test_a_restart_after_a_crash_ends_with_the_same_mirror_set(self):
        # the first run "crashes": played without clean stop, leaving its mirrors behind
        core = AnchorFakeCore()
        events = [pane("w1:p1"), pane("w1:p2", label="b"), ListingComplete()]
        first = play(Bridge(FakeHerdr(events), core))
        before = dict(first.mirrors)
        core.anchors.clear()  # the crashed bridge's anchors died with it
        second = play(Bridge(FakeHerdr(events), core))

        self.assertEqual(second.mirrors, before)
        self.assertEqual(len(core.created), 2)  # nothing new was made
        self.assertEqual(set(core.anchors), set(before.values()))


class ControlSocketCleanup(unittest.TestCase):
    def sock_path(self):
        d = tempfile.mkdtemp(prefix="hb")
        self.addCleanup(lambda: [os.unlink(os.path.join(d, f)) for f in os.listdir(d)] and os.rmdir(d))
        return os.path.join(d, "a.sock")

    def test_a_socket_nothing_listens_on_is_removed(self):
        path = self.sock_path()
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(path)
        srv.close()  # the file stays, as after a SIGKILL

        self.assertTrue(unlink_if_unowned(path))
        self.assertFalse(os.path.exists(path))

    def test_a_socket_a_live_mirror_listens_on_is_kept(self):
        path = self.sock_path()
        srv = socket.socket(socket.AF_UNIX)
        self.addCleanup(srv.close)
        srv.bind(path)
        srv.listen(1)

        self.assertFalse(unlink_if_unowned(path))
        self.assertTrue(os.path.exists(path))

    def test_a_missing_socket_is_fine(self):
        self.assertFalse(unlink_if_unowned(self.sock_path()))


class SessionMirrorsFilter(unittest.TestCase):
    def test_only_terminals_with_both_labels_are_reported(self):
        core = HcConnect.__new__(HcConnect)
        mine = {"source": "herdr-tui", "herdr_session": "s", "herdr_pane": "w1:p1"}
        core.list_mirrors = lambda labels, include_finished=True: [
            {"address": "t1", "name": "a", "state": "live", "labels": mine},
            {"address": "t2", "name": "b", "state": "finished", "labels": mine},
            {"address": "t3", "name": "c", "state": "live",
             "labels": dict(mine, herdr_session="other")},
            {"address": "t4", "name": "d", "state": "live", "labels": {"herdr_session": "s"}},
            {"address": "t5", "name": "e", "state": "live"}]

        self.assertEqual(core.session_mirrors("s"), [MirrorInfo("t1", "a", "w1:p1", True),
                                                     MirrorInfo("t2", "b", "w1:p1", False)])

    def test_the_app_of_the_status_it_announces_is_reported(self):
        core = HcConnect.__new__(HcConnect)
        mine = {"source": "herdr-tui", "herdr_session": "s", "herdr_pane": "w1:p1"}
        core.list_mirrors = lambda labels, include_finished=True: [
            {"address": "t1", "state": "live", "labels": mine,
             "status": {"app": "claude", "state": "idle"}},
            {"address": "t2", "state": "live", "labels": mine, "status": None}]

        self.assertEqual([m.app for m in core.session_mirrors("s")], ["claude", None])


if __name__ == "__main__":
    unittest.main()
