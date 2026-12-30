"""Real CorePort over `hc connect` (newline-delimited JSON-RPC on stdin/stdout)."""
from __future__ import annotations

import itertools
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from .anchor import Anchor
from .control import control_path, send_message, send_status, state_dir, view_message
from .ports import SOURCE, CorePort, DocConflict, MirrorEnded, MirrorInfo, MirrorSpec, Size

log = logging.getLogger("herdr_bridge")

MIRROR_PROGRAM = str(Path(__file__).resolve().parent / "mirror.py")


def mirror_end(line) -> Optional[MirrorEnded]:
    """The end an hc event line reports (a terminal finished or was removed), else None. A
    `finished` whose data says `reason: killed` was closed from an app; any other `finished` is
    the mirror program exiting by itself."""
    try:
        msg = json.loads(line)
    except ValueError:
        return None
    if not isinstance(msg, dict) or msg.get("method") != "event":
        return None
    params = msg.get("params") or {}
    kind, terminal = params.get("type"), params.get("terminal")
    if kind not in ("finished", "removed") or not terminal:
        return None
    if kind == "removed":
        return MirrorEnded(terminal, "removed")
    data = params.get("data") if isinstance(params.get("data"), dict) else {}
    code = data.get("exit_code")
    return MirrorEnded(terminal, "killed" if data.get("reason") == "killed" else "exited",
                       code if isinstance(code, int) else None)


class CoreError(RuntimeError):
    def __init__(self, method, error):
        self.kind = (error.get("data") or {}).get("kind") or error.get("message")
        super().__init__(f"{method}: {self.kind}: {error.get('message')}")


