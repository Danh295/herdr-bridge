"""App Spaces for mirrors (ticket 11): one Space per herdr workspace in the hc document
`herdr-app`, holding a block per mirror that points directly at the mirror's address.

The pure part (`desired_spaces`, `merge_spaces`) works on plain dicts. `SpaceSync` adds the
read-modify-write against the core port and the state file that remembers which Space ids the
bridge owns. Only bridge-owned Spaces are ever changed or removed; every other Space and every
other top-level key of the document is left exactly as read. Failures are logged, never raised.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .arrange import app_boxes
from .control import state_dir
from .ports import DocConflict

log = logging.getLogger("herdr_bridge")

DOC = "herdr-app"
MAX_TRIES = 5


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(("herdr-bridge",) + parts).encode()).hexdigest()[:32]


def space_id(session: str, workspace_key: str) -> str:
    return "sp" + _digest(session, workspace_key)


def tab_id(session: str, workspace_key: str, herdr_tab: Optional[str] = None) -> str:
    """The app tab of one herdr tab. Without `herdr_tab`: the workspace's first app tab id (the
    one tab `main` of bridges before tabs were mirrored); one herdr tab per Space keeps it (see
    SpaceSync.sync), so an older bridge finds its tab again."""
    if herdr_tab is None:
        return "tb" + _digest(session, workspace_key, "tab")
    return "tb" + _digest(session, workspace_key, "tab", herdr_tab)


def block_id(session: str, workspace_key: str, pane_id: str) -> str:
    return "p" + _digest(session, workspace_key, "block", pane_id)


@dataclass
class DesiredSpace:
    """One workspace's Space: its key (workspace id), name, folder, (pane id, mirror address)
    blocks, the Place of each pane in herdr (pane id -> Place; any may be missing), and the
    workspace's herdr tabs as (tab id, label) in herdr's order (any may be missing)."""
    key: str
    name: str
    folder: str
    blocks: list = field(default_factory=list)
    places: dict = field(default_factory=dict)
    tabs: list = field(default_factory=list)


def space_name(label: str, session: str) -> str:
    return label if session == "default" else f"{label} ({session})"


def split_id(session: str, workspace_key: str, pane_ids) -> str:
    return "s" + _digest(session, workspace_key, "split", *pane_ids)


# axis -> (node type, where a pane starts, how far it extends), for panes side by side / stacked
_AXES = (("row", lambda p: p.x, lambda p: p.width), ("column", lambda p: p.y, lambda p: p.height))


def _cut(panes, start, extent) -> list:
    """`panes` ((pane id, Place) pairs) as groups separated by straight cuts across the axis."""
    groups, end = [], None
    for pane in sorted(panes, key=lambda pane: start(pane[1])):
        place = pane[1]
        if end is None or start(place) >= end:
            groups.append([])
            end = start(place)
        groups[-1].append(pane)
        end = max(end, start(place) + extent(place))
    return groups


def _arrange(panes, leaf, sid) -> dict:
    """The panes of one herdr tab as nested row/column nodes. herdr tabs are made by splitting,
    so some straight cut always separates them; panes without a mirror are simply absent."""
    if len(panes) == 1:
        return leaf(panes[0][0])
    for kind, start, extent in _AXES:
        groups = _cut(panes, start, extent)
        if len(groups) > 1:
            children = [_arrange(g, leaf, sid) for g in groups]
            # Weights average 1, as the app writes them. Rounded, so that resizing the terminal
            # window (same proportions) changes nothing.
            extents = [max(start(p) + extent(p) for _, p in g) - min(start(p) for _, p in g)
                       for g in groups]
            for child, size in zip(children, extents):
                child["size"] = {"weight": round(size * len(extents) / max(1, sum(extents)), 2)}
            return {"type": kind, "id": sid([p for p, _ in panes]), "children": children}
    # overlapping rects (shouldn't happen): side by side
    return {"type": "row", "id": sid([p for p, _ in panes]),
            "children": [leaf(p) for p, _ in panes]}


def tab_groups(ws: DesiredSpace) -> list:
    """(herdr tab id, name, pane ids) per app tab, in herdr's tab order: one per herdr tab with
    a mirrored pane. A tab herdr hasn't listed yet comes after the listed ones, named `main`.
    Panes whose place isn't known go at the end of the first; with no tab at all, into one
    (herdr tab None) named `main`."""
    labels = dict(ws.tabs)
    groups = {t: [] for t, _ in ws.tabs}
    unplaced = []
    for pane_id, _ in ws.blocks:
        place = ws.places.get(pane_id)
        if place is None:
            unplaced.append(pane_id)
        else:
            groups.setdefault(place.tab_id, []).append(pane_id)
    out = [(t, labels.get(t) or "main", panes) for t, panes in groups.items() if panes]
    if unplaced:
        if out:
            out[0] = (out[0][0], out[0][1], out[0][2] + unplaced)
        else:
            out = [(None, "main", unplaced)]
    return out


def _root(session: str, ws: DesiredSpace, root_id: str, pane_ids) -> dict:
    """One app tab's root row: its panes arranged as in herdr, then any pane whose place isn't
    known."""
    addresses = dict(ws.blocks)
    placed = [(p, ws.places[p]) for p in pane_ids if p in ws.places]

    def leaf(pane_id):
        return {"type": "block", "id": block_id(session, ws.key, pane_id),
                "content": {"terminal": addresses[pane_id]}}

    def sid(pane_ids):
        return split_id(session, ws.key, sorted(pane_ids))

    children = [_arrange(placed, leaf, sid)] if placed else []
    children += [leaf(p) for p in pane_ids if p not in ws.places]
    if len(children) == 1 and children[0]["type"] == "row":
        children = children[0]["children"]
    return {"type": "row", "id": root_id, "children": children}


def app_tab_id(session: str, workspace_key: str, herdr_tab: Optional[str],
               first_tab: Optional[str] = None) -> str:
    """The app tab id of `herdr_tab` (None: the tab of panes whose tab isn't known). `first_tab`
    is the herdr tab that keeps the workspace's first app tab id."""
    if herdr_tab is None or herdr_tab == first_tab:
        return tab_id(session, workspace_key)
    return tab_id(session, workspace_key, herdr_tab)


def desired_spaces(session: str, workspaces, first=None) -> dict:
    """space id -> the Space dict for `workspaces` (DesiredSpace items with at least one block),
    a tab per herdr tab in herdr's order. `first`: workspace key -> the herdr tab keeping the
    workspace's first app tab id (see app_tab_id)."""
    first = first or {}
    out = {}
    for ws in workspaces:
        if not ws.blocks:
            continue
        app_tabs = []
        for herdr_tab, name, pane_ids in tab_groups(ws):
            tid = app_tab_id(session, ws.key, herdr_tab, first.get(ws.key))
            app_tabs.append({"id": tid, "name": name,
                             "root": _root(session, ws, tid, pane_ids)})
        out[space_id(session, ws.key)] = {
            "id": space_id(session, ws.key),
            "name": ws.name,
            "folder": ws.folder,
            "tabs": app_tabs,
        }
    return out


def _leaves(node, out=None) -> dict:
    """block id -> block node, for every block in a tree."""
    out = {} if out is None else out
    if isinstance(node, dict):
        if node.get("type") == "block" and "id" in node:
            out[node["id"]] = node
        for child in node.get("children", []) or []:
            _leaves(child, out)
    return out


def _is_terminal(block) -> bool:
    content = block.get("content")
    return isinstance(content, dict) and "terminal" in content


def _prune_tree(node, wanted: dict, ours=None):
    """`node` with the bridge's blocks that are not in `wanted` (block id -> wanted block)
    removed, the rest pointed at their wanted content, and splits left with one child replaced by
    that child (it takes the split's size). The user's own blocks are kept: every block that is
    not in `ours`, the ids of the blocks the bridge made. When those ids aren't known (None),
    every terminal counts as the bridge's. None if nothing is left."""
    if not isinstance(node, dict):
        return node
    if node.get("type") == "block":
        if node.get("id") in wanted:
            return dict(node, content=wanted[node["id"]]["content"])
        made_here = _is_terminal(node) if ours is None else node.get("id") in ours
        return None if made_here else node
    if "children" not in node:
        return node
    children = [c for c in (_prune_tree(c, wanted, ours) for c in node.get("children") or [])
                if c is not None]
    if not children:
        return None
    if len(children) == 1:
        only = dict(children[0])
        if "size" in node:
            only["size"] = node["size"]
        else:
            only.pop("size", None)
        return only
    return dict(node, children=children)


def _claim(node, wanted: dict):
    """`node` with blocks the app made for one of the bridge's mirrors (it does when it gives a
    parked terminal a pane again) under the bridge's block id, so the mirror isn't added twice."""
    have = _leaves(node)
    by_terminal = {b["content"]["terminal"]: bid for bid, b in wanted.items() if bid not in have}

    def walk(n):
        if not isinstance(n, dict):
            return n
        if n.get("type") == "block":
            if n.get("id") not in wanted and _is_terminal(n):
                bid = by_terminal.pop(n["content"]["terminal"], None)
                return n if bid is None else dict(n, id=bid)
            return n
        return dict(n, children=[walk(c) for c in n["children"]]) if n.get("children") else n
    return walk(node)


def _order(node) -> set:
    """How a tree arranges its blocks, whatever their sizes: (split type, block, later block) for
    every two blocks, by the split that separates them."""
    out = set()

    def walk(n):
        if not isinstance(n, dict):
            return []
        if n.get("type") == "block":
            return [n.get("id")]
        seen = []
        for child in n.get("children") or []:
            ids = walk(child)
            out.update((n.get("type"), a, b) for a in seen for b in ids)
            seen += ids
        return seen
    walk(node)
    return out


def _only(node, keep: dict) -> dict:
    """The root `node` with just the blocks in `keep`."""
    left = _prune_tree(node, keep, set(_leaves(node)))
    if left is None or left.get("type") == "block":
        return {"type": "row", "children": [left] if left else []}
    return left


def _with_blocks(root, blocks) -> dict:
    """`root` with `blocks` at its end, each at the default size."""
    blocks = [{k: v for k, v in b.items() if k != "size"} for b in blocks]
    return dict(root, children=list(root.get("children") or []) + blocks) if blocks else root


def _theirs(root, wanted: dict, ours=None) -> list:
    """The user's own blocks in a Space tab tree."""
    return [b for bid, b in _leaves(_prune_tree(root, wanted, ours)).items() if bid not in wanted]


def tui_arrangement(existing_root, wanted_root, ours=None) -> dict:
    """The TUI's arrangement (`wanted_root`), then the user's own blocks from the app's tree."""
    wanted = _leaves(wanted_root)
    return _with_blocks(wanted_root, _theirs(_claim(existing_root, wanted), wanted, ours))


def keep_arrangement(existing_root, wanted_root, ours=None) -> dict:
    """The Space tab tree as the app has it, brought up to date with `wanted_root`'s blocks:
    blocks of mirrors that are gone are removed, kept mirrors keep their place (with their
    current address), and the user's own blocks stay (`ours`: see _prune_tree). Used while the
    desktop app is open, so an arrangement made in the app is never overwritten by the TUI's.

    New mirrors go where the TUI has them if the app still arranges the others as the TUI does,
    with the user's own blocks after them; else at the end of the root."""
    wanted = _leaves(wanted_root)
    if not isinstance(existing_root, dict):
        return wanted_root
    existing = _claim(existing_root, wanted)
    root = _prune_tree(existing, wanted, ours)
    if root is None:
        return wanted_root
    have = {bid: b for bid, b in _leaves(root).items() if bid in wanted}
    new = [b for bid, b in wanted.items() if bid not in have]
    as_tui = _with_blocks(_only(wanted_root, have), _theirs(root, wanted, ours))
    if new and _order(root) == _order(as_tui):
        return tui_arrangement(existing_root, wanted_root, ours)
    if root.get("type") == "block":  # one block left as root: wrap it to append beside it
        root = {"type": "row", "children": [root]}
    root = dict(_with_blocks(root, new))
    root["id"] = existing_root.get("id", wanted_root.get("id"))
    root.pop("size", None)
    return root


def _as_root(left, root: dict) -> dict:
    """`left`, what pruning `root` left, as a tab root again: a row, with root's id, unsized."""
    if left is root:
        return root
    if left.get("type") == "block":
        left = {"type": "row", "children": [left]}
    left = dict(left, id=root.get("id"))
    left.pop("size", None)
    return left


def _pruned_tab(tab, wanted: dict, ours):
    """`tab` with the bridge's blocks not in `wanted` gone and the rest at their wanted content
    (see _prune_tree); None if nothing is left in it."""
    root = tab.get("root") if isinstance(tab, dict) else None
    if not isinstance(root, dict):
        return tab
    left = _prune_tree(root, wanted, ours)
    if left == root:
        return tab
    if left is None or not _leaves(left):
        return None
    return dict(tab, root=_as_root(left, root))


def _left_behind(space: dict, ours) -> Optional[dict]:
    """A Space whose mirrors are all gone, without the bridge's blocks, if the user has blocks of
    their own in it; else None. (Removing their terminals makes the app add them back in a new
    Space.)"""
    tabs = [t for t in (_pruned_tab(t, {}, ours) for t in space.get("tabs", [])) if t is not None]
    theirs = any(isinstance(t, dict) and _leaves(t.get("root")) for t in tabs)
    return dict(space, tabs=tabs) if theirs else None


def merge_spaces(value, desired: dict, owned: set, prune: bool = True, keep: bool = False,
                 blocks=None, tabs=frozenset()):
    """The document value with the bridge's Spaces brought to `desired` (space id -> Space dict).

    Only Spaces whose id is in `owned` or `desired` are touched: an owned Space still desired is
    updated in place (name, folder and its own tab; unknown keys and extra tabs it gained are
    kept), one no longer desired is removed (only if `prune`), a new one is appended. With
    `keep`, an existing Space keeps its own arrangement (see keep_arrangement). `blocks` are the
    ids of the blocks the bridge made; the user's own blocks in its Spaces are kept. `tabs` are
    the ids of app tabs the bridge made (see _update). `value` is not modified; everything not
    touched is returned exactly as read."""
    if value is None:
        value = {}
    if not isinstance(value, dict) or not isinstance(value.get("spaces", []), list):
        raise ValueError("herdr-app document has an unexpected shape; leaving it alone")
    ours = owned | set(desired)
    result = copy.deepcopy(value)
    spaces = result.get("spaces", [])
    out, placed = [], set()
    for sp in spaces:
        sid = sp.get("id") if isinstance(sp, dict) else None
        if sid not in ours:
            out.append(sp)
        elif sid in desired:
            out.append(_update(sp, desired[sid], keep, blocks, tabs))
            placed.add(sid)
        elif not prune:
            out.append(sp)
        else:
            left = _left_behind(sp, blocks)
            if left is not None:
                out.append(left)
    out.extend(sp for sid, sp in desired.items() if sid not in placed)
    if out or "spaces" in result:
        result["spaces"] = out
    return result


def _users_tab(tab, wanted: dict, ours):
    """The user's own tab with the bridge's blocks in it pointed at their `wanted` content and
    those of mirrors that are gone (in `ours`, not wanted) removed; nothing else changes. A tab
    left empty stays, as an empty row."""
    root = tab.get("root") if isinstance(tab, dict) else None
    if not isinstance(root, dict):
        return tab
    leaves = _leaves(root)
    if any(bid in ours and bid not in wanted for bid in leaves):
        left = _prune_tree(root, wanted, ours)
        if left is None or not _leaves(left):
            return dict(tab, root={"type": "row", "id": root.get("id"), "children": []})
        return dict(tab, root=_as_root(left, root))

    def repoint(n):
        if not isinstance(n, dict):
            return n
        if n.get("type") == "block":
            bid = n.get("id")
            if bid in wanted and n.get("content") != wanted[bid]["content"]:
                return dict(n, content=wanted[bid]["content"])
            return n
        if not n.get("children"):
            return n
        children = [repoint(c) for c in n["children"]]
        return n if children == n["children"] else dict(n, children=children)
    new = repoint(root)
    return tab if new is root else dict(tab, root=new)


def _claim_all(tabs: list, wanted: dict) -> list:
    """`tabs` with blocks the app made for one of the bridge's mirrors under the bridge's block
    id (see _claim), wherever in the Space they are."""
    have = {bid for t in tabs if isinstance(t, dict) for bid in _leaves(t.get("root"))}
    left = {bid: b for bid, b in wanted.items() if bid not in have}
    out = []
    for tab in tabs:
        if isinstance(tab, dict) and isinstance(tab.get("root"), dict):
            root = _claim(tab["root"], left)
            for bid in _leaves(root):
                left.pop(bid, None)
            tab = dict(tab, root=root) if root != tab["root"] else tab
        out.append(tab)
    return out


def _update(existing: dict, wanted: dict, keep: bool = False, blocks=None,
            tabs=frozenset()) -> dict:
    """An owned Space brought to `wanted`. Its bridge tabs (ids in `tabs` or wanted) follow the
    herdr tabs: in herdr's order first, named as in herdr, each with its own mirrors (arranged
    as in the TUI, or as the app has them with `keep`) and the user's own blocks. A bridge tab
    no longer wanted stays only while the user's own blocks are in it. The user's own tabs come
    after, as they are; a mirror the user put in one stays there (and nowhere else) until it
    goes."""
    updated = dict(existing)
    updated["name"] = wanted["name"]
    # The folder is set when the Space is created and kept after (it would otherwise flip with
    # pane order, and the user may have changed it in the app).
    updated.setdefault("folder", wanted["folder"])
    every = {bid: b for t in wanted["tabs"] for bid, b in _leaves(t["root"]).items()}
    bridge = set(tabs) | {t["id"] for t in wanted["tabs"]}
    old_tabs = _claim_all(list(existing.get("tabs", [])), every)
    by_id = {t.get("id"): t for t in old_tabs if isinstance(t, dict)}
    in_users_tabs = {bid for tid, t in by_id.items() if tid not in bridge
                     for bid in _leaves(t.get("root")) if bid in every}
    placed, out = set(), []
    for mine in wanted["tabs"]:
        root = mine["root"]
        if in_users_tabs & set(_leaves(root)):
            left = _prune_tree(root, {b: every[b] for b in _leaves(root)
                                      if b not in in_users_tabs}, in_users_tabs)
            if left is None:
                continue  # every mirror of it is in the user's own tabs
            root = _as_root(left, root)
        old = by_id.get(mine["id"])
        if old is not None and isinstance(old.get("root"), dict):
            if keep:
                root = keep_arrangement(old["root"], root, blocks)
            elif blocks is not None:
                root = tui_arrangement(old["root"], root, blocks)
            mine = dict(old, name=mine["name"], root=root)
        else:
            mine = dict(mine, root=root)
        out.append(mine)
        placed.add(mine["id"])
    for tab in old_tabs:
        tid = tab.get("id") if isinstance(tab, dict) else None
        if tid in placed:
            continue
        if tid in bridge:  # its herdr tab closed, or it lost its last mirror
            left = _pruned_tab(tab, {}, blocks)
        else:  # the user's own tab: only the bridge's blocks in it are kept up to date
            left = _users_tab(tab, every, set() if blocks is None else blocks)
        if left is not None:
            out.append(left)
    updated["tabs"] = out
    return updated


def _block_sizes(value) -> dict:
    """Terminal address -> its Space and its block's width and height as shares of the tab."""
    sizes = {}
    spaces = value.get("spaces") if isinstance(value, dict) else None
    for sp in spaces or []:
        for tab in (sp.get("tabs") or []) if isinstance(sp, dict) else []:
            root = tab.get("root") if isinstance(tab, dict) else None
            boxes = app_boxes(root)
            for bid, block in _leaves(root).items():
                if _is_terminal(block) and bid in boxes:
                    x0, y0, x1, y1 = boxes[bid]
                    sizes[block["content"]["terminal"]] = (
                        sp.get("id"), round(x1 - x0, 5), round(y1 - y0, 5))
    return sizes


def _tab_ids(value, space_ids) -> set:
    """The ids of the tabs of the Spaces `space_ids` in a document value."""
    spaces = value.get("spaces") if isinstance(value, dict) else None
    return {t.get("id") for sp in spaces or [] if isinstance(sp, dict)
            and sp.get("id") in space_ids for t in sp.get("tabs") or [] if isinstance(t, dict)}


class SpaceSync:
    """Keeps the bridge's Spaces in the `herdr-app` doc in step with `sync(workspaces)`."""

    def __init__(self, core, session: str, scope: Optional[str] = None):
        self.core = core
        self.session = session
        # A bridge limited to one workspace (--workspace) keeps its own state file, so parallel
        # throwaway bridges in one session never sweep each other's Spaces.
        suffix = f"@{scope}" if scope else ""  # '@' never occurs in a session name here
        self.state_name = f"spaces-{session}{suffix}.json"
        self._warned_shape = False
        self.resized = set()  # by the last sync(): addresses of the terminals it added, or whose block it resized
        self._addresses = set()  # every mirror address this bridge put in a Space

    def forget_addresses(self) -> None:
        """Forget the mirror addresses put in Spaces so far, as a starting bridge knows none: after
        herdr-core comes back the bridge takes its mirrors up again one by one, and a block whose
        mirror is not taken up yet must not count as dead before every pane is listed."""
        self._addresses = set()

    @property
    def state_path(self) -> Path:
        return state_dir() / self.state_name

    def owned_ids(self) -> set:
        try:
            return set(json.loads(self.state_path.read_text()).get("ids", []))
        except (OSError, ValueError, AttributeError):
            return set()

    def _state(self) -> dict:
        try:
            state = json.loads(self.state_path.read_text())
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def made_tabs(self) -> set:
        """Ids of the app tabs the bridge made (bridges before tabs were mirrored made only each
        Space's first, which `sync` always counts)."""
        tabs = self._state().get("tabs")
        return set(tabs) if isinstance(tabs, list) else set()

    def app_tab(self, workspace_key: str, herdr_tab: str) -> str:
        """The app tab id of a herdr tab of the workspace."""
        return app_tab_id(self.session, workspace_key, herdr_tab,
                          self.first_tabs().get(workspace_key))

    def first_tabs(self) -> dict:
        """Workspace key -> the herdr tab that keeps the workspace's first app tab id."""
        first = self._state().get("first")
        return dict(first) if isinstance(first, dict) else {}

    def made_blocks(self) -> Optional[set]:
        """Ids of the blocks the bridge put in its Spaces; None if a bridge that didn't record
        them wrote the state (the app's own block ids look the same, so they can't be told)."""
        try:
            state = json.loads(self.state_path.read_text())
            if "blocks" in state:
                return set(state["blocks"])
            return None if state.get("ids") else set()
        except FileNotFoundError:
            return set()
        except (OSError, ValueError, AttributeError, TypeError):
            return None

    def _store(self, ids, blocks, tabs=(), first=None) -> None:
        """Record the bridge's Space ids, block ids (None: not known, so not recorded), app tab
        ids and which herdr tab keeps each workspace's first app tab id."""
        path = self.state_path
        state = {"session": self.session, "ids": sorted(ids)}
        if blocks is not None:
            state["blocks"] = sorted(blocks)
        state["tabs"] = sorted(tabs)
        state["first"] = dict(sorted((first or {}).items()))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state))
            os.replace(tmp, path)
        except OSError:
            log.exception("could not write %s", path)

    def _removable(self, value, owned: set, wanted: dict, made: Optional[set], prune: bool):
        """The ids of the blocks in the bridge's Spaces that go if they aren't wanted; None if
        the bridge's can't be told from the app's (see _prune_tree). While not every pane is
        listed yet (not `prune`), blocks of mirrors not adopted so far must keep their place."""
        if prune and made is None:
            return None
        now = {b["content"]["terminal"] for b in wanted.values()}
        gone = self._addresses - now  # also in blocks the app made for a mirror (see _claim)
        spaces = value.get("spaces") if isinstance(value, dict) else None
        dead = {bid for sp in (spaces if isinstance(spaces, list) else [])
                if isinstance(sp, dict) and sp.get("id") in owned
                for tab in sp.get("tabs", []) if isinstance(tab, dict)
                for bid, b in _leaves(tab.get("root")).items()
                if _is_terminal(b) and b["content"]["terminal"] in gone}
        return set(wanted) | dead | (made if prune else set())

    def sync(self, workspaces, prune: bool = True, keep: bool = False) -> bool:
        """Read-modify-write the doc so the bridge's Spaces are `workspaces` (DesiredSpace items).
        `keep`: Spaces that exist keep the app's arrangement (only blocks are added/removed).
        Retried on a version conflict. True if the doc is as wanted; never raises."""
        self.resized = set()
        # The first herdr tab of a Space keeps its first app tab id for good (an older bridge's
        # one tab, so the upgrade moves nothing it needn't): an app tab's id follows its herdr
        # tab, never its position, and is the same after a restart.
        # Taken from herdr's tab list (sent before any pane), not from the panes seen so far.
        first = self.first_tabs()
        for ws in workspaces:
            if ws.blocks and ws.tabs and ws.key not in first:
                first[ws.key] = ws.tabs[0][0]
        desired = desired_spaces(self.session, workspaces, first)
        owned = self.owned_ids()
        if not desired and not owned:
            return True  # nothing of ours anywhere: do not even read the doc
        # Remember the ids before writing, so a crash between write and bookkeeping leaks nothing.
        wanted = {bid: b for sp in desired.values() for tab in sp["tabs"]
                  for bid, b in _leaves(tab["root"]).items()}
        self._addresses |= {b["content"]["terminal"] for b in wanted.values()}
        # Ids unknown (an older bridge's state) stay so until a full sync has cleaned up.
        made = self.made_blocks()
        known = None if made is None else made | set(wanted)
        made_tabs = self.made_tabs()
        tabs_now = {tab["id"] for sp in desired.values() for tab in sp["tabs"]}
        bridge_tabs = made_tabs | tabs_now | {tab_id(self.session, ws.key) for ws in workspaces}
        self._store(owned | set(desired), known, made_tabs | tabs_now, first)
        for attempt in range(MAX_TRIES):
            try:
                version, value = self.core.doc_get(DOC)
                ours = owned | set(desired)
                new = merge_spaces(value, desired, ours, prune, keep,
                                   self._removable(value, ours, wanted, made, prune), bridge_tabs)
                # bridge tabs kept for the user's blocks stay the bridge's
                kept = tabs_now | (bridge_tabs & _tab_ids(new, ours))
                if new != (value if value is not None else {}):
                    self.core.doc_set(DOC, new, version)
                    before = _block_sizes(value)
                    self.resized = {address for address, size in _block_sizes(new).items()
                                    if before.get(address) != size}
                    log.info("spaces: wrote %s at version %s (%d bridge spaces)", DOC, version,
                             len(desired))
            except DocConflict:
                log.info("spaces: %s changed under us; retrying (%d/%d)", DOC, attempt + 1,
                         MAX_TRIES)
                continue
            except ValueError as e:  # a doc shape we don't know: leave it, say so once
                if not self._warned_shape:
                    log.warning("spaces: %s", e)
                    self._warned_shape = True
                return False
            except Exception:
                log.exception("spaces: could not update %s", DOC)
                return False
            # `first` is never forgotten: a Space whose mirrors all went (or a clean stop) must
            # not hand the first app tab id to another herdr tab when mirrors come back.
            if prune:
                self._store(set(desired), set(wanted), kept, first)
            else:
                self._store(owned | set(desired), known, made_tabs | kept, first)
            return True
        log.error("spaces: gave up updating %s after %d version conflicts", DOC, MAX_TRIES)
        return False
