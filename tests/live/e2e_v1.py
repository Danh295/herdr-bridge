"""v1 end-to-end check (ticket 09), run against the plugin-launched bridges.

usage:
  python3 -m tests.live.e2e_v1 run [--keep]       automated checks (criteria 1, 3, 4, 5, 6, Mac side)
  python3 -m tests.live.e2e_v1 phone [--answers yyny]   phone checklist + Mac-side size check after
  python3 -m tests.live.e2e_v1 cleanup            remove what `run --keep` left behind

Everything it creates is throwaway: one `test-e2e-<id>` workspace per running herdr session, each
running the fake agent; the real bridges mirror them like any agent pane. The only thing it does
to the user's setup (user decision, 2026-12-07) is criterion 4: SIGKILL one session's real bridge
and rerun the plugin's hook command, so the new bridge adopts every live mirror.

It never runs a bridge itself on a session that has none: it stops if a session's lock is free.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from herdr_bridge.core_adapter import HcConnect, find_tool
from herdr_bridge.herdr_adapter import HerdrSocket, session_name
from herdr_bridge.launch import lock_path
from tests.live.e2e_report import (PHONE_CHECKLIST, Report, duplicates, load_state, parse_answers,
                                   save_state)
from tests.live.harness import FAKE_AGENT, Herdr, short_id

HERDR_HOME = Path.home() / ".config" / "herdr"
# herdr's state dir for this plugin (what HERDR_PLUGIN_STATE_DIR is for the hook).
PLUGIN_STATE = Path(os.environ.get("E2E_PLUGIN_STATE_DIR",
                                   Path.home() / ".local/state/herdr/plugins/herdr-bridge"))
STATE_FILE = str(Path.home() / ".local/state/herdr-bridge/e2e/state.json")
RESULTS_FILE = str(Path.home() / ".local/state/herdr-bridge/e2e/results.log")
REPO = Path(__file__).resolve().parents[2]
STATUS_BUDGET = 2.0   # criterion 1: Inbox status within ~2 s
HC = find_tool("hc", str(Path.home() / ".local/bin/hc"))


def wait_for(fn, timeout, poll=0.1):
    """Poll `fn` until it returns something truthy; (value, seconds) or (None, timeout)."""
    start = time.monotonic()
    while True:
        value = fn()
        elapsed = time.monotonic() - start
        if value or elapsed > timeout:
            return value, round(elapsed, 2)
        time.sleep(poll)


def sessions():
    """Socket paths of running herdr sessions (default first)."""
    found = []
    for sock in [HERDR_HOME / "herdr.sock", *sorted(HERDR_HOME.glob("sessions/*/herdr.sock"))]:
        try:
            Herdr(str(sock))("workspace", "list")
            found.append(str(sock))
        except Exception as e:
            if sock.exists():
                print(f"skipping session {session_name(str(sock))}: not answering ({e})")
    return found


def bridge_pid(socket_path):
    """PID of the session's plugin bridge, or None if there is none. Reads the pid the bridge
    wrote into its lock file and checks that it is a live bridge for this socket, without taking
    the lock itself (that would make a relaunching bridge's non-blocking lock attempt fail)."""
    path = lock_path(session_name(socket_path), PLUGIN_STATE)
    try:
        pid = int(Path(path).read_text().strip() or 0)
    except (FileNotFoundError, ValueError):
        return None
    return pid if pid and pid in bridges_for(socket_path) else None


def bridges_for(socket_path):
    """PIDs of `python3 -m herdr_bridge --socket <socket_path>` processes (not mirrors/launchers)."""
    # (a mirror's argv is ".../herdr_bridge/mirror.py --herdr ...", the launcher has no --socket)
    sock = re.escape(socket_path)
    out = subprocess.run(["pgrep", "-f", f"herdr_bridge --socket[ =]{sock}( |$)"],
                         capture_output=True, text=True).stdout
    return sorted(int(p) for p in out.split())


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class Agent:
    """A throwaway workspace whose root pane runs the fake agent, in one session."""

    def __init__(self, socket_path, workspace_id=None, pane_id=None, label=None):
        self.socket = socket_path
        self.session = session_name(socket_path)
        self.herdr = Herdr(socket_path)
        self.core = HcConnect(socket_path)
        self.workspace_id, self.pane_id, self.label = workspace_id, pane_id, label

    @classmethod
    def create(cls, socket_path, track):
        """Create the workspace and pass the agent to `track` at once (so cleanup knows about it
        even if starting the fake agent fails), then start the fake agent."""
        a = cls(socket_path)
        a.label = f"test-e2e-{short_id()}"
        r = a.herdr("workspace", "create", "--label", a.label, "--no-focus")
        a.workspace_id = r["workspace"]["workspace_id"]
        a.pane_id = r["root_pane"]["pane_id"]
        track(a)
        a.start_fake(a.pane_id)
        return a

    @classmethod
    def from_state(cls, w):
        return cls(w["socket"], w["workspace_id"], w["pane_id"], w["label"])

    def to_state(self):
        return {"socket": self.socket, "workspace_id": self.workspace_id, "pane_id": self.pane_id,
                "label": self.label}

    def start_fake(self, pane_id):
        self.herdr("pane", "run", pane_id, FAKE_AGENT)
        ready, _ = wait_for(lambda: "fake agent ready" in self.read(pane_id), 10, 0.3)
        if not ready:
            raise RuntimeError(f"fake agent did not start in {pane_id}")

    def read(self, pane_id=None):
        r = self.herdr("pane", "read", pane_id or self.pane_id)
        return r.get("read", {}).get("text", "") if isinstance(r, dict) else str(r)

    def report(self, state, pane_id=None):
        self.herdr("pane", "report-agent", "--source", "herdr-bridge-e2e", "--agent", "claude",
                   "--state", state, pane_id or self.pane_id)

    def mirror(self, pane_id=None):
        """The pane's live mirror record from hc, or None."""
        pane_id = pane_id or self.pane_id
        for t in self.core.list_mirrors({"source": "herdr-tui", "herdr_session": self.session,
                                         "herdr_pane": pane_id}, include_finished=False):
            if t.get("state", "live") == "live" and t.get("exit_code") is None:
                return self.core.get(t["address"])
        return None

    def mirror_state(self, pane_id=None):
        m = self.mirror(pane_id)
        return (m.get("status") or {}).get("state") if m else None

    def inner_size(self, pane_id=None):
        pane_id = pane_id or self.pane_id
        panes = HerdrSocket(self.socket, workspace_id=self.workspace_id).agent_panes()
        p = next(p for p in panes if p.pane_id == pane_id)
        return p.inner_size.cols, p.inner_size.rows

    def mirror_size(self, pane_id=None):
        m = self.mirror(pane_id)
        return (m["cols"], m["rows"]) if m else None

    def agent_size(self):
        screen = self.read()
        if "size=" not in screen:
            return None
        rows, cols = screen.rsplit("size=", 1)[1].split()[:2]
        return int(cols), int(rows)

    def last_tick(self):
        ticks = [l for l in self.read().splitlines() if l.startswith("tick ")]
        return ticks[-1] if ticks else ""

    def close(self) -> bool:
        """Close the workspace; True if it is gone (closed now or already)."""
        try:
            self.herdr("workspace", "close", self.workspace_id)
        except subprocess.CalledProcessError:
            pass
        finally:
            self.core.close()
        return not any(w.get("workspace_id") == self.workspace_id
                       for w in self.herdr("workspace", "list").get("workspaces", []))


# ---- criteria -------------------------------------------------------------------------------

def check_inbox(r, a):
    """Criterion 1 (Mac side): the session's bridge mirrors the new agent pane with its status,
    and status changes reach the mirror within ~2 s."""
    a.report("blocked")
    m, t = wait_for(lambda: a.mirror_state() == "blocked" and a.mirror(), 8)
    r.check("1", f"[{a.session}] agent pane gets a mirror showing blocked", bool(m),
            f"{m['address']} {m.get('name')} after {t}s" if m else f"none after {t}s")
    if not m:
        return
    for state in ("working", "blocked"):
        a.report(state)
        ok, t = wait_for(lambda: a.mirror_state() == state, STATUS_BUDGET + 3)
        r.check("1", f"[{a.session}] status {state} reaches the mirror within {STATUS_BUDGET}s",
                bool(ok) and t <= STATUS_BUDGET, f"{t}s")


def check_size(r, a, what):
    want = a.inner_size()
    got, t = wait_for(lambda: a.mirror_size() == want and want, 5, 0.25)
    r.check("3", f"[{a.session}] after {what}: mirror held at the pane's inner size", bool(got),
            f"inner {want}, mirror {a.mirror_size()} ({t}s)")


def check_layout(r, a):
    """Criterion 3 (Mac side): the anchor keeps the mirror at the laptop pane's inner size after a
    split and a zoom. (Real window resize and phone close: user, see phone step.)"""
    check_size(r, a, "start")
    split = a.herdr("pane", "split", a.pane_id, "--direction", "right", "--no-focus")
    a.split_pane = (split.get("pane") or {}).get("pane_id") if isinstance(split, dict) else None
    check_size(r, a, "split")
    a.herdr("pane", "zoom", a.pane_id, "--on")
    check_size(r, a, "zoom on")
    a.herdr("pane", "zoom", a.pane_id, "--off")
    check_size(r, a, "zoom off")
    time.sleep(2.2)
    r.info("3", f"[{a.session}] fake agent's own pty size", f"{a.agent_size()} (herdr 0.9.5 seems "
           "to resize a pane's pty only while its workspace is shown; FINDINGS 2026-12-06)")


def check_dismissal(r, a):
    """Criteria 6 and 5b: killing a mirror (as an app does) leaves the real agent alone; the
    dismissal holds through working and ends on blocked."""
    m = a.mirror()
    if not m:
        r.check("6", f"[{a.session}] mirror to kill exists", False, "no mirror")
        return
    tick_before = a.last_tick()
    subprocess.run([HC, "kill", m["address"]], capture_output=True, check=True)
    gone, t = wait_for(lambda: a.mirror() is None, 5)
    r.check("5", f"[{a.session}] killed mirror {m['address']} goes away (dismissed)", bool(gone),
            f"{t}s")
    pane = a.herdr("pane", "get", a.pane_id)
    r.check("6", f"[{a.session}] real pane still exists after the kill", bool(pane), a.pane_id)
    ticked, t = wait_for(lambda: a.last_tick() not in ("", tick_before), 6, 0.5)
    r.check("6", f"[{a.session}] fake agent keeps running", bool(ticked),
            f"{tick_before!r} -> {a.last_tick()!r}")
    a.report("working")
    time.sleep(3)
    r.check("5", f"[{a.session}] dismissal holds through working", a.mirror() is None,
            f"mirror {a.mirror() and a.mirror()['address']}")
    a.report("blocked")
    back, t = wait_for(lambda: a.mirror_state() == "blocked" and a.mirror(), 5)
    r.check("5", f"[{a.session}] blocked brings the mirror back", bool(back) and
            back["address"] != m["address"],
            f"{back['address'] if back else None} after {t}s (was {m['address']})")


def check_pane_close(r, a):
    """Criterion 5a: closing an agent pane removes its mirror (and its Space block)."""
    pane = getattr(a, "split_pane", None)
    if not pane:
        r.check("5", f"[{a.session}] second pane for the close test", False, "split gave no pane id")
        return
    a.start_fake(pane)
    a.report("idle", pane)
    m, t = wait_for(lambda: a.mirror(pane), 8)
    r.check("5", f"[{a.session}] second agent pane gets a mirror", bool(m),
            f"{m and m['address']} after {t}s")
    a.herdr("pane", "close", pane)
    gone, t = wait_for(lambda: a.mirror(pane) is None, 5)
    r.check("5", f"[{a.session}] closing the pane removes its mirror", bool(gone), f"{t}s")
    if m:
        blocks, _ = wait_for(lambda: m["address"] not in json.dumps(a.core.doc_get("herdr-app")[1]), 3)
        r.check("5", f"[{a.session}] ...and its Space block", bool(blocks), m["address"])


def mirrored_vs_agents(a):
    """(agent pane ids, mirrored pane ids, MirrorInfo list) for the whole session (read-only)."""
    agents = {p.pane_id for p in HerdrSocket(a.socket).agent_panes() if p.agent}
    infos = a.core.session_mirrors(a.session)
    return agents, {m.pane_id for m in infos if m.live}, infos


def check_restart(r, a):
    """Criterion 4: SIGKILL the session's real bridge, rerun the plugin's hook command; the new
    bridge adopts every live mirror: no duplicates, no orphans, same addresses."""
    pid = bridge_pid(a.socket)
    before = {m.pane_id: m.address for m in a.core.session_mirrors(a.session) if m.live}
    os.kill(pid, signal.SIGKILL)
    _, t = wait_for(lambda: not alive(pid), 5)
    env = dict(os.environ, HERDR_SOCKET_PATH=a.socket, HERDR_PLUGIN_STATE_DIR=str(PLUGIN_STATE),
               HERDR_PLUGIN_ROOT=str(REPO), HERDR_PLUGIN_EVENT="startup")
    subprocess.run([sys.executable, "-m", "herdr_bridge.launch"], cwd=REPO, env=env, check=True,
                   capture_output=True)
    new, t = wait_for(lambda: (bridge_pid(a.socket) or 0) not in (0, pid) and bridge_pid(a.socket), 15)
    r.check("4", f"[{a.session}] bridge {pid} killed, hook relaunched one", bool(new),
            f"new pid {new} after {t}s")
    time.sleep(4)  # adoption, anchors, the first resync
    r.check("4", f"[{a.session}] exactly one bridge process", len(bridges_for(a.socket)) == 1,
            f"pids {bridges_for(a.socket)}")
    agents, mirrored, infos = mirrored_vs_agents(a)
    r.check("4", f"[{a.session}] no duplicate mirrors", not duplicates(infos), str(duplicates(infos)))
    # Only panes mirrored before the kill must still be: other agent panes may be unmirrored for
    # reasons that have nothing to do with the restart (dismissed from the app, just started).
    lost = sorted(set(before) - mirrored)
    r.check("4", f"[{a.session}] every pane mirrored before is mirrored after", not lost,
            f"{len(before)} before, lost {lost}")
    r.check("4", f"[{a.session}] no orphans (mirrors of panes that are not agent panes)",
            not mirrored - agents, f"orphans {sorted(mirrored - agents)}")
    r.check("4", f"[{a.session}] no finished leftovers", all(m.live for m in infos),
            str([m.address for m in infos if not m.live]))
    after = {m.pane_id: m.address for m in infos if m.live}
    changed = {p: (before[p], after.get(p)) for p in before if after.get(p) != before[p]}
    r.check("4", f"[{a.session}] every live mirror was adopted (same address)", not changed,
            str(changed) if changed else f"{len(before)} kept")
    spaces = (a.core.doc_get("herdr-app")[1] or {}).get("spaces", [])
    ids = [s.get("id") for s in spaces]
    r.check("4", "no duplicate Spaces in herdr-app", len(ids) == len(set(ids)), f"{len(ids)} Spaces")


# ---- commands --------------------------------------------------------------------------------

def preflight(socks):
    if not socks:
        sys.exit("no running herdr session found")
    missing = [s for s in socks if bridge_pid(s) is None]
    if missing:
        sys.exit(f"no plugin bridge running for {missing}: start them first (plugin hook); "
                 "this script never runs an unscoped bridge itself")


def stray_agents(known):
    """`test-e2e-*` workspaces in any running session that `known` doesn't list (e.g. a run that
    died before saving its state): only this script makes workspaces with that label."""
    ids = {(a.socket, a.workspace_id) for a in known}
    out = []
    for sock in sessions():
        for w in Herdr(sock)("workspace", "list").get("workspaces", []):
            if w.get("label", "").startswith("test-e2e-") and (sock, w["workspace_id"]) not in ids:
                out.append(Agent(sock, w["workspace_id"], None, w["label"]))
    return out


def cleanup(agents, r=None):
    """Close every throwaway workspace (the known ones and any strays). Workspaces that could not
    be closed stay in the state file, so a later `cleanup` tries again."""
    left = []
    for a in agents + stray_agents(agents):
        mirror = a.mirror() if a.pane_id else None
        closed = a.close()
        if not closed:
            left.append(a)
        if r is not None:
            r.check("-", f"[{a.session}] workspace {a.label} closed", closed, a.workspace_id)
        if r is not None and a.pane_id:
            core = HcConnect(a.socket)
            gone, t = wait_for(lambda: not core.list_mirrors(
                {"source": "herdr-tui", "herdr_pane": a.pane_id, "herdr_session": a.session},
                include_finished=True), 5)
            r.check("5", f"[{a.session}] closing workspace {a.label} removes its mirror", bool(gone),
                    f"{mirror and mirror['address']} ({t}s)")
            core.close()
    save_state(STATE_FILE, {"workspaces": [a.to_state() for a in left]})
    socks = sessions()
    if r is not None and socks:
        leftovers = [s for s in socks
                     if any(w.get("label", "").startswith("test-e2e-")
                            for w in Herdr(s)("workspace", "list").get("workspaces", []))]
        r.check("-", "no test-e2e workspaces left", not leftovers, str(leftovers))
        core = HcConnect(socks[0])
        spaces = (core.doc_get("herdr-app")[1] or {}).get("spaces", [])
        names = [s["name"] for s in spaces if str(s.get("name", "")).startswith("test-e2e-")]
        r.check("-", "no test-e2e Spaces left", not names, str(names))
        core.close()


def guarded(r, criterion, what, fn, *args):
    """Run one check; an unexpected error is recorded as a FAIL (with the error) instead of
    ending the run, so everything checked so far still gets reported."""
    try:
        fn(r, *args)
    except Exception as e:
        r.check(criterion, f"{what} ran to the end", False, repr(e))


def write_results(kind, r, extra=""):
    print("\n" + r.render())
    with open(RESULTS_FILE, "a") as f:
        f.write(f"\n== {kind} {time.strftime('%Y-%m-%d %H:%M:%S')}{extra}\n{r.render()}\n")


def cmd_run(keep):
    socks = sessions()
    preflight(socks)
    print(f"sessions: {[session_name(s) for s in socks]}; plugin state {PLUGIN_STATE}")
    r, agents = Report(), []

    def track(a):
        agents.append(a)
        save_state(STATE_FILE, {"workspaces": [x.to_state() for x in agents]})

    try:
        for s in socks:
            try:
                Agent.create(s, track)
            except Exception as e:
                r.check("1", f"[{session_name(s)}] throwaway agent starts", False, repr(e))
        started = [a for a in agents if a.agent_size() is not None]
        for a in started:
            guarded(r, "1", f"[{a.session}] inbox check", check_inbox, a)
        main = next((a for a in started if a.session == "personal"), started[-1] if started else None)
        if main is not None:
            guarded(r, "3", "layout check", check_layout, main)
            guarded(r, "5", "pane close check", check_pane_close, main)
            guarded(r, "6", "dismissal check", check_dismissal, main)
            guarded(r, "4", "restart check", check_restart, main)
    finally:
        if keep:
            for a in agents:
                try:
                    a.report("blocked")
                except Exception:
                    pass
            print(f"\nkept for the phone step: {[a.label for a in agents]}")
        else:
            cleanup(agents, r)
        write_results("run", r)
    return 0 if r.ok else 1


def ask_yn(prompt):
    while True:
        reply = input(prompt).strip().lower()[:1]
        if reply in ("y", "n"):
            return reply


def cmd_phone(answers):
    state = load_state(STATE_FILE)
    agents = [Agent.from_state(w) for w in state["workspaces"]]
    if not agents:
        sys.exit("nothing kept: run `run --keep` first")
    print("Throwaway agents on the phone now:")
    for a in agents:
        m = a.mirror()
        print(f"  {a.session}: {m and m.get('name')} ({m and m['address']}), status {a.mirror_state()}")
    print("\nPhone checklist (answer y/n each):")
    for i, (criterion, item) in enumerate(PHONE_CHECKLIST, 1):
        print(f"  {i}. ({criterion or 'step'}) {item}")
    if answers is None:
        answers = "".join(ask_yn(f"{i}? [y/n] ") for i in range(1, len(PHONE_CHECKLIST) + 1))
    try:
        replies = parse_answers(answers)
    except ValueError as e:
        sys.exit(str(e))
    r = Report()
    for (criterion, item), ok in zip(PHONE_CHECKLIST, replies):
        if criterion is None:
            r.info("3", "phone: " + item[:70], "app closed" if ok else "app NOT closed")
        else:
            r.check(criterion, "phone: " + item[:70], ok, "user")
    for a in agents:  # criterion 3, Mac side, now that the app is fully closed
        if a.mirror():
            guarded(r, "3", f"[{a.session}] size check", check_size, a, "the phone app fully closed")
    write_results("phone", r, f" answers={answers}")
    for a in agents:
        a.core.close()
    return 0 if r.ok else 1


def cmd_cleanup():
    agents = [Agent.from_state(w) for w in load_state(STATE_FILE)["workspaces"]]
    r = Report()
    cleanup(agents, r)
    print(r.render())
    return 0 if r.ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="e2e_v1")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--keep", action="store_true", help="leave the throwaway agents for `phone`")
    phone = sub.add_parser("phone")
    phone.add_argument("--answers", default=None, help="y/n per checklist item, e.g. yyyy")
    sub.add_parser("cleanup")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        return cmd_run(a.keep)
    if a.cmd == "phone":
        return cmd_phone(a.answers)
    return cmd_cleanup()


if __name__ == "__main__":
    sys.exit(main())