def find_tool(name: str, *fallbacks: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for f in fallbacks:
        f = os.path.expanduser(f)
        if os.access(f, os.X_OK):
            return f
    raise FileNotFoundError(name)


def unlink_if_unowned(path: str, wait: float = 0.0) -> bool:
    """Remove a control socket file only if nothing listens on it (a refused connect), waiting up
    to `wait` seconds for a just-killed owner to let go. Another live mirror of the same pane may
    own the path, and its channel must survive."""
    deadline = time.monotonic() + wait
    while True:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            try:
                s.connect(path)
            except FileNotFoundError:
                return False  # already gone
            except ConnectionRefusedError:
                try:
                    os.unlink(path)
                except OSError:
                    pass
                return True
            except OSError:
                pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


class HcConnect(CorePort):
    def __init__(self, herdr_socket: str, hc: Optional[str] = None, herdr: Optional[str] = None):
        self.herdr_socket = herdr_socket
        self.hc = hc or find_tool("hc", "~/.local/bin/hc")
        self.herdr = herdr or find_tool("herdr", "/opt/homebrew/bin/herdr")
        self._proc = self._open()
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._anchors = {}  # address -> Anchor (ticket 04)
        self._anchor_lock = threading.RLock()
        self._anchor_died = None
        self._ended_sub = None  # dedicated `hc connect` process carrying events.subscribe (ticket 06)
        self._ended_lock = threading.Lock()
        self._ended_handler = None  # kept to subscribe again after a reconnect (ticket 08)
        self._core_lost = None
        self.call("hello", {})

    def _open(self):
        return subprocess.Popen([self.hc, "connect"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    @staticmethod
    def _end(proc):
        try:
            proc.stdin.close()
        except OSError:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()

    def call(self, method: str, params: dict):
        with self._lock:
            rid = next(self._ids)
            msg = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
            self._proc.stdin.write((json.dumps(msg) + "\n").encode())
            self._proc.stdin.flush()
            while True:
                line = self._proc.stdout.readline()
                if not line:
                    raise CoreError(method, {"message": "hc connect closed"})
                reply = json.loads(line)
                if reply.get("id") != rid:
                    continue  # a notification or a stale reply
                if "error" in reply:
                    raise CoreError(method, reply["error"])
                return reply.get("result")

    # ---- CorePort ----

    def create_mirror(self, spec: MirrorSpec) -> str:
        argv = [sys.executable, MIRROR_PROGRAM, "--herdr", self.herdr,
                "--socket", self.herdr_socket, "--terminal", spec.terminal_id,
                "--control", control_path(self.herdr_socket, spec.pane_id)]
        if spec.state is not None:  # a shell pane's mirror announces no status
            argv += ["--app", spec.app, "--state", spec.state]
        if spec.takeover:
            argv.append("--takeover")
        result = self.call("terminal.run", {
            "argv": argv,
            "name": spec.name,
            "labels": spec.labels,
            "size": {"cols": spec.size.cols, "rows": spec.size.rows},
            "cwd": str(Path.home()),
            "no_parent": True,
            "no_notify": True,
        })
        return result["address"]

    def set_status(self, address: str, pane_id: str, state: str, app: str,
                   wait: float = 3.0) -> None:
        """Push an Inbox status over the mirror's control channel. A mirror that was just created
        may not be listening yet, so a refused/missing socket is retried for up to `wait`
        seconds; after that OSError propagates (the bridge logs it and carries on)."""
        path = control_path(self.herdr_socket, pane_id)
        deadline = time.monotonic() + wait
        while True:
            try:
                return send_status(path, state, app)
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)

    def set_view(self, address: str, pane_id: str, tui_size: Optional[Size],
                 focus: Optional[str], wait: float = 3.0) -> None:
        """Like set_status: retried while a just-created mirror isn't listening yet."""
        msg = view_message((tui_size.cols, tui_size.rows) if tui_size else None, focus)
        if not msg:
            return
        path = control_path(self.herdr_socket, pane_id)
        deadline = time.monotonic() + wait
        while True:
            try:
                return send_message(path, msg)
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)

    def relayout_grace(self, address: str, pane_id: str, seconds: float) -> None:
        send_message(control_path(self.herdr_socket, pane_id), {"grace": seconds})

    def expect_app(self, address: str, pane_id: str, expected: bool) -> None:
        send_message(control_path(self.herdr_socket, pane_id), {"expect_app": expected})

    def doc_get(self, name: str):
        """`(version, value)` of an hc document; version 0 and value None when never written."""
        r = self.call("doc.get", {"name": name})
        return r["version"], r["value"]

    def doc_set(self, name: str, value, version) -> None:
        """doc.set at `version`; hc answers a stale version with error kind `conflict`."""
        try:
            self.call("doc.set", {"name": name, "value": value, "version": version})
        except CoreError as e:
            if e.kind == "conflict":
                raise DocConflict(name) from e
            raise

    def list_mirrors(self, labels: dict, include_finished: bool = True) -> list:
        """Raw hc terminal records carrying all of `labels`."""
        return self.call("terminal.list", {"labels": labels, "all": include_finished})["terminals"]

    def session_mirrors(self, session: str) -> list:
        """Every terminal labelled source=herdr-tui AND herdr_session=`session`, live or finished."""
        found = self.list_mirrors({"source": SOURCE, "herdr_session": session}, include_finished=True)
        out = []
        for t in found:
            labels = t.get("labels") or {}
            # re-checked here: removals never rest on the server-side filter alone
            if labels.get("source") != SOURCE or labels.get("herdr_session") != session:
                continue
            status = t.get("status") if isinstance(t.get("status"), dict) else {}
            out.append(MirrorInfo(t["address"], t.get("name") or "", labels.get("herdr_pane", ""),
                                  t.get("state") == "live", labels.get("mirror_version", ""),
                                  status.get("app") or None))
        return out

    def get(self, terminal: str) -> dict:
        return self.call("terminal.get", {"terminal": terminal})

    def remove_mirror(self, terminal: str) -> None:
        """Kill (if live) then rm: one terminal per call. Refuses terminals the bridge didn't make."""
        t = self.get(terminal)
        if (t.get("labels") or {}).get("source") != SOURCE:
            raise PermissionError(f"refusing to remove {terminal}: not labelled source=herdr-tui")
        if t.get("state") == "live":
            self.call("terminal.kill", {"terminal": terminal})
        self.call("terminal.rm", {"terminal": terminal})
        pane_id = (t.get("labels") or {}).get("herdr_pane")
        if pane_id:  # a mirror killed hard can't clean up its own control socket
            unlink_if_unowned(control_path(self.herdr_socket, pane_id), wait=1.0)

    def sweep_stale(self) -> None:
        """Unlink control sockets in the state dir that nothing listens on (mirrors killed hard)."""
        for path in (state_dir() / "mirrors").glob("*.sock"):
            try:
                if time.time() - path.stat().st_mtime < 30:
                    continue  # maybe a mirror still starting up (bound, not yet listening)
            except OSError:
                continue
            unlink_if_unowned(str(path))

    # ---- dismissed mirrors (ticket 06) ----

    def set_mirror_ended_handler(self, handler) -> None:
        """Report `finished`/`removed` events of source=herdr-tui terminals to `handler(MirrorEnded)`.
        The subscription gets its own `hc connect` so its notification stream never sits between
        a request and its reply on the main connection. `None` unregisters."""
        with self._ended_lock:
            self._ended_handler = handler
            sub, self._ended_sub = self._ended_sub, None
            if sub is not None:
                sub[1].set()
                sub[0].terminate()
                try:
                    sub[0].stdin.close()
                except OSError:
                    pass
                sub[0].wait(timeout=5)
            if handler is None:
                return
            proc = self._open()
            stopped = threading.Event()
            self._ended_sub = (proc, stopped)
        for i, (method, params) in enumerate((("hello", {}), ("events.subscribe",
                                              {"labels": {"source": SOURCE}})), 1):
            msg = {"jsonrpc": "2.0", "id": i, "method": method, "params": params}
            proc.stdin.write((json.dumps(msg) + "\n").encode())
        proc.stdin.flush()

        def read():
            for line in proc.stdout:
                ended = mirror_end(line)
                if ended and not stopped.is_set():
                    try:
                        handler(ended)
                    except Exception:
                        log.exception("mirror-ended handler failed for %s", ended.address)
            proc.stdout.close()
            if not stopped.is_set():  # hc connect ended unasked: herdr-core went away
                log.error("mirror event subscription ended; herdr-core connection lost")
                lost = self._core_lost
                if lost is not None:
                    lost()

        threading.Thread(target=read, daemon=True, name="mirror-ended").start()

    # ---- herdr-core restarts (ticket 08) ----

    def set_core_lost_handler(self, handler) -> None:
        """`handler()` runs when the mirror-ended subscription's `hc connect` ends unasked (both
        connections end together when herdr-core goes)."""
        self._core_lost = handler

    def reconnect(self) -> None:
        """A fresh `hc connect` for calls, then the mirror-ended subscription again. hc starts
        herdr-core if it isn't running. Raises (CoreError, OSError) if it can't be reached."""
        with self._lock:
            old, self._proc = self._proc, self._open()
        self._end(old)
        self.call("hello", {})
        with self._ended_lock:
            handler = self._ended_handler
        if handler is not None:
            self.set_mirror_ended_handler(handler)

    # ---- anchors (ticket 04) ----

    def set_anchor_died_handler(self, handler) -> None:
        self._anchor_died = handler

    def start_anchor(self, address: str, size: Size) -> None:
        self.stop_anchor(address)  # at most one anchor per mirror
        holder = []

        def on_exit():
            # Only the current anchor counts as dead; a stopped or replaced one has left the
            # table. The lock makes an instant death wait until the anchor is registered.
            with self._anchor_lock:
                if not holder or self._anchors.get(address) is not holder[0]:
                    return
                del self._anchors[address]
            if self._anchor_died:
                self._anchor_died(address)

        with self._anchor_lock:
            anchor = Anchor(self.hc, address, size, on_exit)
            holder.append(anchor)
            self._anchors[address] = anchor

    def resize_anchor(self, address: str, size: Size) -> None:
        with self._anchor_lock:
            anchor = self._anchors.get(address)
        if anchor is not None:
            anchor.resize(size)

    def stop_anchor(self, address: str) -> None:
        with self._anchor_lock:
            anchor = self._anchors.pop(address, None)
        if anchor is not None:
            anchor.stop()

    def close(self):
        self.set_mirror_ended_handler(None)
        for address in list(self._anchors):
            self.stop_anchor(address)
        self._end(self._proc)
