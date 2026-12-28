"""Ticket 04: the bridge keeps an anchor per mirror, at the pane's inner size."""
import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.herdr_adapter import EventTranslator, inner_sizes
from herdr_bridge.ports import AgentPane, AnchorDied, PaneClosed, PanePresent, PaneResized, Size
from tests.fakes import AnchorFakeCore, FakeHerdr, play


def pane(pane_id="w1:p1", agent="claude", size=(177, 50), label="Portfolio"):
    return AgentPane(pane_id, label, agent, "blocked" if agent else "unknown", Size(*size))


def run(events):
    core = AnchorFakeCore()
    play(Bridge(FakeHerdr(events), core))
    return core


class AnchorLifecycle(unittest.TestCase):
    def test_a_new_mirror_gets_an_anchor_at_the_panes_inner_size(self):
        core = AnchorFakeCore()
        bridge = Bridge(FakeHerdr(), core)
        bridge.handle(PanePresent(pane(size=(88, 48))))

        [addr] = core.mirrors
        self.assertEqual(core.anchors, {addr: Size(88, 48)})

    def test_a_shell_panes_mirror_is_anchored_like_an_agents(self):
        self.assertEqual(list(run([pane(agent=None)]).anchors.values()), [Size(177, 50)])

    def test_a_layout_change_resizes_the_anchor(self):
        core = run([pane(), PaneResized("w1:p1", Size(86, 48))])

        self.assertEqual(list(core.anchors.values()), [Size(86, 48)])

    def test_a_resize_for_a_pane_without_a_mirror_is_ignored(self):
        self.assertEqual(run([PaneResized("w9:p9", Size(10, 10))]).anchors, {})

    def test_an_unchanged_size_does_not_touch_the_anchor(self):
        class Counting(AnchorFakeCore):
            resizes = 0

            def resize_anchor(self, address, size):
                self.resizes += 1
                super().resize_anchor(address, size)

        core = Counting()
        play(Bridge(FakeHerdr([pane(), PaneResized("w1:p1", Size(177, 50))]), core))

        self.assertEqual(core.resizes, 0)

    def test_a_pane_announced_again_at_a_new_size_resizes_the_anchor(self):
        core = run([pane(size=(177, 50)), pane(size=(86, 48))])

        self.assertEqual(list(core.anchors.values()), [Size(86, 48)])

    def test_removing_the_mirror_stops_its_anchor(self):
        core = run([pane("w1:p1"), pane("w1:p2", label="x"), PaneClosed("w1:p1")])

        self.assertEqual(len(core.anchors), 1)
        self.assertEqual(set(core.anchors), set(core.mirrors))

    def test_a_different_agent_replaces_the_mirror_and_its_anchor(self):
        core = run([pane(agent="claude", size=(80, 24)), pane(agent="codex", size=(80, 24))])

        [addr] = core.mirrors
        self.assertEqual(core.anchors, {addr: Size(80, 24)})

    def test_a_mirror_whose_anchor_fails_to_start_still_exists(self):
        core = AnchorFakeCore()
        core.start_failures = 1
        play(Bridge(FakeHerdr([pane()]), core))

        self.assertEqual(len(core.mirrors), 1)


