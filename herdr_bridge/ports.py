"""The bridge's two ports and the vocabulary they speak.

The bridge talks to the world only through a HerdrPort (one herdr session) and a CorePort
(herdr-core). Real adapters live in herdr_adapter.py / core_adapter.py; tests use fakes.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Iterator, Optional, Union

# Inbox states herdr-core understands (OSC 7501 `state=`).
INBOX_STATES = ("working", "blocked", "done", "idle")

# Label value marking a terminal as a mirror made by a bridge (`source=herdr-tui`).
SOURCE = "herdr-tui"

# Label `mirror_version` on mirrors the bridge creates. A leftover mirror from an older bridge
# (another value, or none) runs an older mirror program, so it is replaced instead of adopted.
# 2: the mirror chooses the agent's size from the laptop focus (control `tui_size`/`focus`).
# 3: the mirror runs `herdr terminal attach <terminal_id>`, not `herdr agent attach <pane>`.
MIRROR_VERSION = "3"


@dataclass(frozen=True)
class Size:
    cols: int
    rows: int


@dataclass(frozen=True)
class Place:
    """Where a pane sits in its herdr tab, in cells (unzoomed). A Space is arranged by it."""
    tab_id: str
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class AgentPane:
    """A herdr pane as the bridge sees it. `agent` is None for plain (non-agent) panes."""
    pane_id: str
    workspace_label: str
    agent: Optional[str]
    status: str  # herdr agent status: working|blocked|done|idle|unknown
    inner_size: Size
    workspace_id: str = ""
    cwd: str = ""  # the pane's working directory (ticket 11: the Space's folder)
    place: Optional[Place] = None
    terminal_id: str = ""  # herdr's id of the pane's terminal (`herdr terminal attach <id>`)


# ---- herdr events -------------------------------------------------------------------------

@dataclass(frozen=True)
class PanePresent:
    """A pane and its current state. Sent for every pane at startup and again whenever a pane
    appears or its agent is detected; idempotent (the bridge treats it as "this is how the
    pane looks now"). `pane.agent` None means the pane is (or went back to being) a plain shell."""
    pane: AgentPane


@dataclass(frozen=True)
class PaneClosed:
    """A pane no longer exists (closed itself, or its workspace was closed)."""
    pane_id: str


@dataclass(frozen=True)
class PaneResized:
    """A pane's inner size changed (from herdr `layout.updated`). Ticket 04."""
    pane_id: str
    inner_size: Size


@dataclass(frozen=True)
class LayoutChanged:
    """Panes moved or changed proportions in their tab. Only those that did are listed."""
    places: dict  # pane_id -> Place


@dataclass(frozen=True)
class StatusChanged:
    """A pane's agent status changed (herdr status: working|blocked|done|idle|unknown). Ticket 05.
    `agent` is the agent herdr names with it (None: none named). herdr's agent-detected event
    fires once per pane, so a later agent starting in the pane is known only from this."""
    pane_id: str
    status: str
    agent: Optional[str] = None


@dataclass(frozen=True)
class ListingComplete:
    """Sent once, right after the startup PanePresent listing: every pane that exists has been
    announced. Adoption (ticket 07) removes leftover mirrors whose pane wasn't in the listing."""


@dataclass(frozen=True)
class SocketClosed:
    """The herdr session's socket closed: the server is gone (or going)."""


@dataclass(frozen=True)
class CoreLost:
    """The connection to herdr-core ended (it restarted or crashed). Its mirrors may live on;
    the bridge waits for it and takes them up again. Ticket 08."""


@dataclass(frozen=True)
class WorkspaceRenamed:
    """A workspace got a new label (herdr `workspace.renamed`). Ticket 11 renames its Space."""
    workspace_id: str
    label: str


@dataclass(frozen=True)
class Tab:
    """A herdr tab: its workspace, label and position (`number`, from 1) there."""
    tab_id: str
    workspace_id: str
    label: str
    number: int


@dataclass(frozen=True)
class TabsChanged:
    """Every herdr tab now (of the bridge's workspace, if limited), in herdr's order. Sent with
    the startup listing and whenever a tab is created, renamed, moved or closed."""
    tabs: tuple  # of Tab


HerdrEvent = Union[PanePresent, PaneClosed, PaneResized, LayoutChanged, StatusChanged,
                   ListingComplete, SocketClosed, WorkspaceRenamed, TabsChanged]


@dataclass(frozen=True)
class MirrorEnded:
    """A mirror terminal finished or disappeared (core side, from hc events) - whether or not the
    bridge asked. The bridge ignores ends of mirrors it no longer tracks. Ticket 06."""
    address: str
    # "killed" (closed from an app), "exited" (the mirror program ended by itself) or "removed";
    # only logged: every end the bridge didn't ask for is a dismissal.
    reason: str = ""
    exit_code: Optional[int] = None  # when hc gives one


@dataclass(frozen=True)
class MirrorInfo:
    """A mirror as found in herdr-core (session_mirrors). Ticket 07."""
    address: str
    name: str
    pane_id: str  # its herdr_pane label
    live: bool    # False: finished (exited/killed but not yet removed)
    version: str = ""  # its mirror_version label ("" if none)
    # the agent of the Inbox status it announces now (hc's `status.app`); None: it has none
    app: Optional[str] = None


@dataclass(frozen=True)
class FocusChanged:
    """The laptop screen in front changed: "tui" (herdr TUI) or "app" (Herdr desktop app)."""
    focus: str


@dataclass(frozen=True)
class AppPresence:
    """The Herdr desktop app started (open=True) or quit. While it runs, the bridge leaves the
    arrangement of its Spaces to the app; once it quits, the TUI's is written back."""
    open: bool


@dataclass(frozen=True)
class TuiPresence:
    """A herdr TUI client attached to this session (open=True), or the last one left. Opened
    while the desktop app runs, the TUI takes the app's proportions."""
    open: bool


@dataclass(frozen=True)
class AnchorDied:
    """A mirror's anchor viewer ended without the bridge stopping it (core side). Ticket 04."""
    address: str  # the mirror's hc address


class HerdrPort(ABC):
    """One herdr session."""

    @property
    @abstractmethod
    def session(self) -> str:
        """Stable identity of the session (e.g. `default`, `personal`)."""

    @abstractmethod
    def events(self) -> Iterator[HerdrEvent]:
        """Blocking stream of events: first one PanePresent per existing pane, then live events.

        Ends after SocketClosed."""

    def relist(self) -> None:
        """Announce every pane again in events(): one PanePresent each, then ListingComplete, as
        at the start. Used after herdr-core comes back. Ticket 08."""

    def track_pane(self, pane_id: str) -> None:
        """The bridge started tracking this pane (it has a mirror): deliver its StatusChanged
        events from now on. Default no-op; ticket 05 implements it (per-pane subscription, or
        nothing if a session-wide event already carries status)."""

    def untrack_pane(self, pane_id: str) -> None:
        """The bridge stopped tracking this pane: stop its per-pane events. Ticket 05."""

    def layouts(self) -> list:
        """The session's tab layouts as herdr gives them (`panes` with rects, `splits` with
        direction and ratio), limited to the port's scope."""
        return []

    def resize_pane(self, pane_id: str, direction: str, amount: float) -> None:
        """Move a pane's edge on `direction` by `amount` of its split's ratio (herdr pane.resize)."""
        raise NotImplementedError

    def pane_elsewhere(self, pane_id: str) -> bool:
        """True if the pane exists but outside this port's scope (e.g. another workspace than the
        one the port is limited to). Adoption leaves such panes' mirrors alone. Ticket 07."""
        return False


# ---- core -------------------------------------------------------------------------------

@dataclass(frozen=True)
class MirrorSpec:
    """Everything needed to create a mirror in herdr-core."""
    name: str
    labels: dict = field(hash=False)
    size: Size
    pane_id: str
    # The announced app (the herdr agent name) and initial Inbox state (one of INBOX_STATES);
    # both None for a mirror made for a shell pane, which announces no status (Space only).
    app: Optional[str]
    state: Optional[str]
    terminal_id: str = ""  # the pane's herdr terminal id, which the mirror attaches to
    # Attach with --takeover, ending any other client of the pane. Only a --workspace (test)
    # bridge does: the real bridge never steals the slot, so a test bridge's mirror is never ended.
    takeover: bool = False


class DocConflict(Exception):
    """doc_set was given a version that is no longer current: re-read and retry. Ticket 11."""


class CorePort(ABC):
    """herdr-core (`hc`)."""

    @abstractmethod
    def create_mirror(self, spec: MirrorSpec) -> str:
        """Create a mirror terminal; return its hc address (e.g. `t7`)."""

    @abstractmethod
    def remove_mirror(self, address: str) -> None:
        """Kill (if live) and remove a mirror terminal."""

    def session_mirrors(self, session: str) -> list:
        """MirrorInfo for every terminal labelled source=herdr-tui and herdr_session=`session`,
        live or finished. Never anything else. Ticket 07."""
        raise NotImplementedError

    def set_mirror_ended_handler(self, handler) -> None:
        """Call `handler(MirrorEnded)` (from any thread) whenever a source=herdr-tui terminal
        finishes or is removed; `None` unregisters. Default: never reports. Ticket 06."""

    # ---- herdr-core restarts (ticket 08) ----
    def set_core_lost_handler(self, handler) -> None:
        """Call `handler()` (from any thread) when the connection to herdr-core ends without
        being closed; `None` unregisters. Default: never reports."""

    def reconnect(self) -> None:
        """Open the connection to herdr-core again (and the mirror-ended subscription with it).
        Raises if herdr-core can't be reached. Default no-op."""

    def sweep_stale(self) -> None:
        """Remove leftovers of dead mirrors that are not terminals (e.g. control sockets nothing
        listens on). Default no-op. Ticket 07."""

    # ---- anchors (ticket 04) ----
    def start_anchor(self, address: str, size: Size) -> None:
        """Keep a viewer attached to the mirror at `size` (an `hc attach` in a sized pty)."""
        raise NotImplementedError

    def resize_anchor(self, address: str, size: Size) -> None:
        raise NotImplementedError

    def stop_anchor(self, address: str) -> None:
        """Stop the anchor by terminating its process (never by typing a detach key)."""
        raise NotImplementedError

    def set_anchor_died_handler(self, handler) -> None:
        """Call `handler(address)` (from any thread) whenever an anchor ends without
        stop_anchor having been called; `None` unregisters. Default: anchors never report."""

    # ---- Inbox status (ticket 05) ----
    def set_status(self, address: str, pane_id: str, state: str, app: str) -> None:
        """Push a new Inbox status to a running mirror (over its status socket). Never called
        for a mirror made for a shell pane."""
        raise NotImplementedError

    # ---- laptop view: what the agent's size follows ----
    def set_view(self, address: str, pane_id: str, tui_size: Optional[Size],
                 focus: Optional[str]) -> None:
        """Tell a running mirror the TUI pane's inner size and which laptop screen is in front
        (either may be None: unchanged). The mirror then chooses the agent's size."""
        raise NotImplementedError

    def relayout_grace(self, address: str, pane_id: str, seconds: float) -> None:
        """Tell a mirror that size changes in the next `seconds` are the desktop app
        launching (not the phone). Default no-op."""

    def expect_app(self, address: str, pane_id: str, expected: bool) -> None:
        """Tell a mirror that the desktop app still has to resize it (the bridge changed its
        Space), which a covered app does only once uncovered; False: the app quit. Default no-op."""

    # ---- documents (ticket 11: app Spaces live in the `herdr-app` doc) ----
    def doc_get(self, name: str):
        """Return `(version, value)` of an hc document; value None (and its version) if absent."""
        raise NotImplementedError

    def doc_set(self, name: str, value, version) -> None:
        """Write a document at `version` (the one doc_get returned). Raises DocConflict if the
        document changed since."""
        raise NotImplementedError
