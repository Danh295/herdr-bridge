"""In-memory fakes for the bridge's ports."""
import queue
import threading
import time

from herdr_bridge.ports import (AgentPane, CorePort, DocConflict, HerdrPort, ListingComplete,
                                MirrorEnded, MirrorInfo, MirrorSpec, PanePresent, SocketClosed)


class FakeHerdr(HerdrPort):
    """Replays `events` (AgentPane items are shorthand for PanePresent), then SocketClosed."""

    def __init__(self, events=(), session="default"):
        self._session = session
        self.tracked = set()
        self.elsewhere = set()  # pane ids existing outside the bridge's scope (ticket 07)
        self.tab_layouts = []   # what layouts() returns
        self.resizes = []       # (pane_id, direction, amount) of every resize_pane
        self._events = [PanePresent(e) if isinstance(e, AgentPane) else e for e in events]

    @property
    def session(self):
        return self._session

    def events(self):
        yield from self._events
        yield SocketClosed()

    def track_pane(self, pane_id):
        self.tracked.add(pane_id)

    def untrack_pane(self, pane_id):
        self.tracked.discard(pane_id)

    def layouts(self):
        return self.tab_layouts

    def resize_pane(self, pane_id, direction, amount):
        self.resizes.append((pane_id, direction, amount))

    def pane_elsewhere(self, pane_id):
        return pane_id in self.elsewhere


class StreamingHerdr(FakeHerdr):
    """A herdr session whose event stream stays open until `close()`. `panes` (pane_id ->
    AgentPane) is what a listing announces: at start, and again on `relist()`."""

    def __init__(self, panes=(), session="personal"):
        super().__init__((), session=session)
        self.panes = {p.pane_id: p for p in panes}
        self.relists = 0
        self._stream = queue.Queue()

    def events(self):
        yield from self._listing()
        while True:
            event = self._stream.get()
            yield event
            if isinstance(event, SocketClosed):
                return

    def _listing(self):
        return [PanePresent(p) for p in self.panes.values()] + [ListingComplete()]

    def send(self, *events):
        for e in events:
            self._stream.put(PanePresent(e) if isinstance(e, AgentPane) else e)

    hold_relist = False  # True: relist() is asked but herdr doesn't answer (yet)

    def relist(self):
        self.relists += 1
        if not self.hold_relist:
            self.send(*self._listing())

    def close(self):
        self.send(SocketClosed())