class AnchorDeath(unittest.TestCase):
    def test_a_dead_anchor_is_restarted_at_the_current_size(self):
        core = AnchorFakeCore()

        class Herdr(FakeHerdr):
            def events(self):
                yield PanePresent(pane())
                yield PaneResized("w1:p1", Size(86, 48))
                core.kill_anchor("t1")
                yield from super().events()

        play(Bridge(Herdr(), core))

        self.assertEqual(core.anchors, {"t1": Size(86, 48)})

    def test_a_death_for_an_unknown_mirror_is_ignored(self):
        core = AnchorFakeCore()
        Bridge(FakeHerdr(), core).handle(AnchorDied("t99"))

        self.assertEqual(core.anchors, {})

    def test_an_anchor_that_keeps_dying_at_once_is_given_up_on(self):
        core = AnchorFakeCore()
        starts = []
        real = core.start_anchor

        def start(address, size):
            starts.append(address)
            real(address, size)

        core.start_anchor = start
        bridge = Bridge(FakeHerdr(), core, clock=lambda: 0.0)
        bridge.handle(PanePresent(pane()))
        for _ in range(50):
            if "t1" in core.anchors:
                core.anchors.pop("t1")
                bridge.handle(AnchorDied("t1"))

        self.assertLess(len(starts), 10)
        self.assertEqual(core.anchors, {})

    def test_an_anchor_that_lived_a_while_before_dying_is_always_restarted(self):
        core = AnchorFakeCore()
        now = [0.0]
        bridge = Bridge(FakeHerdr(), core, clock=lambda: now[0])
        bridge.handle(PanePresent(pane()))
        for _ in range(20):
            now[0] += 3600
            core.anchors.pop("t1")
            bridge.handle(AnchorDied("t1"))

        self.assertIn("t1", core.anchors)

    def test_a_restart_that_fails_is_retried(self):
        core = AnchorFakeCore()
        bridge = Bridge(FakeHerdr(), core)
        bridge.handle(PanePresent(pane()))
        core.anchors.pop("t1")
        core.start_failures = 2

        bridge.handle(AnchorDied("t1"))

        self.assertIn("t1", core.anchors)

    def test_deaths_reported_from_another_thread_are_handled_by_the_run_loop(self):
        core = AnchorFakeCore()
        seen = []

        class Herdr(FakeHerdr):
            def events(self):
                yield PanePresent(pane())
                core.kill_anchor("t1")  # called off the run loop, as the real adapter does
                seen.append(dict(core.anchors))
                yield from super().events()

        play(Bridge(Herdr(), core))

        self.assertEqual(seen, [{}])
        self.assertEqual(core.anchors, {"t1": Size(177, 50)})


def layout(panes, zoomed=False, ws="w1"):
    return {"workspace_id": ws, "tab_id": f"{ws}:t1", "zoomed": zoomed,
            "panes": [{"pane_id": p, "rect": {"x": 0, "y": 0, "width": w, "height": h}}
                      for p, w, h in panes]}


def layout_updated(*a, **kw):
    return {"event": "layout_updated", "data": {"type": "layout_updated", "layout": layout(*a, **kw)}}


class LayoutUpdatedTranslation(unittest.TestCase):
    def translator(self, *panes):
        t = EventTranslator(lambda: list(panes))
        t.seed(list(panes))
        return t

    def known(self, pane_id="w1:p1", size=(177, 50)):
        return AgentPane(pane_id, "x", "claude", "idle", Size(*size), "w1")

    def test_a_changed_pane_size_becomes_pane_resized(self):
        t = self.translator(self.known())

        out = t.translate(layout_updated([("w1:p1", 90, 50), ("w1:p2", 87, 50)]))

        self.assertEqual(out, [PaneResized("w1:p1", Size(88, 48))])

    def test_an_unchanged_size_is_not_repeated(self):
        t = self.translator(self.known())
        t.translate(layout_updated([("w1:p1", 90, 50), ("w1:p2", 87, 50)]))

        self.assertEqual(t.translate(layout_updated([("w1:p1", 90, 50), ("w1:p2", 87, 50)])), [])

    def test_a_size_equal_to_the_announced_one_is_not_an_event(self):
        t = self.translator(self.known(size=(177, 50)))

        self.assertEqual(t.translate(layout_updated([("w1:p1", 177, 50)])), [])

    def test_panes_the_bridge_never_announced_are_ignored(self):
        t = self.translator(self.known())

        self.assertEqual(t.translate(layout_updated([("w9:p1", 10, 10)], ws="w9")), [])

    def test_a_closed_pane_is_forgotten(self):
        t = self.translator(self.known())
        t.translate({"event": "pane_closed", "data": {"pane_id": "w1:p1", "workspace_id": "w1"}})

        self.assertEqual(t.translate(layout_updated([("w1:p1", 90, 50)])), [])

    def test_inner_sizes_alone_vs_split(self):
        alone = inner_sizes([layout([("a", 177, 50)])])
        split = inner_sizes([layout([("a", 88, 50), ("b", 88, 50)])])

        self.assertEqual((alone["a"], split["a"]), (Size(177, 50), Size(86, 48)))

    def test_a_zoomed_pane_fills_the_tab_area_minus_the_border(self):
        # recorded live: zoomed layouts keep the unzoomed rects; the focused pane is the zoomed one
        zoomed = layout([("a", 91, 50), ("b", 91, 50)], zoomed=True)
        zoomed["area"] = {"x": 0, "y": 0, "width": 182, "height": 50}
        zoomed["panes"][0]["focused"] = True

        sizes = inner_sizes([zoomed])

        self.assertEqual((sizes["a"], sizes["b"]), (Size(180, 48), Size(89, 48)))


if __name__ == "__main__":
    unittest.main()
