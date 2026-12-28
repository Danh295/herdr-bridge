import unittest
from pathlib import Path

from herdr_bridge.herdr_adapter import panes_from_snapshot, session_name
from herdr_bridge.ports import Size

HOME = Path.home()

# Trimmed from a real `session.snapshot` (herdr 0.9.5).
SNAPSHOT = {
    "workspaces": [{"workspace_id": "w1", "label": "Portfolio"},
                   {"workspace_id": "w9", "label": "arch-pass"}],
    "panes": [
        {"pane_id": "w1:p1", "workspace_id": "w1", "agent": "claude", "agent_status": "done", "terminal_id": "term_19b3f2a7c41",
         "label": "pane label is not the workspace label"},
        {"pane_id": "w1:p4", "workspace_id": "w1", "agent": None, "agent_status": "unknown"},
        {"pane_id": "w9:p1", "workspace_id": "w9", "agent": "codex", "agent_status": "working"},
    ],
    "layouts": [
        {"workspace_id": "w1", "zoomed": False, "panes": [
            {"pane_id": "w1:p1", "rect": {"x": 0, "y": 0, "width": 88, "height": 50}},
            {"pane_id": "w1:p4", "rect": {"x": 88, "y": 0, "width": 89, "height": 50}}]},
        {"workspace_id": "w9", "zoomed": False, "panes": [
            {"pane_id": "w9:p1", "rect": {"x": 0, "y": 0, "width": 177, "height": 50}}]},
    ],
}


class SnapshotToPanes(unittest.TestCase):
    def test_panes_carry_workspace_label_agent_status_and_inner_size(self):
        panes = {p.pane_id: p for p in panes_from_snapshot(SNAPSHOT)}

        self.assertEqual(panes["w1:p1"].workspace_label, "Portfolio")
        self.assertEqual((panes["w1:p1"].agent, panes["w1:p1"].status), ("claude", "done"))
        self.assertIsNone(panes["w1:p4"].agent)
        # split tab: rect minus a border each side (spike: 88x50 -> 86x48); alone: rect as-is
        self.assertEqual(panes["w1:p1"].inner_size, Size(86, 48))
        self.assertEqual(panes["w9:p1"].inner_size, Size(177, 50))

    def test_panes_carry_their_terminal_id(self):
        panes = {p.pane_id: p for p in panes_from_snapshot(SNAPSHOT)}

        self.assertEqual(panes["w1:p1"].terminal_id, "term_19b3f2a7c41")  # shape as herdr 0.9.5 sends it
        self.assertEqual(panes["w1:p4"].terminal_id, "")  # a snapshot pane without one

    def test_workspace_filter_keeps_only_that_workspace(self):
        self.assertEqual([p.pane_id for p in panes_from_snapshot(SNAPSHOT, "w9")], ["w9:p1"])


class SessionIdentity(unittest.TestCase):
    def test_named_from_socket_path(self):
        self.assertEqual(session_name(str(HOME / ".config/herdr/herdr.sock")), "default")
        self.assertEqual(session_name(str(HOME / ".config/herdr/sessions/work/herdr.sock")), "work")
        self.assertEqual(session_name("/tmp/x/herdr.sock"), "/tmp/x/herdr.sock")


if __name__ == "__main__":
    unittest.main()
