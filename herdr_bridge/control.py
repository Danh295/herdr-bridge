"""Per-mirror control channel: where it lives and how the bridge talks to it.

Each mirror program listens on a Unix stream socket and accepts newline-delimited JSON
`{"state": "<inbox state>", "app": "<agent>"}`; it then announces that Inbox status (OSC 7501)
between proxied output chunks. The socket path is derived from (herdr socket, pane id), so the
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
