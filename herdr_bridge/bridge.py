"""The bridge: keeps one herdr session's panes (agent and shell) mirrored in herdr-core.

Event-driven: everything it does is a reaction to an event from the herdr port.
"""
import logging
import queue
import threading
import time
from pathlib import Path

from dataclasses import dataclass
from typing import Optional

from .naming import unique_mirror_name
from .ports import (INBOX_STATES, MIRROR_VERSION, SOURCE, AgentPane, AnchorDied, CoreLost,
                    CorePort, AppPresence, FocusChanged, HerdrPort, TuiPresence,
                    ListingComplete, MirrorEnded, MirrorSpec, PaneClosed, PanePresent,
                    LayoutChanged, PaneResized, Size, SocketClosed, StatusChanged, TabsChanged,
                    WorkspaceRenamed)
from .arrange import app_boxes, plan
from .spaces import DOC, DesiredSpace, SpaceSync, block_id, space_id, space_name

log = logging.getLogger("herdr_bridge")

# An anchor that dies within ANCHOR_QUICK_DEATH seconds of starting counts as a quick death;
# after ANCHOR_MAX_QUICK_DEATHS in a row the bridge gives up on it (e.g. its mirror is gone)
# instead of respawning it in a tight loop.
ANCHOR_QUICK_DEATH = 10.0
ANCHOR_MAX_QUICK_DEATHS = 5

# Seconds after the bridge notices the desktop app launching in which its windows attaching to
# mirrors are not taken for the phone (the mirror also forgives the few seconds before).
APP_LAUNCH_GRACE = 8.0

# While herdr-core is away (ticket 08) the bridge tries to reach it again every CORE_RETRY_SECONDS,
# and says it is still waiting every CORE_WAIT_LOG_SECONDS (each failed try is logged at debug).
CORE_RETRY_SECONDS = 2.0
CORE_WAIT_LOG_SECONDS = 60.0

def running_agent(agent, herdr_status):
    """The agent a pane event says runs in the pane: none while its status is unknown, whatever
    agent it names (herdr's last status event for an agent leaving still names it, and a late
    agent-detected is read against a snapshot taken after the agent left: docs/FINDINGS.md)."""
    return None if herdr_status == "unknown" else agent


def inbox_state(herdr_status: str) -> str:
    """herdr working|blocked|done|idle map 1:1; anything else (unknown) shows as idle."""
    return herdr_status if herdr_status in INBOX_STATES else "idle"


@dataclass
class TrackedPane:
    """Everything the bridge holds for one pane that has a mirror. Per-pane state (e.g. the
    status subscription, ticket 05) hangs here and lives exactly as long as the mirror."""
    pane_id: str
    address: str  # hc address of the mirror
    name: str
    # The agent whose Inbox status the mirror announces. None: no agent has run in the pane since
    # the mirror was made for it as a shell pane, so it has no status. The first agent sets it
    # (in place: same address and name); it stays after that agent exits (shown as idle).
    app: Optional[str]
    # Inbox state the mirror last announced (the one the bridge knows of); None: never any;
    # "": unknown (a kept or newly-agent mirror), so the next push always announces
    state: Optional[str] = "idle"
    size: Size = None            # the inner size the anchor holds (ticket 04)
    anchor_started: float = 0.0  # clock time of the last anchor start
    anchor_quick_deaths: int = 0
    workspace_label: str = ""   # to recreate the mirror after a dismissal (ticket 06)
    workspace_id: str = ""      # which Space its block lives in (ticket 11)
    cwd: str = ""               # the pane's directory, for the Space's folder (ticket 11)
    # herdr's id of the pane's terminal, as last read from its live snapshot: valid only for the
    # running herdr server (it changes on restart), so never saved, only used to recreate the mirror
    terminal_id: str = ""
    # The agent `app` names has exited (the pane is a shell now; the mirror shows it idle), so
    # the next agent named in the pane, even the same one, is a new agent starting
    agent_gone: bool = False

    def note_agent(self, agent, herdr_status):
        """Record what a pane event says about the pane's agent: status unknown is herdr's "no
        agent here"; an agent named with any other status runs; else it says nothing."""
        if herdr_status == "unknown":
            self.agent_gone = True
        elif agent is not None:
            self.agent_gone = False

    def revival_wait(self) -> str:
        """What this pane's dismissed mirror waits for, for the logs."""
        if self.app is None or self.agent_gone:
            return "an agent starting in the pane"
        return f"{self.app} blocked or done, or another agent starting"

    def as_pane(self, agent, herdr_status, place=None) -> AgentPane:
        """The pane as last seen, now running `agent` with `herdr_status`."""
        return AgentPane(self.pane_id, self.workspace_label, agent, herdr_status, self.size,
                         self.workspace_id, self.cwd, place=place, terminal_id=self.terminal_id)


