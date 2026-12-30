"""Real HerdrPort over one herdr session's unix socket (newline-delimited JSON)."""
from __future__ import annotations

import json
import os
import queue
import socket
import threading
import time
import logging
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterator, Optional

from .ports import (AgentPane, HerdrEvent, HerdrPort, LayoutChanged, ListingComplete, PaneClosed,
                    PanePresent, PaneResized, Place, Size, SocketClosed, StatusChanged, Tab,
                    TabsChanged, WorkspaceRenamed)

log = logging.getLogger("herdr_bridge")

DEFAULT_SOCKET = Path.home() / ".config" / "herdr" / "herdr.sock"

# Session-wide event types the bridge listens to. Closing a whole workspace emits only
# workspace.closed (no pane.closed per pane), so that is subscribed too. layout.updated is
# ticket 04's (it becomes PaneResized).
RESYNC_SECONDS = 2.0
RESYNC = object()  # queue marker: time to re-read the layouts
RELIST = object()  # queue marker: announce every pane again (relist, ticket 08)

SUBSCRIPTIONS = ["pane.created", "pane.closed", "pane.agent_detected", "workspace.closed",
                 "layout.updated", "workspace.renamed", "tab.created", "tab.closed", "tab.renamed",
                 "tab.moved"]
TAB_EVENTS = ("tab_created", "tab_closed", "tab_renamed", "tab_moved")


def socket_path_from_env() -> str:
    return os.environ.get("HERDR_SOCKET_PATH") or str(DEFAULT_SOCKET)


def session_name(socket_path: str) -> str:
    """`default` for ~/.config/herdr/herdr.sock, `<name>` for .../sessions/<name>/herdr.sock,
    else the socket path itself (still a stable identity)."""
    p = Path(socket_path).expanduser()
    if p.parent.parent.name == "sessions":
        return p.parent.name
    if p == DEFAULT_SOCKET:
        return "default"
    return str(p)


def inner_sizes(layouts) -> dict:
    """pane_id -> Size. The API only gives rects. Inner size = rect when the pane is alone in
    its tab, rect - 2 per axis when the tab is split (CONFIRMED live, ticket 01 + 04). In a
    zoomed tab the rects stay those of the unzoomed layout, but the zoomed (focused) pane
    fills the tab area minus the same 1-cell border: area - 2 (CONFIRMED live, ticket 04)."""
    sizes = {}
    for layout in layouts:
        panes = layout.get("panes", [])
        border = 2 if len(panes) > 1 else 0
        for p in panes:
            r = p["rect"]
            sizes[p["pane_id"]] = Size(max(1, r["width"] - border), max(1, r["height"] - border))
        area = layout.get("area")
        if layout.get("zoomed") and len(panes) > 1 and area:
            zoomed = next((p["pane_id"] for p in panes if p.get("focused")),
                          layout.get("focused_pane_id"))
            if zoomed in sizes:
                sizes[zoomed] = Size(max(1, area["width"] - 2), max(1, area["height"] - 2))
    return sizes


def pane_places(layouts) -> dict:
    """pane_id -> Place. In a zoomed tab the rects stay those of the unzoomed layout, which is
    the arrangement wanted here."""
    return {p["pane_id"]: Place(layout.get("tab_id", ""), p["rect"]["x"], p["rect"]["y"],
                                p["rect"]["width"], p["rect"]["height"])
            for layout in layouts for p in layout.get("panes", [])}


def tabs_from_snapshot(snapshot, workspace_id: Optional[str] = None) -> tuple:
    """The snapshot's tabs (of `workspace_id`, if given) in herdr's order."""
    tabs = [Tab(t["tab_id"], t.get("workspace_id", ""), t.get("label") or "", t.get("number", 0))
            for t in snapshot.get("tabs", [])
            if not workspace_id or t.get("workspace_id") == workspace_id]
    return tuple(sorted(tabs, key=lambda t: (t.workspace_id, t.number)))


def panes_from_snapshot(snapshot, workspace_id: Optional[str] = None) -> list:
    labels = {w["workspace_id"]: w.get("label") or w["workspace_id"]
              for w in snapshot.get("workspaces", [])}
    sizes = inner_sizes(snapshot.get("layouts", []))
    places = pane_places(snapshot.get("layouts", []))
    out = []
    for p in snapshot.get("panes", []):
        if workspace_id and p.get("workspace_id") != workspace_id:
            continue
        if p["pane_id"] not in sizes:
            continue  # not laid out (shouldn't happen); no size to give a mirror
        out.append(AgentPane(
            pane_id=p["pane_id"],
            workspace_label=labels.get(p.get("workspace_id"), p.get("workspace_id", "")),
            agent=p.get("agent"),
            status=p.get("agent_status") or "unknown",
            inner_size=sizes[p["pane_id"]],
            workspace_id=p.get("workspace_id", ""),
            cwd=p.get("cwd") or "",
            terminal_id=p.get("terminal_id") or "",
            place=places.get(p["pane_id"]),
        ))
    return out


