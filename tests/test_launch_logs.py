"""Ticket 08: the log says why each pane was or wasn't mirrored."""
import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import AgentPane, PanePresent, Size
from tests.fakes import FakeCore, FakeHerdr
from tests.test_bridge_dismissed import Setup, pane


class WhyLogs(unittest.TestCase):
    def logs(self, *events, setup=None):
        s = setup or Setup()
        with self.assertLogs("herdr_bridge", "INFO") as cm:
            s.handle(*events)
        return "\n".join(cm.output)

    def test_shell(self):
        out = self.logs(PanePresent(AgentPane("w1:p9", "x", None, "unknown", Size(80, 24))))
        self.assertIn("for pane w1:p9 at 80x24 (shell, no status)", out)
        self.assertNotIn("not mirrored", out)

    def test_created(self):
        self.assertIn("mirror ", self.logs(PanePresent(pane())))

    def test_a_mirror_closed_from_the_app_is_logged_as_killed(self):
        s = Setup(pane())
        with self.assertLogs("herdr_bridge", "INFO") as cm:
            s.core.end_mirror("t1", "killed")
        out = "\n".join(cm.output)
        self.assertIn("mirror t1 of pane w1:p1 closed from the app (killed)", out)
        self.assertEqual(s.bridge.dismissed.keys(), {"w1:p1"})

    def test_a_mirror_that_exited_by_itself_is_logged_with_its_code_and_still_dismissed(self):
        s = Setup(pane())
        with self.assertLogs("herdr_bridge", "INFO") as cm:
            s.core.end_mirror("t1", "exited", 1)
        out = "\n".join(cm.output)
        self.assertIn("mirror t1 of pane w1:p1 exited by itself (exit code 1)", out)
        self.assertEqual(s.bridge.dismissed.keys(), {"w1:p1"})

    def test_dismissed(self):
        s = Setup(pane())
        s.core.end_mirror("t1")
        out = self.logs(PanePresent(pane(status="working")), setup=s)
        self.assertIn("not mirrored: its mirror was dismissed", out)


if __name__ == "__main__":
    unittest.main()
