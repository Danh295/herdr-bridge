"""TUI opened after the app: the TUI's split ratios take the app's proportions (pure part)."""
import unittest

from herdr_bridge.arrange import app_boxes, plan, target_ratio


def pane(pid, x, y, w, h):
    return {"pane_id": pid, "rect": {"x": x, "y": y, "width": w, "height": h}}


def split(sid, direction, ratio, x, y, w, h):
    return {"id": sid, "direction": direction, "ratio": ratio,
            "rect": {"x": x, "y": y, "width": w, "height": h}}


# The probe's real layout (herdr 0.9.5): p1 | p3 | (p2 over p4)
LAYOUT = {
    "panes": [pane("p1", 0, 0, 47, 50), pane("p3", 47, 0, 47, 50), pane("p2", 94, 0, 94, 25),
              pane("p4", 94, 25, 94, 25)],
    "splits": [split("root", "right", 0.5, 0, 0, 188, 50), split("s1", "right", 0.5, 0, 0, 94, 50),
               split("s2", "down", 0.5, 94, 0, 94, 25 * 2)]}


def blk(bid, weight=None):
    b = {"type": "block", "id": bid, "content": {"terminal": bid}}
    if weight is not None:
        b["size"] = {"weight": weight}
    return b


class Boxes(unittest.TestCase):
    def test_rows_and_columns_share_by_weight(self):
        root = {"type": "row", "children": [blk("a", 3), {"type": "column", "size": {"weight": 1},
                                                          "children": [blk("b", 1), blk("c", 3)]}]}
        boxes = app_boxes(root)
        self.assertEqual(boxes["a"], (0.0, 0.0, 0.75, 1.0))
        self.assertEqual(boxes["b"], (0.75, 0.0, 1.0, 0.25))
        self.assertEqual(boxes["c"], (0.75, 0.25, 1.0, 1.0))

    def test_missing_weights_count_as_one(self):
        boxes = app_boxes({"type": "column", "children": [blk("a"), blk("b")]})
        self.assertEqual(boxes["b"], (0.0, 0.5, 1.0, 1.0))


class Plan(unittest.TestCase):
    def boxes(self, root):
        return app_boxes(root)  # block ids are the pane ids here

    def test_same_structure_takes_the_apps_shares(self):
        app = {"type": "row", "children": [
            blk("p1", 1), blk("p3", 1),
            {"type": "column", "size": {"weight": 2}, "children": [blk("p2", 3), blk("p4", 1)]}]}
        steps = plan(LAYOUT, self.boxes(app))
        # root: (p1,p3) share 2 of 4 -> 0.5, unchanged. s1: p1 1 of 2 -> 0.5, unchanged.
        # s2: p2 3 of 4 -> 0.75: grow p2's bottom edge by 0.25.
        self.assertEqual(steps, [("p2", "down", 0.25)])

    def test_a_smaller_first_side_moves_the_second_sides_edge(self):
        app = {"type": "row", "children": [blk("p1", 1), blk("p3", 1),
                                           {"type": "column", "size": {"weight": 6},
                                            "children": [blk("p2"), blk("p4")]}]}
        steps = plan(LAYOUT, self.boxes(app))
        self.assertEqual(steps, [("p2", "left", 0.25)])  # root 0.5 -> 0.25

    def test_a_split_the_app_arranges_differently_is_left_alone(self):
        app = {"type": "column", "children": [blk("p1"), blk("p3"), blk("p2"), blk("p4")]}
        self.assertEqual(plan(LAYOUT, self.boxes(app)), [])

    def test_a_split_with_an_unmirrored_pane_beside_the_agents_is_left_alone(self):
        # p1 is a plain shell: the app's widths leave it out, so they don't fit this split
        app = {"type": "row", "children": [blk("p3"), {"type": "column",
                                                       "children": [blk("p2"), blk("p4")]}]}
        self.assertIsNone(target_ratio(LAYOUT, LAYOUT["splits"][0], self.boxes(app)))
        self.assertIsNone(target_ratio(LAYOUT, LAYOUT["splits"][1], self.boxes(app)))

    def test_an_unmirrored_pane_stacked_under_an_agent_does_not_matter(self):
        app = {"type": "row", "children": [blk("p1"), blk("p3"), blk("p2", 6)]}  # p4: a shell
        self.assertAlmostEqual(target_ratio(LAYOUT, LAYOUT["splits"][0], self.boxes(app)), 0.25)

    def test_ratios_are_clamped(self):
        app = {"type": "row", "children": [blk("p1"), blk("p3"), blk("p2", 99)]}
        self.assertAlmostEqual(target_ratio(LAYOUT, LAYOUT["splits"][0], self.boxes(app)), 0.1)


if __name__ == "__main__":
    unittest.main()
