"""Per-mirror control channel: where it lives and how the bridge talks to it.

Each mirror program listens on a Unix stream socket and accepts newline-delimited JSON objects:
`{"state": "<inbox state>", "app": "<agent>"}` makes it announce that Inbox status (OSC 7501)
between proxied output chunks; `{"tui_size": {"cols": c, "rows": r}, "focus": "tui"|"app"}`
(either key alone is fine) tells it the TUI pane's size and which laptop screen is in front, from
which it chooses the agent's size (mirror.SizePolicy); `{"grace": seconds}` says size changes
in that time are the desktop app re-laying out a Space, not the phone; `{"expect_app": true}` says
the same of the next unexplained size, however late (false: no longer). Older mirrors ignore messages without
`state`. The socket path is derived from (herdr socket, pane id), so the
bridge can reach a mirror without storing anything.

State dir: $HERDR_PLUGIN_STATE_DIR if set (herdr plugin hook), else ~/.local/state/herdr-bridge.
Sockets live in <state dir>/mirrors/<12 hex>.sock (kept short: AF_UNIX paths max out at ~104
bytes on macOS).
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
from pathlib import Path
from typing import Optional


def state_dir() -> Path:
    env = os.environ.get("HERDR_PLUGIN_STATE_DIR")
    return Path(env) if env else Path.home() / ".local" / "state" / "herdr-bridge"


def control_path(herdr_socket: str, pane_id: str, base: Optional[Path] = None) -> str:
    key = hashlib.sha1(f"{herdr_socket}\0{pane_id}".encode()).hexdigest()[:12]
    return str((base or state_dir()) / "mirrors" / f"{key}.sock")


def send_status(path: str, state: str, app: str, timeout: float = 2.0) -> None:
    """Tell the mirror listening at `path` to announce an Inbox status. Raises OSError if it
    isn't listening."""
    msg = (json.dumps({"state": state, "app": app}) + "\n").encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        s.sendall(msg)


def send_message(path: str, msg: dict, timeout: float = 2.0) -> None:
    """Send one control message to the mirror listening at `path`. Raises OSError if it isn't
    listening."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        s.sendall((json.dumps(msg) + "\n").encode())


def view_message(tui_size=None, focus: Optional[str] = None) -> dict:
    """The control message carrying the TUI pane's size (cols, rows) and/or the laptop focus."""
    msg = {}
    if tui_size is not None:
        msg["tui_size"] = {"cols": tui_size[0], "rows": tui_size[1]}
    if focus is not None:
        msg["focus"] = focus
    return msg