class Bridge:
    def __init__(self, herdr: HerdrPort, core: CorePort, clock=time.monotonic,
                 on_stopping=lambda: None, focus_watcher=None, core_retry=CORE_RETRY_SECONDS):
        self.herdr = herdr
        self.core = core
        # Which laptop screen is in front ("tui"/"app"; None: unknown, mirrors keep following
        # their viewers as before). Every mirror is told, with its TUI pane's size.
        self.focus_watcher = focus_watcher
        self.focus = None
        # With focus detection the mirror owns the agent's size; an anchor would only take
        # herdr-core's size back from the desktop app whenever the TUI layout changes (a viewer
        # that resizes becomes the size owner again). Without it, anchors hold the TUI size.
        self.use_anchors = focus_watcher is None
        self.app_open = False  # the desktop app is running: its Spaces keep their arrangement
        self.tui_open = None   # a TUI client is attached (None: not known yet)
        self.clock = clock
        self.on_stopping = on_stopping  # called once, as the clean stop begins
        self.tracked = {}  # pane_id -> TrackedPane
        self.dismissed = {}  # pane_id -> TrackedPane of a mirror that ended unasked (ticket 06)
        self._inbox = queue.Queue()  # herdr events and core-side events, handled by run()
        # Adoption (ticket 07): live mirrors left by an earlier bridge, pane_id -> [MirrorInfo],
        # until a PanePresent adopts one or ListingComplete removes the rest.
        self._leftovers = {}
        # App Spaces (ticket 11): one per workspace, in the herdr-app doc. Nothing is pruned
        # before the startup listing is complete, so a restart does not flicker them away.
        self.spaces = SpaceSync(core, herdr.session, getattr(herdr, "workspace_id", None))
        self.workspace_labels = {}  # workspace key -> current label
        self.places = {}  # pane_id -> Place in its herdr tab, which arranges its Space
        self.tabs = {}  # workspace id -> [(herdr tab id, label)] in herdr's order: the Space's tabs
        self._spaces_ready = False
        # herdr-core restarts (ticket 08): while it is away, when it went (time.monotonic), when
        # to try again, and the mirrors held when it went (pane_id -> TrackedPane), to tell
        # which of them ended meanwhile
        self.core_retry = core_retry
        self.core_wait_log = CORE_WAIT_LOG_SECONDS
        self._core_lost_at = None
        self._next_retry = 0.0
        self._last_wait_log = 0.0
        self._lost = {}
        # mirrors held when herdr-core went, still live when it came back, until adopted or the
        # listing completes: if herdr-core goes again before, they count as held (pane_id ->
        # TrackedPane)
        self._awaiting = {}

    @property
    def mirrors(self) -> dict:
        """pane_id -> hc address."""
        return {p: t.address for p, t in self.tracked.items()}

    def run(self):
        """Handle herdr events and core-side events (anchor deaths) on this one thread: a pump
        thread feeds the herdr stream into the same queue the core adapter reports into."""
        inbox = self._inbox
        self.core.set_anchor_died_handler(lambda address: inbox.put(AnchorDied(address)))
        self.core.set_mirror_ended_handler(inbox.put)  # MirrorEnded events
        self.core.set_core_lost_handler(lambda: inbox.put(CoreLost()))

        def pump():
            try:
                for event in self.herdr.events():
                    inbox.put(event)
            except Exception as e:  # a broken stream ends the bridge like a closed socket
                log.exception("herdr event stream failed")
                inbox.put(SocketClosed())
            else:
                inbox.put(SocketClosed())  # (events() ends with one already; a second is harmless)

        self._load_leftovers()
        if self.focus_watcher is not None:
            # Known before the startup listing syncs Spaces, so a bridge (re)start never
            # overwrites the arrangement of an app that is already running.
            probe = getattr(self.focus_watcher, "app_running", None)
            running = probe() if probe else None
            if running is not None:
                self.app_open = running
                self.focus_watcher.app_reported = running
        threading.Thread(target=pump, daemon=True, name="herdr-events").start()
        if self.focus_watcher is not None:
            self.focus_watcher.start(lambda focus: inbox.put(FocusChanged(focus)),
                                     lambda open_: inbox.put(AppPresence(open_)),
                                     lambda open_: inbox.put(TuiPresence(open_)))
        try:
            while True:
                try:
                    event = inbox.get(timeout=self._retry_in())
                except queue.Empty:
                    event = None
                if isinstance(event, SocketClosed):
                    log.info("herdr socket closed or stop requested; stopping")
                    break
                if self._core_lost_at is None:
                    self.handle(event)
                else:
                    self._while_core_lost(event)
        finally:
            if self.focus_watcher is not None:
                self.focus_watcher.stop()
            try:
                self.on_stopping()
            except Exception:
                log.exception("could not announce the clean stop")
            self._clean_stop()
            self.core.set_anchor_died_handler(None)
            self.core.set_mirror_ended_handler(None)
            self.core.set_core_lost_handler(None)

    def stop(self):
        """Make run() return (callable from any thread)."""
        self._inbox.put(SocketClosed())

    def handle(self, event):
        if isinstance(event, PanePresent):
            self._pane_present(event.pane)
        elif isinstance(event, PaneClosed):
            self.places.pop(event.pane_id, None)
            self._awaiting.pop(event.pane_id, None)
            self._pane_closed(event.pane_id)
        elif isinstance(event, LayoutChanged):
            self.places.update(event.places)
            if any(p in self.tracked for p in event.places):
                self._sync_spaces()
        elif isinstance(event, PaneResized):
            self._resize_anchor(event.pane_id, event.inner_size)
        elif isinstance(event, AnchorDied):
            self._anchor_died(event.address)
        elif isinstance(event, StatusChanged):
            self._status_changed(event.pane_id, event.status, event.agent)
        elif isinstance(event, ListingComplete):
            self._listing_complete()
        elif isinstance(event, MirrorEnded):
            self._mirror_ended(event)
        elif isinstance(event, FocusChanged):
            self._focus_changed(event.focus)
        elif isinstance(event, AppPresence):
            self._app_presence(event.open)
        elif isinstance(event, TuiPresence):
            self._tui_presence(event.open)
        elif isinstance(event, TabsChanged):
            if self._note_tabs(event):
                self._sync_spaces()
        elif isinstance(event, WorkspaceRenamed):
            self.workspace_labels[event.workspace_id] = event.label
            self._sync_spaces()
        elif isinstance(event, CoreLost):
            self._core_lost()

    def _note_tabs(self, event) -> bool:
        """Take herdr's tabs from `event`; True if they changed. A tab herdr no longer lists that
        a tracked pane is still placed in (herdr may announce the tab's end before the pane's)
        keeps its name and place until that pane is gone or placed elsewhere."""
        tabs = {}
        for tab in sorted(event.tabs, key=lambda t: t.number):
            tabs.setdefault(tab.workspace_id, []).append((tab.tab_id, tab.label))
        in_use = {self.places[p].tab_id for p in self.tracked if p in self.places}
        for ws, old in self.tabs.items():
            listed = {t for t, _ in tabs.get(ws, [])}
            for i, (tid, label) in enumerate(old):
                if tid in in_use and tid not in listed:
                    tabs.setdefault(ws, []).insert(i, (tid, label))
        changed, self.tabs = tabs != self.tabs, tabs
        return changed

    def _status_changed(self, pane_id, herdr_status, agent=None):
        """`agent` is how a later agent starting in the pane is noticed: herdr's agent-detected
        event fires only for the pane's first."""
        agent = running_agent(agent, herdr_status)
        tracked = self.tracked.get(pane_id)
        if tracked is not None:
            if agent and agent != tracked.app:  # its first agent, or a different one
                self._pane_present(tracked.as_pane(agent, herdr_status, self.places.get(pane_id)))
            else:
                tracked.note_agent(agent, herdr_status)
                self._push_status(tracked, inbox_state(herdr_status))
        elif pane_id in self.dismissed:
            self._maybe_revive(pane_id, herdr_status, agent)

    def _push_status(self, tracked, state):
        """Announce `state` on the mirror unless it already shows it. A failed push is logged and
        not recorded, so the next change tries again. A mirror made for a shell pane never gets
        one until an agent runs in its pane: any status lists it in the Inbox (and none can be
        cleared)."""
        if tracked.app is None or state == tracked.state:
            return
        try:
            self.core.set_status(tracked.address, tracked.pane_id, state, tracked.app)
        except Exception:
            log.exception("could not set status %s on mirror %s", state, tracked.address)
            return
        tracked.state = state

    # ---- laptop view: the agent's size follows the screen in front ----

    def _focus_changed(self, focus):
        if focus == self.focus:
            return
        log.info("laptop focus: %s", focus)
        self.focus = focus
        for tracked in list(self.tracked.values()):
            self._push_view(tracked, size=False)

    def _app_presence(self, open_):
        if open_ == self.app_open:
            return
        self.app_open = open_
        log.info("desktop app %s", "running: Spaces keep its arrangement" if open_
                 else "quit: Spaces take the TUI's arrangement")
        if open_:
            self._open_grace(APP_LAUNCH_GRACE, "the app launching")
        else:
            self._expect_app(False, list(self.tracked.values()))
            self._sync_spaces()  # the next launch shows the TUI's arrangement

    def _tui_presence(self, open_):
        """A TUI opened after the app takes the app's proportions. Only a real opening counts
        (closed -> open), not the first reading when the bridge starts."""
        was, self.tui_open = self.tui_open, open_
        if was is False and open_:
            log.info("TUI opened%s", " while the desktop app runs: taking its proportions"
                     if self.app_open else "")
            if self.app_open:
                self._take_app_proportions()

    def _take_app_proportions(self):
        """Give each herdr tab's splits the proportions its bridge Space has in the app. Layout
        events this causes don't feed back: while the app runs, Spaces keep their arrangement."""
        try:
            value = self.core.doc_get(DOC)[1] or {}
            layouts = self.herdr.layouts()
        except Exception:
            log.exception("could not read the app's or the TUI's layout")
            return
        spaces = {sp.get("id"): sp for sp in value.get("spaces", []) if isinstance(sp, dict)}
        for layout in layouts:
            pane_ids = {p["pane_id"] for p in layout.get("panes", [])}
            mine = [t for t in self.tracked.values() if t.pane_id in pane_ids]
            if not mine:
                continue
            key = mine[0].workspace_id or mine[0].workspace_label
            space = spaces.get(space_id(self.herdr.session, key)) or {}
            app_tab = self.spaces.app_tab(key, layout.get("tab_id"))
            tab = next((t for t in space.get("tabs", []) if isinstance(t, dict)
                        and t.get("id") == app_tab), None)
            if tab is None:
                continue
            ids = {block_id(self.herdr.session, key, t.pane_id): t.pane_id for t in mine}
            boxes = {ids[bid]: box for bid, box in app_boxes(tab.get("root")).items() if bid in ids}
            for pane_id, direction, amount in plan(layout, boxes):
                try:
                    self.herdr.resize_pane(pane_id, direction, amount)
                    log.info("TUI: %s edge %s by %.2f, as in the app", pane_id, direction, amount)
                except Exception:
                    log.exception("could not resize pane %s", pane_id)

    def _push_view(self, tracked, size=True):
        """Tell the mirror its TUI pane's size and/or the laptop focus. Failures are logged."""
        tui_size = tracked.size if size else None
        if tui_size is None and self.focus is None:
            return
        try:
            self.core.set_view(tracked.address, tracked.pane_id, tui_size, self.focus)
        except Exception:
            log.exception("could not tell mirror %s the laptop view", tracked.address)

    def _pane_present(self, pane):
        self.workspace_labels[pane.workspace_id or pane.workspace_label] = pane.workspace_label
        moved = pane.place is not None and pane.place != self.places.get(pane.pane_id)
        if moved:
            self.places[pane.pane_id] = pane.place
        # One mirror across shell -> agent -> shell: the pane's first agent gains a status on its
        # mirror in place, a pane whose agent is gone keeps its mirror (idle), and the same agent
        # restarting reuses it. A different agent replaces it (hc can't rename a terminal), so
        # the phone shows the right name and app.
        if pane.pane_id in self.dismissed:
            dismissed = self.dismissed[pane.pane_id]
            dismissed.terminal_id = pane.terminal_id or dismissed.terminal_id
            dismissed.size = pane.inner_size  # (resizes are not followed while herdr-core is away)
            if not self._maybe_revive(pane.pane_id, pane.status, pane.agent, pane):
                log.info("pane %s not mirrored: its mirror was dismissed (waits for %s)",
                         pane.pane_id, dismissed.revival_wait())
                return
        tracked = self.tracked.get(pane.pane_id)
        if tracked is not None:
            # A shell pane keeps whatever mirror it has (its agent's, after the agent exits). A
            # late agent-detected for an agent already gone (status unknown) is a shell pane too.
            running = running_agent(pane.agent, pane.status)
            if running is None or tracked.app in (None, running):
                if running is not None and tracked.app is None:
                    self._gain_agent(tracked, running)
                tracked.note_agent(pane.agent, pane.status)
                tracked.terminal_id = pane.terminal_id or tracked.terminal_id
                self._resize_anchor(pane.pane_id, pane.inner_size)
                # the agent exited: the kept mirror must not keep a stale status
                self._push_status(tracked, "idle" if pane.agent is None else inbox_state(pane.status))
                where = (pane.workspace_label, pane.workspace_id, pane.cwd)
                if moved or where != (tracked.workspace_label, tracked.workspace_id, tracked.cwd):
                    # its Space must follow (e.g. a rename whose event was missed)
                    (tracked.workspace_label, tracked.workspace_id, tracked.cwd) = where
                    self._sync_spaces()
                return
            log.info("pane %s now runs %s (was %s); replacing mirror %s", pane.pane_id,
                     pane.agent, tracked.app, tracked.address)
            self._pane_closed(pane.pane_id, sync_spaces=False)
        if self._adopt(pane):
            return
        taken = {t.name for t in self.tracked.values()}
        taken.update(m.name for ms in self._leftovers.values() for m in ms)
        name = unique_mirror_name(self.herdr.session, pane.workspace_label, pane.agent, taken)
        spec = MirrorSpec(
            name=name,
            labels={"source": SOURCE, "herdr_session": self.herdr.session,
                    "herdr_pane": pane.pane_id, "mirror_version": MIRROR_VERSION},
            size=pane.inner_size,
            pane_id=pane.pane_id,
            app=pane.agent,
            state=None if pane.agent is None else inbox_state(pane.status),
            terminal_id=pane.terminal_id,
            takeover=bool(getattr(self.herdr, "workspace_id", None)),
        )
        try:
            address = self.core.create_mirror(spec)
        except Exception:  # one bad pane must not stop the bridge
            log.exception("could not create mirror for pane %s", pane.pane_id)
            self._sync_spaces()  # (a replaced mirror's block must not point at its old address)
            return
        tracked = TrackedPane(pane.pane_id, address, name, pane.agent, spec.state,
                              size=spec.size, workspace_label=pane.workspace_label,
                              workspace_id=pane.workspace_id, cwd=pane.cwd,
                              terminal_id=pane.terminal_id)
        self.tracked[pane.pane_id] = tracked
        self.herdr.track_pane(pane.pane_id)
        self._start_anchor(tracked)
        self._push_view(tracked)
        self._sync_spaces()
        log.info("mirror %s (%s) for pane %s at %dx%d (%s)", name, address, pane.pane_id,
                 spec.size.cols, spec.size.rows, spec.state or "shell, no status")

    def _gain_agent(self, tracked, agent):
        """The pane's first agent since its mirror was made for a shell: the mirror announces
        its status from now on, keeping its address and (`.shell`) name, so a phone viewing it
        stays."""
        log.info("pane %s now runs %s; mirror %s keeps its address and name and gains its status",
                 tracked.pane_id, agent, tracked.address)
        tracked.app = agent
        tracked.state = ""  # unknown: the next push always announces

    def _pane_closed(self, pane_id, sync_spaces=True):
        tracked = self.tracked.pop(pane_id, None)
        if tracked is None:
            if self.dismissed.pop(pane_id, None) is not None:  # nothing left but the tracking
                self.herdr.untrack_pane(pane_id)
            return
        self.herdr.untrack_pane(pane_id)
        try:
            self.core.remove_mirror(tracked.address)
            log.info("pane %s closed; removed mirror %s", pane_id, tracked.address)
        except Exception:
            log.exception("could not remove mirror %s for closed pane %s", tracked.address, pane_id)
        # After the mirror is gone, so "pane gone" and "mirror gone" are as close together as
        # they were before anchors; the anchor's hc attach ends by itself with its terminal.
        try:
            self.core.stop_anchor(tracked.address)
        except Exception:
            log.exception("could not stop anchor of %s", tracked.address)
        if sync_spaces:
            self._sync_spaces()

    # ---- app Spaces (ticket 11) ----

    def _sync_spaces(self, prune=None):
        """Bring the bridge's Spaces in the herdr-app doc in line with the tracked mirrors (one
        Space per workspace, a block per mirror, arranged like the panes). Failures are logged inside; never raises."""
        by_ws = {}
        for t in self.tracked.values():
            key = t.workspace_id or t.workspace_label
            ws = by_ws.get(key)
            if ws is None:
                label = self.workspace_labels.get(key) or t.workspace_label or key
                ws = by_ws[key] = DesiredSpace(
                    key, space_name(label, self.herdr.session), t.cwd or str(Path.home()),
                    tabs=list(self.tabs.get(t.workspace_id, [])))
            ws.blocks.append((t.pane_id, t.address))
            if t.pane_id in self.places:
                ws.places[t.pane_id] = self.places[t.pane_id]
        self.spaces.sync(list(by_ws.values()),
                         prune=self._spaces_ready if prune is None else prune,
                         keep=self.app_open)
        if self.app_open:  # it will resize these; a covered app only once uncovered
            self._expect_app(True, [
                t for t in self.tracked.values() if t.address in self.spaces.resized])

    def _expect_app(self, expected, mirrors):
        for tracked in mirrors:
            try:
                self.core.expect_app(tracked.address, tracked.pane_id, expected)
            except Exception:
                log.warning("could not tell mirror %s whether to expect the app", tracked.address)

    def _open_grace(self, seconds, why):
        """Tell every mirror that size changes in the next `seconds` are the desktop app's."""
        if self.focus is None:
            return  # mirrors follow the outer size anyway
        for tracked in list(self.tracked.values()):
            try:
                self.core.relayout_grace(tracked.address, tracked.pane_id, seconds)
            except Exception:
                log.warning("could not tell mirror %s about %s", tracked.address, why)

    # ---- adoption and clean stop (ticket 07) ----

    def _load_leftovers(self, found=None):
        """Read this session's mirrors left by an earlier bridge (or held before herdr-core went
        away: `found`, already read). Finished ones go at once; live ones wait for their pane to
        be announced (adopted) or for ListingComplete (removed). A mirror held when herdr-core
        went that is no longer live ended without the bridge asking: it is dismissed."""
        self._leftovers = {}
        lost, self._lost = self._lost, {}
        if found is None:
            try:
                found = self.core.session_mirrors(self.herdr.session)
            except Exception:
                log.exception("could not list leftover mirrors; starting without adoption")
                return
        live = set()
        self._awaiting = {}
        for info in found:
            if info.live:
                live.add(info.address)
                self._leftovers.setdefault(info.pane_id, []).append(info)
            else:
                log.info("removing finished leftover mirror %s", info.address)
                self._remove_leftover(info)
        for tracked in lost.values():
            if tracked.address in live:
                self._awaiting[tracked.pane_id] = tracked
            else:
                log.info("mirror %s of pane %s ended while herdr-core was away; dismissed until %s",
                         tracked.address, tracked.pane_id, tracked.revival_wait())
                self.dismissed[tracked.pane_id] = tracked
                self.herdr.track_pane(tracked.pane_id)

    def _remove_leftover(self, info):
        try:
            self.core.remove_mirror(info.address)
        except Exception:
            log.exception("could not remove leftover mirror %s", info.address)

    def _adopt(self, pane) -> bool:
        """Take over a leftover live mirror of this pane instead of creating a new one."""
        self._awaiting.pop(pane.pane_id, None)
        infos = self._leftovers.pop(pane.pane_id, None)
        if not infos:
            return False
        current = [i for i in infos if i.version == MIRROR_VERSION]
        for old in [i for i in infos if i.version != MIRROR_VERSION]:
            log.info("replacing leftover mirror %s of pane %s: made by an older bridge",
                     old.address, pane.pane_id)
            self._remove_leftover(old)
        if not current:
            return False
        keep, extras = current[0], current[1:]
        for extra in extras:
            log.info("removing duplicate leftover mirror %s of pane %s", extra.address, pane.pane_id)
            self._remove_leftover(extra)
        # Kept whatever it was made for. Its app: the pane's agent now, else the one whose status
        # it still announces (then shown idle); none for a mirror that never had a status.
        # state "" = unknown: the first push always announces the pane's current status.
        app = pane.agent or keep.app
        tracked = TrackedPane(pane.pane_id, keep.address, keep.name, app,
                              state=None if app is None else "",
                              size=pane.inner_size, workspace_label=pane.workspace_label,
                              workspace_id=pane.workspace_id, cwd=pane.cwd,
                              terminal_id=pane.terminal_id, agent_gone=pane.agent is None)
        self.tracked[pane.pane_id] = tracked
        self.herdr.track_pane(pane.pane_id)
        self._push_status(tracked, inbox_state(pane.status))
        self._start_anchor(tracked)
        self._push_view(tracked)
        if self.focus_watcher is not None and not self.app_open:
            self._expect_app(False, [tracked])  # the app may have quit while no bridge ran
        self._sync_spaces()
        log.info("adopted mirror %s (%s) for pane %s", keep.name, keep.address, pane.pane_id)
        return True

    def _listing_complete(self):
        """Leftovers whose pane never showed up are orphans. A pane that exists
        outside this bridge's scope (a --workspace filter) is another run's business: untouched."""
        leftovers, self._leftovers = self._leftovers, {}
        self._awaiting = {}
        self._spaces_ready = True
        self._sync_spaces()  # reconcile: bridge Spaces matching no tracked mirror are removed
        for pane_id, infos in leftovers.items():
            try:
                elsewhere = self.herdr.pane_elsewhere(pane_id)
            except Exception:
                log.exception("could not tell whether pane %s is out of scope; leaving its mirror",
                              pane_id)
                continue
            if elsewhere:
                continue
            for info in infos:
                log.info("removing orphaned mirror %s (pane %s is gone)", info.address,
                         pane_id)
                self._remove_leftover(info)
        try:
            self.core.sweep_stale()
        except Exception:
            log.exception("could not sweep stale mirror control sockets")

    def _clean_stop(self):
        """Stop every anchor, untrack every pane and remove the mirrors this bridge holds.
        (Tracked only, so a bridge limited to a workspace never touches another run's mirrors.)"""
        for pane_id in list(self.tracked):
            tracked = self.tracked.pop(pane_id)  # popped before removal, like _pane_closed
            for what, call, arg in (("stop anchor of", self.core.stop_anchor, tracked.address),
                                    ("untrack pane", self.herdr.untrack_pane, pane_id),
                                    ("remove mirror", self.core.remove_mirror, tracked.address)):
                try:
                    call(arg)
                except Exception:
                    log.exception("clean stop: could not %s %s", what, arg)
        for pane_id in list(self.dismissed):  # their mirrors are gone; only the tracking is left
            del self.dismissed[pane_id]
            try:
                self.herdr.untrack_pane(pane_id)
            except Exception:
                log.exception("clean stop: could not untrack pane %s", pane_id)
        if self._core_lost_at is None:  # (else the next start's listing tidies them)
            self._sync_spaces(prune=True)  # nothing tracked any more: the bridge's Spaces go
        log.info("clean stop done")

    # ---- herdr-core restarts (ticket 08) ----

    def _retry_in(self):
        """Seconds until the next try to reach herdr-core; None (wait for events) while it's there."""
        if self._core_lost_at is None:
            return None
        return max(0.0, self._next_retry - time.monotonic())

    def _core_lost(self):
        """herdr-core went away. Its mirrors live on, so nothing is removed: the bridge lets go of
        them (anchors, status tracking) and, once herdr-core is back, takes them up again as a
        starting bridge does. Dismissed panes stay dismissed."""
        now = time.monotonic()
        self._core_lost_at = self._last_wait_log = now
        self._next_retry = now + self.core_retry
        self._lost, self.tracked = {**self._awaiting, **self.tracked}, {}
        self._awaiting, self._leftovers = {}, {}
        self.spaces.forget_addresses()
        self._spaces_ready = False  # no block is pruned until herdr has listed every pane again
        log.warning("lost the connection to herdr-core; keeping its %d mirrors and trying again "
                    "every %gs", len(self._lost), self.core_retry)
        for tracked in self._lost.values():
            for what, call in (("stop anchor of", self.core.stop_anchor),
                               ("untrack pane of", lambda _: self.herdr.untrack_pane(tracked.pane_id))):
                try:
                    call(tracked.address)
                except Exception:
                    log.exception("could not %s %s", what, tracked.address)

    def _while_core_lost(self, event):
        """While herdr-core is away only what needs no herdr-core call is kept up (laptop focus,
        app and TUI presence, labels, closed panes); the rest waits for the listing herdr gives
        again once it's back. Tries to reach it when due."""
        if isinstance(event, FocusChanged):
            self.focus = event.focus
        elif isinstance(event, AppPresence):
            self.app_open = event.open
        elif isinstance(event, TuiPresence):
            self.tui_open = event.open
        elif isinstance(event, TabsChanged):
            self._note_tabs(event)
        elif isinstance(event, WorkspaceRenamed):
            self.workspace_labels[event.workspace_id] = event.label
        elif isinstance(event, PaneClosed):
            self.places.pop(event.pane_id, None)
            self._lost.pop(event.pane_id, None)
            self._pane_closed(event.pane_id)  # nothing is tracked: only a dismissed pane's tracking
        elif isinstance(event, StatusChanged) and event.pane_id in self.dismissed:
            # Its agent working again is noted, so becoming done or blocked again by the time
            # herdr lists the pane once herdr-core is back still counts as a change.
            dismissed = self.dismissed[event.pane_id]
            state = inbox_state(event.status)
            if state not in ("blocked", "done"):
                dismissed.note_agent(running_agent(event.agent, event.status), event.status)
                dismissed.state = state
        now = time.monotonic()
        if now < self._next_retry:
            return
        self._next_retry = now + self.core_retry
        try:
            self.core.reconnect()
            found = self.core.session_mirrors(self.herdr.session)
        except Exception as e:
            log.debug("herdr-core still unreachable: %s", e)
            if now - self._last_wait_log >= self.core_wait_log:
                self._last_wait_log = now
                log.info("still waiting for herdr-core (%.0fs)", now - self._core_lost_at)
            return
        log.info("herdr-core is back after %.1fs; taking up its mirrors again",
                 now - self._core_lost_at)
        self._core_lost_at = None
        self._load_leftovers(found)
        self.herdr.relist()

    # ---- anchors (ticket 04) ----

    def _start_anchor(self, tracked):
        if not self.use_anchors:
            return True
        tracked.anchor_started = self.clock()
        try:
            self.core.start_anchor(tracked.address, tracked.size)
            return True
        except Exception:  # the mirror still works without its anchor (only the size is at risk)
            log.exception("could not start anchor for %s", tracked.address)
            return False

    def _resize_anchor(self, pane_id, size):
        if pane_id in self.dismissed:  # remembered for when the mirror comes back
            self.dismissed[pane_id].size = size
            return
        tracked = self.tracked.get(pane_id)
        if tracked is None or tracked.size == size:
            return
        tracked.size = size  # remembered even if the resize fails, so a restart uses it
        self._push_view(tracked)  # before the anchor moves, so the mirror can tell it's not the phone
        if not self.use_anchors:
            return
        try:
            self.core.resize_anchor(tracked.address, size)
            log.info("anchor %s -> %dx%d", tracked.address, size.cols, size.rows)
        except Exception:
            log.exception("could not resize anchor of %s", tracked.address)

    def _anchor_died(self, address):
        tracked = next((t for t in self.tracked.values() if t.address == address), None)
        if tracked is None:
            return  # a late report for a mirror already removed
        # A restart that itself fails counts as another quick death and is retried until the
        # budget runs out.
        while True:
            if self.clock() - tracked.anchor_started < ANCHOR_QUICK_DEATH:
                tracked.anchor_quick_deaths += 1
            else:
                tracked.anchor_quick_deaths = 0
            if tracked.anchor_quick_deaths >= ANCHOR_MAX_QUICK_DEATHS:
                log.error("anchor of %s keeps dying at once; giving up on it", address)
                return
            log.warning("anchor of %s died; restarting", address)
            if self._start_anchor(tracked):
                return

    # ---- dismissed mirrors (ticket 06) ----

    def _mirror_ended(self, ended):
        """A mirror finished or was removed. If the bridge still tracks it, nobody here asked
        (_pane_closed untracks before removing), so it was killed from an app: dismiss it. The
        pane keeps its status tracking so a blocked/done report can bring the mirror back. The
        real agent is never touched."""
        address = ended.address
        tracked = next((t for t in self.tracked.values() if t.address == address), None)
        if tracked is None:
            return  # the end of a mirror the bridge removed, or of a foreign terminal
        if ended.reason == "killed":
            why = "closed from the app (killed)"
        elif ended.reason == "exited":
            why = "exited by itself" + (f" (exit code {ended.exit_code})"
                                        if ended.exit_code is not None else "")
        else:
            why = "ended" + (f" ({ended.reason})" if ended.reason else "")
        log.info("mirror %s of pane %s %s; dismissed until %s", address, tracked.pane_id, why,
                 tracked.revival_wait())
        try:
            self.core.stop_anchor(address)  # its hc attach ends anyway; this keeps it from restarting
        except Exception:
            log.exception("could not stop anchor of %s", address)
        try:
            self.core.remove_mirror(address)  # a killed terminal lingers as finished until removed
        except Exception:
            log.exception("could not remove ended mirror %s", address)
        # Only now is the mirror gone from `tracked`: anyone watching `mirrors` sees it vanish
        # once its terminal is really cleaned up. (The `removed` event this causes finds the
        # address untracked and is ignored.)
        del self.tracked[tracked.pane_id]
        self.dismissed[tracked.pane_id] = tracked
        self._sync_spaces()

    def _maybe_revive(self, pane_id, herdr_status, agent, pane=None):
        """A dismissed mirror comes back when an agent starts in its pane (any agent after a
        shell or once its agent exited, a different one otherwise), or when its agent is blocked
        or done. It is made for the agent running now (same naming rules, via the normal creation
        path), with the pane's current terminal. Anything else leaves it dismissed. True if
        revived."""
        dismissed = self.dismissed[pane_id]
        known = dismissed.app if not dismissed.agent_gone else None  # the agent still running
        agent = running_agent(agent, herdr_status)
        starts = agent is not None and agent != known
        # "becomes": the same status again (herdr listing the pane again after herdr-core came
        # back, a status read when tracking resumes) is not its agent becoming blocked or done
        state = inbox_state(herdr_status)
        stuck = state in ("blocked", "done") and (agent or known) and state != dismissed.state
        if not (starts or stuck):
            dismissed.note_agent(agent, herdr_status)
            dismissed.state = state
            return False
        agent = agent or known
        del self.dismissed[pane_id]
        log.info("pane %s runs %s (%s); bringing back its dismissed mirror", pane_id, agent,
                 herdr_status)
        if pane is None or pane.agent != agent:
            pane = dismissed.as_pane(agent, herdr_status, self.places.get(pane_id))
        self._pane_present(pane)
        return True
