import json
import os
import socket
import tempfile
import unittest
from unittest import mock

from herdr_bridge.bridge import Bridge
from herdr_bridge.control import control_path
from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import status_event
from herdr_bridge.ports import AgentPane, PaneClosed, PanePresent, Size, StatusChanged
from tests.fakes import FakeCore, FakeHerdr, play


def pane(pane_id="w1:p1", agent="claude", status="blocked"):
    return AgentPane(pane_id, "Portfolio", agent, status, Size(100, 40))


def run(events, core=None):
    core = core or FakeCore()
    herdr = FakeHerdr(events)
    play(Bridge(herdr, core))
    return herdr, core


class StatusFollowsTheTui(unittest.TestCase):
    def test_a_status_change_is_pushed_to_the_mirror_with_its_app(self):
        _, core = run([pane(status="idle"), StatusChanged("w1:p1", "working")])

        self.assertEqual(core.statuses, {"t1": [("working", "claude")]})

    def test_working_blocked_done_idle_map_one_to_one_and_unknown_is_idle(self):
        _, core = run([pane(status="idle"), StatusChanged("w1:p1", "working"),
                       StatusChanged("w1:p1", "blocked"), StatusChanged("w1:p1", "done"),
                       StatusChanged("w1:p1", "idle"), StatusChanged("w1:p1", "working"),
                       StatusChanged("w1:p1", "unknown")])

        self.assertEqual([s for s, _ in core.statuses["t1"]],
                         ["working", "blocked", "done", "idle", "working", "idle"])

    def test_a_status_equal_to_what_the_mirror_already_shows_is_not_pushed_again(self):
        _, core = run([pane(status="blocked"), StatusChanged("w1:p1", "blocked")])

        self.assertEqual(core.statuses, {})

    def test_panes_created_after_start_are_tracked_too(self):
        herdr, core = run([pane("w1:p1"), PanePresent(pane("w1:p2", agent="codex", status="idle")),
                           StatusChanged("w1:p2", "done")])

        self.assertEqual(core.statuses, {"t2": [("done", "codex")]})
        self.assertEqual(herdr.tracked, {"w1:p1", "w1:p2"})

    def test_a_shell_pane_is_tracked_too(self):
        herdr, core = run([pane("w1:p1", agent=None, status="unknown")])

        self.assertEqual(herdr.tracked, {"w1:p1"})
        self.assertEqual(core.statuses, {})

    def test_no_updates_after_the_pane_closes_and_it_is_untracked(self):
        herdr, core = run([pane(), PaneClosed("w1:p1"), StatusChanged("w1:p1", "working")])

        self.assertEqual(core.statuses, {})
        self.assertEqual(herdr.tracked, set())

    def test_status_for_an_untracked_pane_is_ignored(self):
        _, core = run([pane("w1:p1"), StatusChanged("w9:p9", "working")])

        self.assertEqual(core.statuses, {})

    def test_a_different_agent_replaces_the_mirror_and_tracking_follows(self):
        herdr, core = run([pane(agent="claude", status="idle"),
                           PanePresent(pane(agent="codex", status="idle")),
                           StatusChanged("w1:p1", "working")])

        self.assertEqual(core.statuses, {"t2": [("working", "codex")]})
        self.assertEqual(herdr.tracked, {"w1:p1"})

    def test_the_agent_exiting_to_a_shell_re_announces_the_mirror_as_idle(self):
        _, core = run([pane(status="working"), PanePresent(pane(agent=None, status="unknown"))])

        self.assertEqual(core.statuses, {"t1": [("idle", "claude")]})

    def test_the_agent_exiting_while_the_mirror_is_idle_pushes_nothing(self):
        _, core = run([pane(status="idle"), PanePresent(pane(agent=None, status="unknown"))])

        self.assertEqual(core.statuses, {})

    def test_the_same_agent_restarting_pushes_its_status(self):
        _, core = run([pane(status="working"), PanePresent(pane(agent=None, status="unknown")),
                       PanePresent(pane(agent="claude", status="blocked"))])

        self.assertEqual(core.statuses["t1"], [("idle", "claude"), ("blocked", "claude")])

    def test_a_failed_push_is_not_fatal_and_is_retried_by_the_next_change(self):
        class Flaky(FakeCore):
            fail = True

            def set_status(self, address, pane_id, state, app):
                if self.fail:
                    self.fail = False
                    raise OSError("mirror not listening")
                super().set_status(address, pane_id, state, app)

        _, core = run([pane(status="idle"), StatusChanged("w1:p1", "working"),
                       StatusChanged("w1:p1", "working")], Flaky())

        self.assertEqual(core.statuses, {"t1": [("working", "claude")]})


class StatusEventParsing(unittest.TestCase):
    def test_a_per_pane_message_becomes_a_status_changed(self):
        msg = {"event": "pane.agent_status_changed",
               "data": {"agent": "claude", "agent_status": "blocked", "pane_id": "w4:p1"}}

        self.assertEqual(status_event("w4:p1", msg), StatusChanged("w4:p1", "blocked", "claude"))

    def test_a_per_pane_message_naming_no_agent_has_none(self):
        msg = {"event": "pane.agent_status_changed",
               "data": {"agent": None, "agent_status": "unknown", "pane_id": "w4:p1"}}

        self.assertEqual(status_event("w4:p1", msg), StatusChanged("w4:p1", "unknown", None))

    def test_other_messages_are_ignored(self):
        self.assertIsNone(status_event("w4:p1", {"event": "pane.updated", "data": {}}))
        self.assertIsNone(status_event("w4:p1", {"result": {"type": "subscription_started"}}))


class CoreSetStatus(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix="hb")
        patch = mock.patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": d})
        patch.start()
        self.addCleanup(patch.stop)
        os.makedirs(os.path.join(d, "mirrors"))
        core = object.__new__(HcConnect)  # no hc process needed for the control channel
        core.herdr_socket = "/x/herdr.sock"
        self.core = core
        self.path = control_path(core.herdr_socket, "w1:p1")

    def listen(self):
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(self.path)
        srv.listen(1)
        self.addCleanup(srv.close)
        return srv

    def test_the_status_reaches_the_mirrors_control_socket(self):
        srv = self.listen()

        self.core.set_status("t1", "w1:p1", "working", "claude")

        conn, _ = srv.accept()
        self.assertEqual(json.loads(conn.makefile().readline()), {"state": "working", "app": "claude"})

    def test_a_mirror_that_is_not_listening_raises_after_the_wait(self):
        with self.assertRaises(OSError):
            self.core.set_status("t1", "w1:p1", "working", "claude", wait=0.2)


if __name__ == "__main__":
    unittest.main()