class EventTranslator:
    """Turns raw herdr socket events into bridge events (pure; `list_panes` is injected).

    Payloads are `{"event": "pane_created", "data": {...}}` (names use underscores; see
    docs/FINDINGS.md). pane_created carries a pane without its agent or workspace label, so
    the pane is re-read from a snapshot. It remembers each pane's workspace because closing a
    workspace emits no pane.closed events. Tab events re-read the tabs (`list_tabs`)."""

    def __init__(self, list_panes: Callable[[], list], list_tabs: Callable[[], tuple] = tuple):
        self.list_panes = list_panes
        self.list_tabs = list_tabs
        self.tabs = None  # the tabs last announced
        self.pane_workspace = {}  # pane_id -> workspace_id, every pane announced and still open
        self.pane_size = {}       # pane_id -> last inner size announced (ticket 04)
        self.pane_place = {}      # pane_id -> last place announced

    def seed(self, panes) -> list:
        """The startup listing, as PanePresent events."""
        for p in panes:
            self.pane_workspace[p.pane_id] = p.workspace_id
            self.pane_size[p.pane_id] = p.inner_size
            if p.place is not None:
                self.pane_place[p.pane_id] = p.place
        return [PanePresent(p) for p in panes]

    def seed_tabs(self, tabs) -> list:
        """TabsChanged if `tabs` (in herdr's order) aren't the ones last announced."""
        tabs = tuple(tabs)
        if tabs == self.tabs:
            return []
        self.tabs = tabs
        return [TabsChanged(tabs)]

    def translate(self, msg: dict) -> list:
        data = msg.get("data") or {}
        kind = msg.get("event")
        if kind in TAB_EVENTS:
            return self.seed_tabs(self.list_tabs())
        if kind in ("pane_created", "pane_agent_detected"):
            pane_id = (data.get("pane") or data).get("pane_id")
            for p in self.list_panes():
                if p.pane_id == pane_id:
                    if kind == "pane_agent_detected" and data.get("agent"):
                        p = replace(p, agent=data["agent"])  # the event is fresher than the snapshot
                    return self.seed([p])
            return []  # closed again already, or outside the bridge's workspace
        if kind == "pane_closed":
            self.pane_workspace.pop(data.get("pane_id"), None)
            self.pane_size.pop(data.get("pane_id"), None)
            self.pane_place.pop(data.get("pane_id"), None)
            return [PaneClosed(data["pane_id"])]
        if kind == "workspace_closed":
            gone = [p for p, w in self.pane_workspace.items() if w == data.get("workspace_id")]
            for p in gone:
                del self.pane_workspace[p]
                self.pane_size.pop(p, None)
                self.pane_place.pop(p, None)
            return [PaneClosed(p) for p in gone]
        if kind == "workspace_renamed":
            # data: {"label", "type": "workspace_renamed", "workspace_id"} (docs/FINDINGS.md)
            if data.get("workspace_id") and data.get("label"):
                return [WorkspaceRenamed(data["workspace_id"], data["label"])]
            return []
        if kind == "layout_updated":
            return self.resync([data.get("layout") or {}])
        return []

    def resync(self, layouts, tabs=None) -> list:
        """TabsChanged if `tabs` (given) changed, PaneResized for every known pane whose inner
        size in `layouts` differs from the last one announced, then one LayoutChanged with the
        panes whose place does. Used for `layout_updated` and for the periodic re-read that
        catches terminal-window resizes, which herdr announces with no event (docs/FINDINGS.md),
        and tab changes whose event was missed."""
        out = [] if tabs is None else self.seed_tabs(tabs)
        for pane_id, size in inner_sizes(layouts).items():
            if pane_id in self.pane_size and self.pane_size[pane_id] != size:
                self.pane_size[pane_id] = size
                out.append(PaneResized(pane_id, size))
        moved = {pane_id: place for pane_id, place in pane_places(layouts).items()
                 if pane_id in self.pane_place and self.pane_place[pane_id] != place}
        if moved:
            self.pane_place.update(moved)
            out.append(LayoutChanged(moved))
        return out


