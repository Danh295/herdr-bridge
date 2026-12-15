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

from .control import state_dir
from .ports import DocConflict

log = logging.getLogger("herdr_bridge")

DOC = "herdr-app"
MAX_TRIES = 5


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(("herdr-bridge",) + parts).encode()).hexdigest()[:32]


def space_id(session: str, workspace_key: str) -> str:
    return "sp" + _digest(session, workspace_key)


def tab_id(session: str, workspace_key: str) -> str:
    return "tb" + _digest(session, workspace_key, "tab")


def block_id(session: str, workspace_key: str, pane_id: str) -> str:
    return "p" + _digest(session, workspace_key, "block", pane_id)


@dataclass
class DesiredSpace:
    """One workspace's Space: its key (workspace id), name, folder, (pane id, mirror address)
    blocks, and the Place of each pane in herdr (pane id -> Place; any may be missing)."""
    key: str
    name: str
    folder: str
    blocks: list = field(default_factory=list)
    places: dict = field(default_factory=dict)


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


def _root(session: str, ws: DesiredSpace, root_id: str) -> dict:
    """The Space's root row: the panes arranged as in herdr. Tabs stand side by side, then any
    pane whose place isn't known."""
    addresses = dict(ws.blocks)
    tabs = {}  # herdr tab id -> [(pane id, Place)]
    for pane_id, _ in ws.blocks:
        if pane_id in ws.places:
            tabs.setdefault(ws.places[pane_id].tab_id, []).append((pane_id, ws.places[pane_id]))

    def leaf(pane_id):
        return {"type": "block", "id": block_id(session, ws.key, pane_id),
                "content": {"terminal": addresses[pane_id]}}

    def sid(pane_ids):
        return split_id(session, ws.key, sorted(pane_ids))

    children = [_arrange(panes, leaf, sid) for panes in tabs.values()]
    children += [leaf(p) for p, _ in ws.blocks if p not in ws.places]
    if len(children) == 1 and children[0]["type"] == "row":
        children = children[0]["children"]
    return {"type": "row", "id": root_id, "children": children}


def desired_spaces(session: str, workspaces) -> dict:
    """space id -> the Space dict for `workspaces` (DesiredSpace items with at least one block)."""
    out = {}
    for ws in workspaces:
        if not ws.blocks:
            continue
        tid = tab_id(session, ws.key)
        out[space_id(session, ws.key)] = {
            "id": space_id(session, ws.key),
            "name": ws.name,
            "folder": ws.folder,
            "tabs": [{
                "id": tid,
                "name": "main",
                "root": _root(session, ws, tid),
            }],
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


def _prune_tree(node, wanted: dict):
    """`node` with terminal blocks not in `wanted` (block id -> wanted block) removed, the rest
    pointed at their wanted content, and splits left with one child replaced by that child (it
    takes the split's size). Blocks without a terminal (the user's own mods) are kept. None if
    nothing is left."""
    if not isinstance(node, dict):
        return node
    if node.get("type") == "block":
        content = node.get("content")
        is_terminal = isinstance(content, dict) and "terminal" in content
        if node.get("id") in wanted:
            return dict(node, content=wanted[node["id"]]["content"])
        return None if is_terminal else node
    if "children" not in node:
        return node
    children = [c for c in (_prune_tree(c, wanted) for c in node.get("children") or [])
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


def keep_arrangement(existing_root, wanted_root) -> dict:
    """The Space tab tree as the app has it, brought up to date with `wanted_root`'s blocks:
    blocks of mirrors that are gone are removed, kept mirrors keep their place (with their
    current address), and new mirrors are added at the end of the root. Used while the desktop
    app is open, so the app's own arrangement is never overwritten by the TUI's."""
    wanted = _leaves(wanted_root)
    if not isinstance(existing_root, dict):
        return wanted_root
    root = _prune_tree(existing_root, wanted)
    if root is None:
        return wanted_root
    have = _leaves(root)
    new = [dict(b) for bid, b in wanted.items() if bid not in have]
    for b in new:
        b.pop("size", None)
    if root.get("type") == "block":  # one block left as root: wrap it to append beside it
        root = {"type": "row", "children": [root]}
    if new:
        root = dict(root, children=list(root.get("children", [])) + new)
    root["id"] = existing_root.get("id", wanted_root.get("id"))
    root.pop("size", None)
    return root


def merge_spaces(value, desired: dict, owned: set, prune: bool = True, keep: bool = False):
    """The document value with the bridge's Spaces brought to `desired` (space id -> Space dict).

    Only Spaces whose id is in `owned` or `desired` are touched: an owned Space still desired is
    updated in place (name, folder and its own tab; unknown keys and extra tabs it gained are
    kept), one no longer desired is removed (only if `prune`), a new one is appended. With
    `keep`, an existing Space keeps its own arrangement (see keep_arrangement). `value` is not
    modified; everything not touched is returned exactly as read."""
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
            out.append(_update(sp, desired[sid], keep))
            placed.add(sid)
        elif not prune:
            out.append(sp)
    out.extend(sp for sid, sp in desired.items() if sid not in placed)
    if out or "spaces" in result:
        result["spaces"] = out
    return result


def _update(existing: dict, wanted: dict, keep: bool = False) -> dict:
    updated = dict(existing)
    updated["name"] = wanted["name"]
    # The folder is set when the Space is created and kept after (it would otherwise flip with
    # pane order, and the user may have changed it in the app).
    updated.setdefault("folder", wanted["folder"])
    mine = wanted["tabs"][0]
    if keep:
        old = next((t for t in existing.get("tabs", [])
                    if isinstance(t, dict) and t.get("id") == mine["id"]), None)
        if old is not None:
            mine = dict(old, root=keep_arrangement(old.get("root"), mine["root"]))
    updated["tabs"] = [mine] + [t for t in existing.get("tabs", [])
                                if isinstance(t, dict) and t.get("id") != mine["id"]]
    return updated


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
        self.wrote = False  # the last sync() changed the doc

    @property
    def state_path(self) -> Path:
        return state_dir() / self.state_name

    def owned_ids(self) -> set:
        try:
            return set(json.loads(self.state_path.read_text()).get("ids", []))
        except (OSError, ValueError, AttributeError):
            return set()

    def _store(self, ids) -> None:
        path = self.state_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"session": self.session, "ids": sorted(ids)}))
            os.replace(tmp, path)
        except OSError:
            log.exception("could not write %s", path)

    def sync(self, workspaces, prune: bool = True, keep: bool = False) -> bool:
        """Read-modify-write the doc so the bridge's Spaces are `workspaces` (DesiredSpace items).
        `keep`: Spaces that exist keep the app's arrangement (only blocks are added/removed).
        Retried on a version conflict. True if the doc is as wanted; never raises."""
        self.wrote = False
        desired = desired_spaces(self.session, workspaces)
        owned = self.owned_ids()
        if not desired and not owned:
            return True  # nothing of ours anywhere: do not even read the doc
        # Remember the ids before writing, so a crash between write and bookkeeping leaks nothing.
        self._store(owned | set(desired))
        for attempt in range(MAX_TRIES):
            try:
                version, value = self.core.doc_get(DOC)
                new = merge_spaces(value, desired, owned | set(desired), prune, keep)
                if new != (value if value is not None else {}):
                    self.core.doc_set(DOC, new, version)
                    self.wrote = True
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
            self._store(set(desired) if prune else owned | set(desired))
            return True
        log.error("spaces: gave up updating %s after %d version conflicts", DOC, MAX_TRIES)
        return False
