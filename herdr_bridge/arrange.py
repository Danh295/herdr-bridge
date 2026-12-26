"""TUI opened after the desktop app: give the TUI's splits the app's proportions.

herdr tabs are binary splits (`layouts[].splits`: direction right = side by side, down = stacked,
and the first side's share `ratio`); an app Space tab is a tree of row/column nodes with weights.
Only proportions are copied, never structure: for each herdr split, the panes on its two sides
are looked up in the app's tree, and if the app has them apart along the same axis, the split
gets their share there. Splits whose panes the app arranges differently are left alone.

herdr's `pane.resize` moves the given pane's edge on `direction` by `amount` of the owning split's
ratio (the sign of `amount` is ignored; CONFIRMED on herdr 0.9.5). So a ratio goes up by moving
the right/bottom edge of a first-side pane right/down, and down by moving the left/top edge of a
second-side pane left/up. Ratios stay within 0.1-0.9, as herdr clamps them.
"""
from __future__ import annotations

MIN_RATIO, MAX_RATIO = 0.1, 0.9
MIN_STEP = 0.02  # closer than this is close enough (a cell or so)

# herdr split direction -> (rect start key, rect extent key, box start index, box end index,
#                           (grow direction, shrink direction))
_AXES = {"right": ("x", "width", 0, 2, ("right", "left")),
         "down": ("y", "height", 1, 3, ("down", "up"))}


def app_boxes(node, box=(0.0, 0.0, 1.0, 1.0), out=None) -> dict:
    """block id -> (x0, y0, x1, y1) in the unit square, for an app Space tab tree. Row children
    share the width by weight (missing weight: 1), column children the height; any other node
    with children (a stack) gives each child its whole box."""
    out = {} if out is None else out
    if not isinstance(node, dict):
        return out
    if node.get("type") == "block":
        if "id" in node:
            out[node["id"]] = box
        return out
    children = [c for c in node.get("children") or [] if isinstance(c, dict)]
    kind = node.get("type")
    if kind not in ("row", "column"):
        for child in children:
            app_boxes(child, box, out)
        return out
    weights = []
    for c in children:
        try:
            w = float((c.get("size") or {}).get("weight", 1))
        except (TypeError, ValueError, AttributeError):
            w = 1.0
        weights.append(w if w > 0 else 1.0)
    total = sum(weights) or 1.0
    x0, y0, x1, y1 = box
    pos = x0 if kind == "row" else y0
    span = (x1 - x0) if kind == "row" else (y1 - y0)
    for child, w in zip(children, weights):
        step = span * w / total
        sub = (pos, y0, pos + step, y1) if kind == "row" else (x0, pos, x1, pos + step)
        app_boxes(child, sub, out)
        pos += step
    return out


def _inside(rect, area) -> bool:
    return (rect["x"] >= area["x"] and rect["y"] >= area["y"]
            and rect["x"] + rect["width"] <= area["x"] + area["width"]
            and rect["y"] + rect["height"] <= area["y"] + area["height"])


def _sides(layout, split):
    """The panes ({pane_id, rect}) on the first and second side of a split."""
    start, extent, *_ = _AXES[split["direction"]]
    area = split["rect"]
    boundary = area[start] + area[extent] * split["ratio"]
    first, second = [], []
    for p in layout.get("panes", []):
        r = p["rect"]
        if not _inside(r, area):
            continue
        (first if r[start] + r[extent] / 2 < boundary else second).append(p)
    return first, second


def target_ratio(layout, split, boxes: dict):
    """The app's share for the split's first side, or None when the app can't say (a side has
    no mirrored pane, or a pane beside its mirrored ones that the app doesn't show, or the app
    doesn't have the two sides apart along this axis)."""
    if split.get("direction") not in _AXES:
        return None
    start, extent, lo, hi, _ = _AXES[split["direction"]]
    spans = []
    for side in _sides(layout, split):
        shown = [p["rect"] for p in side if p["pane_id"] in boxes]
        # Each pane must lie within a mirrored one's span, or the app's share leaves it out.
        if not shown or not all(any(
                m[start] <= p["rect"][start]
                and p["rect"][start] + p["rect"][extent] <= m[start] + m[extent]
                for m in shown) for p in side):
            return None
        got = [boxes[p["pane_id"]] for p in side if p["pane_id"] in boxes]
        spans.append((min(b[lo] for b in got), max(b[hi] for b in got)))
    (a0, a1), (b0, b1) = spans
    if a1 > b0 + 1e-6:  # not first-then-second along this axis in the app
        return None
    total = (a1 - a0) + (b1 - b0)
    if total <= 0:
        return None
    return min(MAX_RATIO, max(MIN_RATIO, (a1 - a0) / total))


def resize_step(layout, split, target):
    """(pane_id, direction, amount) moving the split's ratio to `target`, or None if it is close
    enough already."""
    delta = target - split["ratio"]
    if abs(delta) < MIN_STEP:
        return None
    start, extent, _, _, (grow, shrink) = _AXES[split["direction"]]
    first, second = _sides(layout, split)
    if not first or not second:
        return None
    if delta > 0:  # the first-side pane whose far edge is the boundary
        pane = max(first, key=lambda p: p["rect"][start] + p["rect"][extent])
        return pane["pane_id"], grow, round(delta, 4)
    pane = min(second, key=lambda p: p["rect"][start])
    return pane["pane_id"], shrink, round(-delta, 4)


def plan(layout, boxes: dict) -> list:
    """The resize steps that give a herdr tab's splits the app's proportions. `boxes` maps pane
    id -> app box (see app_boxes). Outer splits first."""
    steps = []
    splits = sorted(layout.get("splits", []),
                    key=lambda s: -(s["rect"]["width"] * s["rect"]["height"]))
    for split in splits:
        target = target_ratio(layout, split, boxes)
        if target is None:
            continue
        step = resize_step(layout, split, target)
        if step is not None:
            steps.append(step)
    return steps