class FakeCore(CorePort):
    def __init__(self):
        self.mirrors = {}  # address -> MirrorSpec (live mirrors)
        self.created = []  # every spec ever created, in order
        self.anchors = {}
        self.statuses = {}
        self.views = {}
        self.graces = []
        self.expected = []           # (address, expected) of every expect_app
        self.removed = []            # addresses passed to remove_mirror, in order
        self.leftovers = []          # MirrorInfo found at start that this fake didn't create
        self.leftover_sessions = {}  # address -> session, for leftovers of other sessions
        self.on_mirror_ended = None
        self._next = 1
        self.docs = {}            # name -> (version: int, value) (ticket 11)
        self.doc_writes = []      # (name, value) of every successful doc_set
        self.doc_conflicts = 0    # doc_set raises DocConflict this many more times
        self.on_core_lost = None
        self.down = False         # the connection to herdr-core is lost: calls fail
        self.reconnects = []      # clock time of every reconnect attempt

    # ---- herdr-core restarts (ticket 08) ----
    def set_core_lost_handler(self, handler):
        self.on_core_lost = handler

    def lose_connection(self):
        """herdr-core went away: its event subscription ends, and so does every call."""
        self.down = True
        if self.on_core_lost:
            self.on_core_lost()

    def reconnect(self):
        self.reconnects.append(time.monotonic())
        if self.down:
            raise BrokenPipeError("hc connect closed")

    def _check(self):
        if self.down:
            raise BrokenPipeError("hc connect closed")

    def create_mirror(self, spec: MirrorSpec) -> str:
        self._check()
        addr = f"t{self._next}"
        self._next += 1
        self.mirrors[addr] = spec
        self.created.append(spec)
        return addr

    def remove_mirror(self, address: str) -> None:
        self._check()
        if address in self.mirrors:
            del self.mirrors[address]
        else:  # a seeded leftover (ticket 07)
            self.leftovers = [m for m in self.leftovers if m.address != address]
        self.removed.append(address)

    # ---- tickets 06/07 seams ----
    def session_mirrors(self, session):
        """Live mirrors this fake created (for `session`), plus `self.leftovers` (MirrorInfo seeded
        by a test: finished ones, orphans, other sessions' - filter those by `leftover_sessions`)."""
        self._check()
        live = [MirrorInfo(a, s.name, s.pane_id, True, s.labels.get("mirror_version", ""),
                           self.announced_app(a))
                for a, s in self.mirrors.items()
                if s.labels.get("herdr_session") == session]
        return live + [m for m in self.leftovers
                       if self.leftover_sessions.get(m.address, session) == session]

    def announced_app(self, address):
        """The app of the status a live mirror announces now, as hc reports it (None: none)."""
        pushed = self.statuses.get(address)
        if pushed:
            return pushed[-1][1]
        spec = self.mirrors[address]
        return spec.app if spec.state is not None else None

    def set_mirror_ended_handler(self, handler):
        self.on_mirror_ended = handler

    def end_mirror(self, address, reason="killed", exit_code=None):
        """Simulate a mirror that ends without the bridge asking: killed from an app by default,
        or reason "exited" (the mirror program ended by itself)."""
        self.mirrors.pop(address, None)
        if self.on_mirror_ended:
            self.on_mirror_ended(MirrorEnded(address, reason, exit_code))

    # anchors: address -> current size; statuses: address -> list of (state, app) pushed
    def start_anchor(self, address, size):
        self.anchors[address] = size

    def resize_anchor(self, address, size):
        self.anchors[address] = size

    def stop_anchor(self, address):
        self.anchors.pop(address, None)

    def set_status(self, address, pane_id, state, app):
        self.statuses.setdefault(address, []).append((state, app))

    def relayout_grace(self, address, pane_id, seconds):
        self.graces.append((address, seconds))

    def expect_app(self, address, pane_id, expected):
        self.expected.append((address, expected))

    # views: address -> list of (tui_size, focus) pushed
    def set_view(self, address, pane_id, tui_size, focus):
        self.views.setdefault(address, []).append((tui_size, focus))

    # ---- documents (ticket 11) ----
    def doc_get(self, name):
        self._check()
        return self.docs.get(name, (0, None))

    def doc_set(self, name, value, version):
        self._check()
        current = self.docs.get(name, (0, None))[0]
        if self.doc_conflicts > 0:  # someone else wrote in between: bump the version
            self.doc_conflicts -= 1
            self.docs[name] = (current + 1, self.docs.get(name, (0, None))[1])
            raise DocConflict(name)
        if version != current:
            raise DocConflict(name)
        self.docs[name] = (current + 1, value)
        self.doc_writes.append((name, value))

    def by_pane(self, pane_id):
        return [m for m in self.mirrors.values() if m.pane_id == pane_id]


class AnchorFakeCore(FakeCore):
    """FakeCore that can also report an anchor dying, like the real core adapter does."""

    def __init__(self):
        super().__init__()
        self.on_anchor_died = None
        self.start_failures = 0  # next N start_anchor calls raise

    def set_anchor_died_handler(self, handler):
        self.on_anchor_died = handler

    def start_anchor(self, address, size):
        if self.start_failures:
            self.start_failures -= 1
            raise RuntimeError("spawn_failed")
        super().start_anchor(address, size)

    def kill_anchor(self, address):
        """The anchor's process ended on its own."""
        self.anchors.pop(address, None)
        self.on_anchor_died(address)


def wait_until(predicate, timeout=2.0):
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            return False
        time.sleep(0.005)
    return True


def start(bridge):
    """Run `bridge` on a thread; returns the thread (join it after stopping the bridge)."""
    thread = threading.Thread(target=bridge.run, daemon=True)
    thread.start()
    return thread


def play(bridge):
    """Run `bridge` to the end of its events, WITHOUT the clean stop that closing the socket
    normally triggers, so a test can inspect what the bridge made. (Clean stop has its own tests.)"""
    bridge._clean_stop = lambda: None
    bridge.run()
    return bridge
