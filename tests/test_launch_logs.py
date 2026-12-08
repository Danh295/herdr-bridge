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

    def test_plain_shell(self):
        out = self.logs(PanePresent(AgentPane("w1:p9", "x", None, "unknown", Size(80, 24))))
        self.assertIn("pane w1:p9 not mirrored: plain shell", out)

    def test_created(self):
        self.assertIn("mirror ", self.logs(PanePresent(pane())))

    def test_dismissed(self):
        s = Setup(pane())
        s.core.end_mirror("t1")
        out = self.logs(PanePresent(pane(status="working")), setup=s)
        self.assertIn("not mirrored: its mirror was dismissed", out)


if __name__ == "__main__":
    unittest.main()
