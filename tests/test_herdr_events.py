import unittest

import json

from herdr_bridge.herdr_adapter import EventTranslator, HerdrError, HerdrSocket
from herdr_bridge.ports import AgentPane, PaneClosed, PanePresent, PaneResized, Size


def pane(pane_id, ws="w15", agent=None, label="test-bridge-x"):
    return AgentPane(pane_id, label, agent, "unknown" if agent is None else "idle",
                     Size(182, 50), ws)


# Payload shapes recorded from herdr 0.9.5 (docs/FINDINGS.md), trimmed.
PANE_CREATED = {"event": "pane_created", "data": {"type": "pane_created", "pane": {
    "agent_status": "unknown", "pane_id": "w15:p2", "workspace_id": "w15",
    "tab_id": "w15:t1", "terminal_id": "term_6620"}}}
AGENT_DETECTED = {"event": "pane_agent_detected", "data": {
    "type": "pane_agent_detected", "agent": "claude", "pane_id": "w15:p1", "workspace_id": "w15"}}
PANE_CLOSED = {"event": "pane_closed", "data": {
    "type": "pane_closed", "pane_id": "w15:p1", "workspace_id": "w15"}}
WORKSPACE_CLOSED = {"event": "workspace_closed", "data": {
    "type": "workspace_closed", "workspace_id": "w15",
    "workspace": {"workspace_id": "w15", "label": "test-bridge-x", "pane_count": 2}}}
LAYOUT_UPDATED = {"event": "layout_updated", "data": {"type": "layout_updated", "layout": {}}}


def translator(*panes):
    return EventTranslator(lambda: list(panes))


class Translate(unittest.TestCase):
    def test_pane_created_announces_the_pane_from_a_fresh_listing(self):
        t = translator(pane("w15:p1"), pane("w15:p2"))

        self.assertEqual(t.translate(PANE_CREATED), [PanePresent(pane("w15:p2"))])

    def test_pane_created_for_a_pane_outside_the_listing_is_ignored(self):
        self.assertEqual(translator(pane("w3:p1", ws="w3")).translate(PANE_CREATED), [])

    def test_agent_detected_announces_the_pane_with_the_detected_agent(self):
        # the snapshot may lag the event: the event's agent wins
        t = translator(pane("w15:p1", agent=None))

        [event] = t.translate(AGENT_DETECTED)

        self.assertEqual(event.pane.agent, "claude")
        self.assertEqual(event.pane.pane_id, "w15:p1")

    def test_pane_closed(self):
        self.assertEqual(translator().translate(PANE_CLOSED), [PaneClosed("w15:p1")])

    def test_workspace_closed_closes_every_pane_announced_for_it(self):
        t = translator()
        t.seed([pane("w15:p1"), pane("w15:p2"), pane("w3:p1", ws="w3")])

        events = t.translate(WORKSPACE_CLOSED)

        self.assertEqual(sorted(e.pane_id for e in events), ["w15:p1", "w15:p2"])

    def test_workspace_closed_does_not_repeat_panes_already_closed(self):
        t = translator()
        t.seed([pane("w15:p1"), pane("w15:p2")])
        t.translate(PANE_CLOSED)

        self.assertEqual(t.translate(WORKSPACE_CLOSED), [PaneClosed("w15:p2")])

    def test_panes_announced_by_events_are_known_to_workspace_closed(self):
        t = translator(pane("w15:p2"))
        t.translate(PANE_CREATED)

        self.assertEqual(t.translate(WORKSPACE_CLOSED), [PaneClosed("w15:p2")])

    def test_other_events_and_acks_are_ignored(self):
        t = translator()
        self.assertEqual(t.translate(LAYOUT_UPDATED), [])
        self.assertEqual(t.translate({"id": "x", "result": {"type": "subscription_started"}}), [])


class RetryOnTransientFailure(unittest.TestCase):
    def test_a_failed_snapshot_read_is_retried_so_the_event_is_not_lost(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise HerdrError("session.snapshot: socket closed")
            return [pane("w15:p1", agent=None)]

        out = HerdrSocket._translate_with_retry(EventTranslator(flaky), json.dumps(AGENT_DETECTED),
                                                delay=0)

        self.assertEqual([e.pane.agent for e in out], ["claude"])

    def test_gives_up_after_the_attempts_without_raising(self):
        def broken():
            raise HerdrError("down")

        self.assertEqual(HerdrSocket._translate_with_retry(
            EventTranslator(broken), json.dumps(PANE_CREATED), delay=0), [])


if __name__ == "__main__":
    unittest.main()


def layout(*rects, zoomed=False, area=(182, 50)):
    """A `session.snapshot` layout: rects are (pane_id, width, height)."""
    return {"zoomed": zoomed, "area": {"width": area[0], "height": area[1]},
            "panes": [{"pane_id": p, "rect": {"x": 0, "y": 0, "width": w, "height": h}} for p, w, h in rects]}


class ResyncLayouts(unittest.TestCase):
    """herdr announces no event when the terminal window resizes (docs/FINDINGS.md), so the
    adapter re-reads the layouts periodically; only real size changes become PaneResized."""

    def setUp(self):
        self.t = EventTranslator(lambda: [])
        self.t.seed([AgentPane("w1:p1", "x", "claude", "idle", Size(182, 50), "w1")])

    def test_a_window_resize_seen_in_the_layouts_resizes_the_pane(self):
        self.assertEqual(self.t.resync([layout(("w1:p1", 188, 50))]),
                         [PaneResized("w1:p1", Size(188, 50))])

    def test_unchanged_layouts_emit_nothing(self):
        self.assertEqual(self.t.resync([layout(("w1:p1", 182, 50))]), [])

    def test_a_size_is_announced_once(self):
        self.t.resync([layout(("w1:p1", 188, 50))])
        self.assertEqual(self.t.resync([layout(("w1:p1", 188, 50))]), [])

    def test_unknown_panes_are_ignored(self):
        self.assertEqual(self.t.resync([layout(("w2:p1", 90, 20))]), [])

    def test_a_closed_pane_is_not_resized(self):
        self.t.translate({"event": "pane_closed", "data": {"pane_id": "w1:p1"}})
        self.assertEqual(self.t.resync([layout(("w1:p1", 188, 50))]), [])


class WorkspaceRenamedEvent(unittest.TestCase):
    # Recorded live (ticket 11): only workspace_renamed fires, with exactly these fields.
    RENAMED = {"event": "workspace_renamed", "data": {
        "type": "workspace_renamed", "workspace_id": "wKE", "label": "test-bridge-rec2"}}

    def test_a_rename_becomes_workspace_renamed(self):
        from herdr_bridge.ports import WorkspaceRenamed
        self.assertEqual(translator().translate(self.RENAMED),
                         [WorkspaceRenamed("wKE", "test-bridge-rec2")])

    def test_the_adapter_subscribes_to_it(self):
        from herdr_bridge.herdr_adapter import SUBSCRIPTIONS
        self.assertIn("workspace.renamed", SUBSCRIPTIONS)
