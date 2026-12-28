"""Mirror names: `<session>.<workspace label>.<agent>` (`.shell` for a shell pane) fitted to hc's name rules
(1-32 of a-z 0-9 - _ .). hc names can't contain `/` (it reads as `machine/t7`), so parts are
joined with `.`. The session prefix keeps names from two herdr sessions apart; when the name is
too long, the workspace label is cut first.
"""
import re
from typing import Optional

MAX_LEN = 32
SEP = "."
MAX_SESSION = 12


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9_.-]+", "-", text.lower())
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-._")


def _cut(text: str, n: int) -> str:
    return text[:max(n, 0)].strip("-._")


SHELL = "shell"  # the last part of a shell pane's mirror name (agent None)


def mirror_name(session: str, workspace_label: str, agent: Optional[str]) -> str:
    agent_part = _cut(slug(agent or SHELL), MAX_LEN - 2) or "agent"
    session_part = _cut(slug(session), min(MAX_SESSION, MAX_LEN - len(agent_part) - 1))
    head = len(session_part) + len(SEP) if session_part else 0
    ws_part = _cut(slug(workspace_label), MAX_LEN - head - len(SEP) - len(agent_part))
    return SEP.join(p for p in (session_part, ws_part, agent_part) if p)


def unique_mirror_name(session: str, workspace_label: str, agent: Optional[str], taken) -> str:
    """mirror_name, with a `-2`, `-3`, ... suffix (kept within MAX_LEN) if `taken` has it."""
    base = mirror_name(session, workspace_label, agent)
    if base not in taken:
        return base
    n = 2
    while True:
        suffix = f"-{n}"
        candidate = base[:MAX_LEN - len(suffix)].rstrip("-._") + suffix
        if candidate not in taken:
            return candidate
        n += 1