def status_event(pane_id: str, msg: dict) -> Optional[StatusChanged]:
    """A per-pane `pane.agent_status_changed` message as a StatusChanged (None for anything else).
    Payload: {"event": "pane.agent_status_changed", "data": {"agent", "agent_status", "pane_id"}}
    (note: dots here, unlike the underscored session-wide events; docs/FINDINGS.md)."""
    data = msg.get("data") or {}
    if msg.get("event") != "pane.agent_status_changed" or not data.get("agent_status"):
        return None
    return StatusChanged(data.get("pane_id") or pane_id, data["agent_status"], data.get("agent") or None)


class HerdrError(RuntimeError):
    pass


class HerdrSocket(HerdrPort):
    def __init__(self, socket_path: Optional[str] = None, workspace_id: Optional[str] = None):
        """workspace_id limits the bridge to one workspace (used by tests and manual runs so
        the user's real agents are never attached to)."""
        self.socket_path = socket_path or socket_path_from_env()
        self.workspace_id = workspace_id
        self._out = queue.Queue()  # what the reader threads hand to events()
        self._status_subs = {}  # pane_id -> its per-pane subscription socket
        self._subs_lock = threading.Lock()

    @property
    def session(self) -> str:
        return session_name(self.socket_path)

    def _connect(self) -> socket.socket:
        s = socket.socket(socket.AF_UNIX)
        s.connect(os.path.expanduser(self.socket_path))
        return s

    def request(self, method: str, params: Optional[dict] = None):
        with self._connect() as s:
            s.sendall((json.dumps({"id": "bridge", "method": method,
                                   "params": params or {}}) + "\n").encode())
            line = _read_line(s.makefile("rb"))
        if line is None:
            raise HerdrError(f"{method}: socket closed")
        reply = json.loads(line)
        if "error" in reply:
            raise HerdrError(f"{method}: {reply['error']}")
        return reply["result"]

    def pane_elsewhere(self, pane_id: str) -> bool:
        """A pane that exists in a workspace other than the one this bridge is limited to."""
        if not self.workspace_id:
            return False
        try:
            pane = self.request("pane.get", {"pane_id": pane_id})["pane"]
        except HerdrError:
            return False  # herdr says there is no such pane: not somebody else's
        # (a transport/parse failure propagates: the bridge then leaves that mirror alone)
        return pane.get("workspace_id") != self.workspace_id

    def layouts(self) -> list:
        layouts = self.request("session.snapshot")["snapshot"].get("layouts", [])
        if self.workspace_id:
            layouts = [l for l in layouts if l.get("workspace_id") == self.workspace_id]
        return layouts

    def resize_pane(self, pane_id: str, direction: str, amount: float) -> None:
        self.request("pane.resize", {"pane_id": pane_id, "direction": direction,
                                     "amount": amount})

    def agent_panes(self) -> list:
        return panes_from_snapshot(self.request("session.snapshot")["snapshot"], self.workspace_id)

    def tabs(self) -> tuple:
        return tabs_from_snapshot(self.request("session.snapshot")["snapshot"], self.workspace_id)

    def _listing(self, translator) -> list:
        """The tabs (first: the Spaces' first tab ids come from their order), then every pane."""
        snapshot = self.request("session.snapshot")["snapshot"]
        return (translator.seed_tabs(tabs_from_snapshot(snapshot, self.workspace_id))
                + translator.seed(panes_from_snapshot(snapshot, self.workspace_id)))

    @staticmethod
    def _translate_with_retry(translator, line, attempts=3, delay=0.3) -> list:
        """A failed snapshot read must not lose the event for good (pane_agent_detected fires
        only once per pane), so retry briefly before giving up on it."""
        for attempt in range(attempts):
            try:
                return translator.translate(json.loads(line))
            except (HerdrError, OSError, ValueError, KeyError):
                if attempt == attempts - 1:
                    log.exception("could not handle herdr event: %s", line.strip()[:200])
                else:
                    time.sleep(delay)
        return []

    def events(self) -> Iterator[HerdrEvent]:
        # Subscribe before listing so no event between the two is lost.
        sub = self._connect()
        sub.sendall((json.dumps({"id": "bridge-sub", "method": "events.subscribe", "params": {
            "subscriptions": [{"type": t} for t in SUBSCRIPTIONS]}}) + "\n").encode())
        stream = sub.makefile("rb")
        ended = threading.Event()  # stops the resync ticker when this stream ends
        try:
            ack = _read_line(stream)
            if ack is None:
                yield SocketClosed()
                return
            translator = EventTranslator(self.agent_panes, self.tabs)
            yield from self._listing(translator)
            yield ListingComplete()
            self._out = out = queue.Queue()  # fresh per call: nothing stale from an earlier stream
            threading.Thread(target=self._pump_session_stream, args=(stream, out),
                             daemon=True).start()
            threading.Thread(target=self._tick_resync, args=(out, ended), daemon=True).start()
            while True:
                item = out.get()  # a session-stream line, a StatusChanged, or RESYNC
                if item is None:
                    break
                if isinstance(item, StatusChanged):
                    yield item
                elif item is RESYNC:
                    yield from self._resync(translator)
                elif item is RELIST:
                    yield from self._relist(translator, out)
                else:
                    yield from self._translate_with_retry(translator, item)
            yield SocketClosed()
        finally:
            ended.set()
            stream.close()
            sub.close()

    def relist(self) -> None:
        self._out.put(RELIST)

    def _relist(self, translator, out) -> list:
        """Every pane again, then ListingComplete. If herdr can't be read, tried again later: the
        bridge holds no mirror until this listing comes."""
        try:
            listing = self._listing(translator)
        except (HerdrError, OSError, ValueError, KeyError):
            log.warning("could not list panes again; will try again in %ss", RESYNC_SECONDS)
            threading.Timer(RESYNC_SECONDS, out.put, (RELIST,)).start()
            return []
        return listing + [ListingComplete()]

    # ---- periodic layout re-read ----
    # herdr sends no event when the terminal window resizes (docs/FINDINGS.md), so every
    # RESYNC_SECONDS the layouts are re-read and real size changes become PaneResized.

    def _tick_resync(self, out, ended):
        while not ended.wait(RESYNC_SECONDS):
            out.put(RESYNC)

    def _resync(self, translator) -> list:
        try:
            snapshot = self.request("session.snapshot")["snapshot"]
            return translator.resync(snapshot.get("layouts", []),
                                     tabs_from_snapshot(snapshot, self.workspace_id))
        except (HerdrError, OSError, ValueError, KeyError):
            log.warning("could not re-read layouts; will try again in %ss", RESYNC_SECONDS)
            return []

    # ---- per-pane agent status (ticket 05) ----
    # Session-wide `pane.updated` does NOT fire on agent status changes (docs/FINDINGS.md), so
    # each tracked pane gets its own `pane.agent_status_changed` subscription, whose events are
    # merged into events() through self._out.

    def _pump_session_stream(self, stream, out):
        try:
            while True:
                line = _read_line(stream)
                if line is None:
                    break
                out.put(line)
        except (OSError, ValueError):
            pass
        finally:
            out.put(None)

    def track_pane(self, pane_id: str) -> None:
        with self._subs_lock:
            if pane_id in self._status_subs:
                return
        sub = None
        try:
            sub = self._connect()
            sub.settimeout(5)
            sub.sendall((json.dumps({"id": "bridge-status", "method": "events.subscribe", "params": {
                "subscriptions": [{"type": "pane.agent_status_changed", "pane_id": pane_id}]}})
                         + "\n").encode())
            stream = sub.makefile("rb")
            ack = _read_line(stream)
            if ack is None or "error" in json.loads(ack):
                raise HerdrError(f"status subscription for {pane_id}: {ack}")
            sub.settimeout(None)
        except (HerdrError, OSError, ValueError):
            log.exception("could not subscribe to status of pane %s", pane_id)
            if sub is not None:
                sub.close()
            return
        with self._subs_lock:
            self._status_subs[pane_id] = sub
        threading.Thread(target=self._pump_status, args=(pane_id, sub, stream), daemon=True).start()
        self._sync_status(pane_id)

    def _sync_status(self, pane_id: str) -> None:
        """Changes between the snapshot a mirror was made from and the subscription opening would
        be lost, so announce the pane's current status once."""
        try:
            pane = self.request("pane.get", {"pane_id": pane_id})["pane"]
        except (HerdrError, OSError, ValueError, KeyError):
            log.warning("could not read current status of pane %s", pane_id)
            return
        # No agent named: this read can land after a newer stream event, and an agent change
        # taken from it could replace a mirror with one for an agent already gone.
        self._out.put(StatusChanged(pane_id, pane.get("agent_status") or "unknown"))

    def _pump_status(self, pane_id, sub, stream):
        try:
            while True:
                line = _read_line(stream)
                if line is None:
                    break
                event = status_event(pane_id, json.loads(line))
                if event is not None:
                    self._out.put(event)
        except (OSError, ValueError):
            pass
        finally:
            with self._subs_lock:
                if self._status_subs.get(pane_id) is sub:
                    del self._status_subs[pane_id]
            stream.close()
            sub.close()

    def untrack_pane(self, pane_id: str) -> None:
        with self._subs_lock:
            sub = self._status_subs.pop(pane_id, None)
        if sub is not None:
            try:
                sub.shutdown(socket.SHUT_RDWR)  # wakes the pump thread, which closes the socket
            except OSError:
                pass


def _read_line(stream):
    line = stream.readline()
    return line.decode() if line else None
