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
    """One workspace's Space: its key (workspace id), name, folder and (pane id, mirror address)
    blocks in order."""
    key: str
    name: str
    folder: str
    blocks: list = field(default_factory=list)


def space_name(label: str, session: str) -> str:
    return label if session == "default" else f"{label} ({session})"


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
                "root": {"type": "row", "id": tid, "children": [
                    {"type": "block", "id": block_id(session, ws.key, pane_id),
                     "content": {"terminal": address}} for pane_id, address in ws.blocks]},
            }],
        }
    return out


def merge_spaces(value, desired: dict, owned: set, prune: bool = True):
    """The document value with the bridge's Spaces brought to `desired` (space id -> Space dict).

    Only Spaces whose id is in `owned` or `desired` are touched: an owned Space still desired is
    updated in place (name, folder and its own tab; unknown keys and extra tabs it gained are
    kept), one no longer desired is removed (only if `prune`), a new one is appended. `value` is
    not modified; everything not touched is returned exactly as read."""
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
            out.append(_update(sp, desired[sid]))
            placed.add(sid)
        elif not prune:
            out.append(sp)
    out.extend(sp for sid, sp in desired.items() if sid not in placed)
    if out or "spaces" in result:
        result["spaces"] = out
    return result


def _update(existing: dict, wanted: dict) -> dict:
    updated = dict(existing)
    updated["name"] = wanted["name"]
    # The folder is set when the Space is created and kept after (it would otherwise flip with
    # pane order, and the user may have changed it in the app).
    updated.setdefault("folder", wanted["folder"])
    mine = wanted["tabs"][0]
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

    def sync(self, workspaces, prune: bool = True) -> bool:
        """Read-modify-write the doc so the bridge's Spaces are `workspaces` (DesiredSpace items).
        Retried on a version conflict. True if the doc is as wanted; never raises."""
        desired = desired_spaces(self.session, workspaces)
        owned = self.owned_ids()
        if not desired and not owned:
            return True  # nothing of ours anywhere: do not even read the doc
        # Remember the ids before writing, so a crash between write and bookkeeping leaks nothing.
        self._store(owned | set(desired))
        for attempt in range(MAX_TRIES):
            try:
                version, value = self.core.doc_get(DOC)
                new = merge_spaces(value, desired, owned | set(desired), prune)
                if new != (value if value is not None else {}):
                    self.core.doc_set(DOC, new, version)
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
