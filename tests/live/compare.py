"""Does the app show what herdr has? Read-only, on the real running sessions.

usage: python3 -m tests.live.compare

For every running herdr session: is its bridge running, and does each workspace's Space have the
same tabs (names, order) with the same panes, each on a live mirror? Exits 1 on any difference.
Expected differences: a mirror closed in an app, or dragged into a tab of the user's own.
"""
import json
import subprocess
import sys

from herdr_bridge.core_adapter import HcConnect, find_tool
from herdr_bridge.herdr_adapter import HerdrSocket, tabs_from_snapshot
from herdr_bridge.spaces import DOC, _leaves, block_id, space_id


def herdr_tabs(snapshot) -> dict:
    """workspace id -> [(tab label, sorted pane ids)] in herdr's order."""
    out = {w["workspace_id"]: [] for w in snapshot.get("workspaces", [])}
    for tab in tabs_from_snapshot(snapshot):
        panes = sorted(p["pane_id"] for p in snapshot.get("panes", []) if p["tab_id"] == tab.tab_id)
        if panes:
            out[tab.workspace_id].append((tab.label, panes))
    return out


def app_tabs(space, pane_of_block: dict, live: dict) -> list:
    """[(tab name, sorted pane ids)] of a Space. Only blocks on their pane's live mirror count
    (`live`: pane id -> address); tabs without any are the user's own."""
    out = []
    for tab in (space or {}).get("tabs", []):
        panes = sorted(pane_of_block[bid] for bid, b in _leaves(tab.get("root")).items()
                       if bid in pane_of_block
                       and (b.get("content") or {}).get("terminal") == live.get(pane_of_block[bid]))
        if panes:
            out.append((tab.get("name"), panes))
    return out


def compare(session: str, snapshot, doc, live: dict) -> list:
    """(workspace label, herdr's tabs, the app's tabs) per workspace."""
    spaces = {s.get("id"): s for s in (doc or {}).get("spaces", []) if isinstance(s, dict)}
    out = []
    tabs = herdr_tabs(snapshot)
    for w in snapshot.get("workspaces", []):
        key = w["workspace_id"]
        blocks = {block_id(session, key, p): p for _, panes in tabs[key] for p in panes}
        out.append((w.get("label") or key, tabs[key],
                    app_tabs(spaces.get(space_id(session, key)), blocks, live)))
    return out


def main() -> int:
    herdr = find_tool("herdr", "/opt/homebrew/bin/herdr")
    sessions = json.loads(subprocess.run([herdr, "session", "list", "--json"], check=True,
                                         capture_output=True, text=True).stdout)["sessions"]
    same = True
    for name, socket_path in ((s["name"], s["socket_path"]) for s in sessions if s["running"]):
        running = subprocess.run(["pgrep", "-f", f"herdr_bridge --socket {socket_path} "],
                                 capture_output=True).returncode == 0
        print(f"{'ok  ' if running else 'DIFF'} {name}: bridge {'running' if running else 'NOT RUNNING'}")
        same = same and running
        core = HcConnect(socket_path)
        try:
            doc = core.doc_get(DOC)[1]
            live = {m.pane_id: m.address for m in core.session_mirrors(name) if m.live}
        finally:
            core.close()
        snapshot = HerdrSocket(socket_path).request("session.snapshot")["snapshot"]
        for label, want, got in compare(name, snapshot, doc, live):
            print(f"{'ok  ' if want == got else 'DIFF'}   {label}: "
                  + ", ".join(f"{tab} ({len(panes)})" for tab, panes in want))
            if want != got:
                same = False
                print(f"         herdr: {want}\n         app:   {got}")
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
