"""Terminal panes end-to-end check (terminal-panes ticket 07), on a throwaway herdr session.

usage:
  python3 -m tests.live.e2e_panes run             shells in Spaces, sizes, shell -> agent,
                                                  hidden shell returns, bridge restart
  python3 -m tests.live.e2e_panes server-restart  stop and restart the session's herdr server
  python3 -m tests.live.e2e_panes tabs            herdr tabs as app tabs: create, rename, move a
                                                  pane, bridge restart, close the first tab
  python3 -m tests.live.e2e_panes phone           leave a session running for the phone check
  python3 -m tests.live.e2e_panes cleanup         remove every test-ep-* session (phone's too)

Each command starts its own herdr session `test-ep-<id>` (headless `herdr --session ... server`)
with its own herdr-core (`HC_SESSION` of the same name), so nothing reaches the user's sessions,
bridges or herdr-core, and the two commands can run at the same time. Only `phone` uses the
user's herdr-core (the one the phone is paired with): its bridge adds one Space and its mirrors
there, and removes them when `cleanup` stops the session. The user's real bridges never see it:
they cover their own sessions only.

The bridge starts the way it does for users: the server runs the installed plugin's startup hook.
The server's PATH starts with a `python3` shim that turns the hook's `python3 -m
herdr_bridge.launch` into this checkout's launch with a scratch state dir, so the installed
plugin, its state dir and its config are never touched. Every stop names the test session.
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from herdr_bridge.core_adapter import HcConnect, find_tool
from herdr_bridge.focus import lsappinfo_front_bundle
from herdr_bridge.herdr_adapter import HerdrSocket
from herdr_bridge.launch import lock_path
from tests.live.e2e_report import Report, duplicates
from tests.live.harness import FAKE_AGENT, Herdr, short_id

REPO = Path(__file__).resolve().parents[2]
PREFIX = "test-ep-"
HERDR = find_tool("herdr", "/opt/homebrew/bin/herdr")
HC = find_tool("hc", str(Path.home() / ".local/bin/hc"))
# `.shell`, or cut to fit beside a clashing name: `.she-2` (naming.py)
SHELL_NAME = re.compile(r"\.s(h(e(ll?)?)?)?(-\d+)?$")
SESSIONS = Path.home() / ".config/herdr/sessions"
CORE_STATE = Path.home() / ".local/state/herdr-core"  # one dir per HC_SESSION
RESULTS_FILE = Path.home() / ".local/state/herdr-bridge/e2e/results.log"
SHIM = """#!/bin/sh
# The plugin's startup hook runs `python3 -m herdr_bridge.launch` in the installed plugin's dir:
# run this checkout's instead, with a scratch state dir.
if [ "$1" = "-m" ] && [ "$2" = "herdr_bridge.launch" ]; then
  echo "$(date '+%H:%M:%S') hook redirected from $PWD" >> "{state}/hook.log"
  cd "{repo}" || exit 1
  export HERDR_PLUGIN_STATE_DIR="{state}"
fi
exec "{python}" "$@"
"""


def wait_for(fn, timeout, poll=0.2):
    """Poll `fn` until it returns something truthy; (value, seconds) or (None, timeout)."""
    start = time.monotonic()
    while True:
        value = fn()
        elapsed = time.monotonic() - start
        if value or elapsed > timeout:
            return value, round(elapsed, 2)
        time.sleep(poll)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def bridge_pids(socket_path):
    out = subprocess.run(["pgrep", "-f", f"herdr_bridge --socket {socket_path} "],
                         capture_output=True, text=True).stdout
    return sorted(int(p) for p in out.split())


class Session:
    """A throwaway herdr session with the hook shim, and its own herdr-core unless
    `own_core` is False (the phone check: the phone only sees the user's paired herdr-core)."""

    def __init__(self, own_core=True):
        self.name = PREFIX + short_id()
        self.own_core = own_core
        self.socket = str(SESSIONS / self.name / "herdr.sock")
        self.dir = Path(tempfile.mkdtemp(prefix="hb-ep-"))
        self.state = self.dir / "state"
        (self.dir / "bin").mkdir()
        self.state.mkdir()
        shim = self.dir / "bin/python3"
        shim.write_text(SHIM.format(state=self.state, repo=REPO, python=sys.executable))
        shim.chmod(0o755)
        if own_core:
            os.environ["HC_SESSION"] = self.name  # this process's HcConnect and hc calls too
        else:
            os.environ.pop("HC_SESSION", None)  # the user's own herdr-core, whatever the shell set
        self.herdr = Herdr(self.socket)
        self.core = None

    def env(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("HERDR_") and k != "HC_SESSION"}
        env["PATH"] = f"{self.dir / 'bin'}:{os.environ['PATH']}"
        if self.own_core:
            env["HC_SESSION"] = self.name
        return env

    def start_server(self):
        """Start the headless server; returns once it answers and the hook's bridge holds the lock."""
        log = open(self.dir / "server.log", "ab")
        subprocess.Popen([HERDR, "--session", self.name, "server"], env=self.env(), cwd=self.dir,
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        ok, _ = wait_for(self.answers, 15)
        if not ok:
            raise RuntimeError(f"herdr server for {self.name} did not start")
        pid, _ = wait_for(self.bridge_pid, 15)
        if not pid:
            raise RuntimeError(f"no bridge after the startup hook: {self.log()[-2000:]}")
        if self.core is None:
            self.core = HcConnect(self.socket)
        else:
            self.core.reconnect()
        return pid

    def answers(self):
        try:
            self.herdr("workspace", "list")
            return True
        except Exception:
            return False

    def stop_server(self):
        subprocess.run([HERDR, "session", "stop", self.name], capture_output=True)
        wait_for(lambda: not self.answers(), 10)

    def bridge_pid(self):
        try:
            pid = int(lock_path(self.name, self.state).read_text().strip() or 0)
        except (FileNotFoundError, ValueError):
            return None
        return pid if pid in bridge_pids(self.socket) else None

    def log(self):
        try:
            return (self.state / f"{self.name}.log").read_text()
        except OSError:
            return ""

    def hook_runs(self):
        try:
            return (self.state / "hook.log").read_text().count("hook redirected")
        except OSError:
            return 0

    def workspace(self):
        r = self.herdr("workspace", "create", "--label", f"{self.name}-ws", "--no-focus")
        return r["workspace"]["workspace_id"], r["root_pane"]["pane_id"]

    def split(self, pane_id, direction="right"):
        return self.herdr("pane", "split", pane_id, "--direction", direction,
                          "--no-focus")["pane"]["pane_id"]

    def pane(self, pane_id):
        return self.herdr("pane", "get", pane_id)["pane"]

    def read(self, pane_id):
        r = self.herdr("pane", "read", pane_id)
        return r.get("read", {}).get("text", "") if isinstance(r, dict) else str(r)

    def report(self, pane_id, agent, state):
        self.herdr("pane", "report-agent", "--source", "herdr-bridge-e2e", "--agent", agent,
                   "--state", state, pane_id)

    def mirrors(self, pane_id=None):
        """Live mirror records (hc get) of this session, or of one pane."""
        labels = {"source": "herdr-tui", "herdr_session": self.name}
        if pane_id:
            labels["herdr_pane"] = pane_id
        try:
            found = self.core.list_mirrors(labels, include_finished=False)
            return [self.core.get(t["address"]) for t in found
                    if t.get("state", "live") == "live" and t.get("exit_code") is None]
        except Exception:
            self.core.reconnect()
            return []

    def mirror(self, pane_id):
        found = self.mirrors(pane_id)
        return found[0] if len(found) == 1 else None

    def spaces(self):
        return (self.core.doc_get("herdr-app")[1] or {}).get("spaces", [])

    def space_terminals(self):
        """Terminal addresses of every block in this session's Spaces, in order (repeats kept)."""
        out = []

        def walk(node):
            if isinstance(node, dict):
                t = (node.get("content") or {}).get("terminal")
                if t:
                    out.append(t)
                for child in node.get("children", []):
                    walk(child)
        for sp in self.spaces():
            for tab in sp.get("tabs", []):
                walk(tab.get("root"))
        return out

    def inner_size(self, pane_id):
        p = next(p for p in HerdrSocket(self.socket).agent_panes() if p.pane_id == pane_id)
        return p.inner_size.cols, p.inner_size.rows

    def printed_size(self, pane_id):
        """The fake program's last `size=ROWS COLS`, as (cols, rows)."""
        screen = self.read(pane_id)
        if "size=" not in screen:
            return None
        rows, cols = screen.rsplit("size=", 1)[1].split()[:2]
        return int(cols), int(rows)

    def run_fake(self, pane_id):
        """The fake agent script, with no agent reported: to herdr it's a shell pane that prints
        its pty size every 2 s."""
        self.herdr("pane", "run", pane_id, FAKE_AGENT)
        ok, _ = wait_for(lambda: "fake agent ready" in self.read(pane_id), 10, 0.3)
        if not ok:
            raise RuntimeError(f"fake program did not start in {pane_id}")

    def typed_through(self, address, pane_id):
        """Type a line through the mirror with `hc send`; True if it reaches the pane."""
        word = f"typed-{short_id()}"
        subprocess.run([HC, "send", address, f"echo {word}"], capture_output=True, env=self.env())
        ok, _ = wait_for(lambda: self.read(pane_id).count(word) >= 2, 5, 0.3)  # echoed + output
        return bool(ok)

    def remove(self):
        """Stop and delete the session, stop its herdr-core, kill any bridge left on it."""
        if not self.name.startswith(PREFIX):
            raise RuntimeError(f"refusing to remove {self.name}")
        if self.core is not None:
            self.core.close()
        remove_session(self.name)
        shutil.rmtree(self.dir, ignore_errors=True)


def remove_session(name):
    assert name.startswith(PREFIX), name
    subprocess.run([HERDR, "session", "stop", name], capture_output=True)
    sock = str(SESSIONS / name / "herdr.sock")
    wait_for(lambda: not bridge_pids(sock), 10)
    for pid in bridge_pids(sock):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass  # it stopped meanwhile
    subprocess.run([HERDR, "session", "delete", name], capture_output=True)
    subprocess.run([HC, "server", "stop"], capture_output=True, env=dict(os.environ, HC_SESSION=name))
    shutil.rmtree(CORE_STATE / name, ignore_errors=True)  # herdr-core keeps it after a stop


def leftover_cores():
    """`test-ep-*` herdr-core state dirs. (Never ask `hc` about them: any hc command starts a
    herdr-core for its session.)"""
    return sorted(p.name for p in CORE_STATE.glob(PREFIX + "*"))


def leftovers():
    """Names of `test-ep-*` sessions herdr still lists."""
    out = subprocess.run([HERDR, "session", "list"], capture_output=True, text=True).stdout
    return [line.split()[0] for line in out.splitlines()[1:] if line.startswith(PREFIX)]


# ---- run ------------------------------------------------------------------------------------

def check_shell_in_space(r, s, pane_id):
    m, t = wait_for(lambda: s.mirror(pane_id), 15)
    r.check("shell", "a shell pane gets one mirror", bool(m), f"{m and m['address']} after {t}s")
    if not m:
        return None
    time.sleep(1.5)  # the status report the bridge sends when it tracks a pane has landed
    m = s.mirror(pane_id)
    r.check("shell", "it is named for a shell", SHELL_NAME.search(m["name"]) is not None, m["name"])
    r.check("shell", "its hc status is null (no Inbox entry)", m.get("status") is None,
            json.dumps(m.get("status")))
    r.check("shell", "its Space has a block for it", m["address"] in s.space_terminals(),
            str(s.space_terminals()))
    r.check("shell", "typing through it reaches the pane", s.typed_through(m["address"], pane_id))
    return m["address"]


def check_size(r, s, pane_id, what):
    want = s.inner_size(pane_id)
    got, t = wait_for(lambda: s.printed_size(pane_id) == want, 6, 0.5)
    r.check("size", f"after {what}: the shell's pty is the TUI pane's inner size", bool(got),
            f"inner {want}, pty {s.printed_size(pane_id)} ({t}s)")


def check_sizes(r, s, root):
    r.info("size", "frontmost app (laptop focus)", str(lsappinfo_front_bundle()) +
           " (None: focus not known; the TUI size must hold anyway)")
    s.run_fake(root)
    check_size(r, s, root, "start")
    split = s.split(root, "down")
    check_size(r, s, root, "a split")
    s.herdr("pane", "zoom", root, "--on")
    check_size(r, s, root, "zoom on")
    s.herdr("pane", "zoom", root, "--off")
    check_size(r, s, root, "zoom off")
    return split


def check_shell_to_agent(r, s, pane_id, address):
    s.report(pane_id, "claude", "working")
    ok, t = wait_for(lambda: ((s.mirror(pane_id) or {}).get("status") or {}).get("app") == "claude", 5)
    m = s.mirror(pane_id) or {}
    r.check("agent", "an agent started in a shell: the same mirror gains its status", bool(ok)
            and m.get("address") == address, f"{m.get('address')} (was {address}), "
            f"status {json.dumps(m.get('status'))} after {t}s")
    r.check("agent", "...and keeps its shell name", SHELL_NAME.search(str(m.get("name", "")))
            is not None, m.get("name", ""))


def check_hidden_shell_returns(r, s, pane_id, address):
    subprocess.run([HC, "kill", address], capture_output=True, env=s.env())  # as an app's Close
    gone, t = wait_for(lambda: not s.mirrors(pane_id), 5)
    r.check("hidden", "a shell mirror closed from an app goes", bool(gone), f"{t}s")
    time.sleep(3)
    r.check("hidden", "...and stays gone while the pane is a shell", not s.mirrors(pane_id),
            str([m["address"] for m in s.mirrors(pane_id)]))
    s.report(pane_id, "claude", "working")
    back, t = wait_for(lambda: ((s.mirror(pane_id) or {}).get("status") or {}).get("app") == "claude"
                       and s.mirror(pane_id), 6)
    r.check("hidden", "an agent starting in the pane brings it back, announced for the agent",
            bool(back) and back["address"] != address,
            f"{back and back['address']} {back and back['name']} after {t}s")
    time.sleep(3)
    r.check("hidden", "...and it stays live", bool(s.mirror(pane_id)), "")


def check_bridge_restart(r, s, panes):
    before = {p: (s.mirror(p) or {}).get("address") for p in panes}
    pid = s.bridge_pid()
    os.kill(pid, signal.SIGKILL)
    wait_for(lambda: not alive(pid), 5)
    env = dict(s.env(), HERDR_SOCKET_PATH=s.socket, HERDR_PLUGIN_STATE_DIR=str(s.state),
               HERDR_PLUGIN_ROOT=str(REPO), HERDR_PLUGIN_EVENT="startup")
    subprocess.run([str(s.dir / "bin/python3"), "-m", "herdr_bridge.launch"], env=env, check=True,
                   capture_output=True, cwd=REPO)
    new, t = wait_for(lambda: (s.bridge_pid() or pid) != pid and s.bridge_pid(), 15)
    r.check("restart", f"bridge {pid} SIGKILLed, the hook command started another", bool(new),
            f"pid {new} after {t}s")
    time.sleep(4)  # adoption and the first Space write
    r.check("restart", "exactly one bridge process", len(bridge_pids(s.socket)) == 1,
            str(bridge_pids(s.socket)))
    infos = s.core.session_mirrors(s.name)
    r.check("restart", "no pane has two mirrors", not duplicates(infos), str(duplicates(infos)))
    after = {p: (s.mirror(p) or {}).get("address") for p in panes}
    r.check("restart", "every mirror was adopted (same address)", after == before,
            f"before {before}, after {after}")
    blocks = s.space_terminals()
    r.check("restart", "one Space block per live mirror, none twice",
            sorted(blocks) == sorted(a for a in after.values() if a), str(blocks))
    r.check("restart", "one Space for the workspace", len(s.spaces()) == 1,
            str([sp.get("name") for sp in s.spaces()]))


def cmd_run():
    r, s = Report(), Session()
    print(f"session {s.name} (herdr-core HC_SESSION={s.name}), scratch {s.dir}")
    try:
        s.start_server()
        r.check("-", "the startup hook ran this checkout's launch", s.hook_runs() == 1,
                f"{s.hook_runs()} run(s)")
        _, root = s.workspace()
        address = check_shell_in_space(r, s, root)
        split = check_sizes(r, s, root)
        shell2 = check_shell_in_space(r, s, split)
        if shell2:
            check_shell_to_agent(r, s, split, shell2)
        third = s.split(root, "right")
        shell3 = check_shell_in_space(r, s, third)
        if shell3:
            check_hidden_shell_returns(r, s, third, shell3)
        check_bridge_restart(r, s, [root, split, third])
        r.info("-", "root mirror", str(address))
    except Exception as e:
        r.check("-", "the run reached its end", False, repr(e))
    finally:
        finish(r, s, "run")
    return 0 if r.ok else 1


# ---- tabs -----------------------------------------------------------------------------------

def app_tabs(s):
    """(name, id, sorted terminals) per tab of the session's one Space, in order."""
    spaces = s.spaces()
    if len(spaces) != 1:
        return None
    out = []
    for tab in spaces[0].get("tabs", []):
        found = []

        def walk(node):
            if isinstance(node, dict):
                t = (node.get("content") or {}).get("terminal")
                if t:
                    found.append(t)
                for child in node.get("children", []):
                    walk(child)
        walk(tab.get("root"))
        out.append((tab.get("name"), tab.get("id"), sorted(found)))
    return out


def addresses(s, *panes):
    return sorted((s.mirror(p) or {}).get("address", "?") for p in panes)


def check_tabs(r, s, what, want, timeout=10):
    """Wait until the Space's tabs are `want` ((name, panes) pairs); returns the tabs."""
    def now():
        got = app_tabs(s)
        expected = [(name, addresses(s, *panes)) for name, panes in want]
        return got if got and [(n, t) for n, _, t in got] == expected else None
    got, t = wait_for(now, timeout, 0.3)
    r.check(what, "app tabs " + ", ".join(f"{n}: {len(p)} mirror(s)" for n, p in want),
            bool(got), f"after {t}s: {app_tabs(s)}")
    return got or app_tabs(s) or []


def cmd_tabs():
    r, s = Report(), Session()
    print(f"session {s.name} (herdr-core HC_SESSION={s.name}), scratch {s.dir}")
    try:
        s.start_server()
        ws, root = s.workspace()
        first_tab = s.pane(root)["tab_id"]
        s.herdr("tab", "rename", first_tab, "code")
        split = s.split(root)
        made = s.herdr("tab", "create", "--workspace", ws, "--label", "logs", "--no-focus")
        logs, logs_root = made["tab"]["tab_id"], made["root_pane"]["pane_id"]
        tabs = check_tabs(r, s, "create", [("code", [root, split]), ("logs", [logs_root])], 15)
        ids = {n: i for n, i, _ in tabs}

        s.herdr("tab", "rename", logs, "errors")
        tabs = check_tabs(r, s, "rename", [("code", [root, split]), ("errors", [logs_root])])
        r.check("rename", "the renamed tab kept its id",
                {n: i for n, i, _ in tabs}.get("errors") == ids.get("logs"), str(tabs))

        before = s.mirror(split)["address"]
        s.herdr("pane", "move", split, "--tab", logs, "--split", "right",  # pane id first
                "--target-pane", logs_root, "--no-focus")
        check_tabs(r, s, "move", [("code", [root]), ("errors", [logs_root, split])])
        r.check("move", "the moved pane kept its mirror", s.mirror(split)["address"] == before,
                f"{before} -> {s.mirror(split)['address']}")

        check_bridge_restart(r, s, [root, split, logs_root])
        tabs = check_tabs(r, s, "restart", [("code", [root]), ("errors", [logs_root, split])])
        r.check("restart", "every tab kept its id after the restart",
                {i for _, i, _ in tabs} == set(ids.values()), f"{ids} vs {tabs}")

        s.herdr("tab", "close", first_tab)
        tabs = check_tabs(r, s, "close", [("errors", [logs_root, split])])
        r.check("close", "closing the first tab changed no other tab's id",
                [i for _, i, _ in tabs] == [ids.get("logs")], str(tabs))
        r.check("close", "no block left for a closed pane",
                sorted(s.space_terminals()) == addresses(s, logs_root, split),
                str(s.space_terminals()))
    except Exception as e:
        r.check("-", "the run reached its end", False, repr(e))
    finally:
        finish(r, s, "tabs")
    return 0 if r.ok else 1


# ---- server-restart -------------------------------------------------------------------------

def cmd_server_restart():
    r, s = Report(), Session()
    print(f"session {s.name} (herdr-core HC_SESSION={s.name}), scratch {s.dir}")
    try:
        first = s.start_server()
        _, root = s.workspace()
        s.run_fake(root)
        s.report(root, "claude", "idle")
        split = s.split(root)
        panes = [root, split]
        ok, t = wait_for(lambda: all(s.mirror(p) for p in panes), 15)
        r.check("server", "both panes mirrored before the stop", bool(ok), f"{t}s")
        terms = {p: s.pane(p)["terminal_id"] for p in panes}
        s.stop_server()
        gone, t = wait_for(lambda: not alive(first), 10)
        r.check("server", "the bridge stops with its server", bool(gone), f"{t}s")

        s.start_server()
        r.check("server", "the restarted server ran the startup hook again", s.hook_runs() == 2,
                f"{s.hook_runs()} run(s)")
        now = {p: s.pane(p)["terminal_id"] for p in panes}
        r.check("server", "panes keep their ids, with new terminal ids",
                all(now[p] and now[p] != terms[p] for p in panes), f"{terms} -> {now}")
        ok, t = wait_for(lambda: all(s.mirror(p) for p in panes), 15)
        r.check("server", "one live mirror per pane", bool(ok),
                f"{ {p: [m['address'] for m in s.mirrors(p)] for p in panes} } after {t}s")
        infos = s.core.session_mirrors(s.name)
        r.check("server", "no finished leftovers or duplicates",
                all(m.live for m in infos) and not duplicates(infos),
                str([(m.address, m.pane_id, m.live) for m in infos]))
        def attaching(terminal_id):
            return f"terminal attach {terminal_id}" in subprocess.run(
                ["ps", "-A", "-o", "command="], capture_output=True, text=True).stdout

        for p in panes:
            m = s.mirror(p)
            if not m:
                continue
            ok, t = wait_for(lambda: attaching(now[p]), 5)  # the mirror forks its attach
            r.check("server", f"{p}'s mirror attaches the new terminal id", bool(ok),
                    f"{now[p]} ({t}s)")
            r.check("server", f"{p}'s mirror works: typing reaches the pane",
                    s.typed_through(m["address"], p), m["address"])
            r.check("server", f"{p}'s mirror has no status (the agent ended with the server)",
                    m.get("status") is None, json.dumps(m.get("status")))
        blocks = s.space_terminals()
        r.check("server", "the Space holds exactly the new mirrors",
                sorted(blocks) == sorted(s.mirror(p)["address"] for p in panes if s.mirror(p)),
                str(blocks))
    except Exception as e:
        r.check("-", "the run reached its end", False, repr(e))
    finally:
        finish(r, s, "server-restart")
    return 0 if r.ok else 1


def finish(r, s, kind):
    s.remove()
    r.check("-", "the throwaway session is gone", s.name not in leftovers(), s.name)
    r.check("-", "no bridge left on it", not bridge_pids(s.socket), str(bridge_pids(s.socket)))
    r.check("-", "its herdr-core is gone", s.name not in leftover_cores(), s.name)
    out = r.render()
    print("\n" + out)
    RESULTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(RESULTS_FILE, "a") as f:
        f.write(f"\n== e2e_panes {kind} {s.name} {time.strftime('%Y-%m-%d %H:%M:%S')}\n{out}\n")


PHONE_STEPS = """
This checkout is running in the throwaway herdr session {name}, on your real herdr-core, so the phone
sees it. Your real bridges and sessions are untouched.

On the Mac, open its TUI in a terminal window:   herdr --session {name}
It has one workspace, "test-phone", with tabs "code" (three plain shell panes), "logs" and "notes"
(one each).

On the phone (Herdr app):
 1. Open the Space "test-phone ({name})": it shows the same three tabs, in order, each with the
    same panes, arranged as in the TUI. Rename, add and close a tab in the TUI: the phone follows.
 2. Open one shell, type `echo hi` + Enter: the output appears, also in the TUI pane.
 3. The Inbox has no entry for these shells.
 4. In that shell type `claude` + Enter (any agent herdr detects): the open view stays open, and
    the Inbox gains an entry for it. Quit the agent when done.
 5. On another shell's mirror use "Close terminal": it leaves the Space, and the TUI pane keeps
    running. Starting `claude` in that TUI pane brings it back.
 6. On a shell's mirror running e.g. `sleep 100`, press Stop: note what happens to the real shell
    (does `sleep` end, as with Ctrl+C?).
v0.2.0's two fixes:
 7. Open a shell on the phone, then swipe the Herdr app away. In the TUI, `stty size` in that
    pane prints the TUI pane's size, not 120 200. (This fix is for when the bridge doesn't know
    which Mac app is in front: `grep "laptop focus" <bridge log>` prints nothing then.)
 8. With the desktop app open on "test-phone": "Close terminal" on one block in the app, so its
    pane is no longer in the app. Detach the TUI (close its terminal window) and open it again
    with `herdr --session {name}`. The split holding that pane keeps the ratio it had in the TUI;
    the others take the app's proportions.

When done:   python3 -m tests.live.e2e_panes cleanup
(stops and deletes {name}; its bridge then removes its mirrors and its Space).
"""


def cmd_phone():
    """Leave a throwaway session running for the user's phone check (not stopped here)."""
    s = Session(own_core=False)
    s.start_server()
    ws = s.herdr("workspace", "create", "--label", "test-phone", "--no-focus")
    root = ws["root_pane"]["pane_id"]
    panes = [root, s.split(root, "right")]
    panes.append(s.split(panes[1], "down"))
    s.herdr("tab", "rename", ws["tab"]["tab_id"], "code")
    for label in ("logs", "notes"):
        made = s.herdr("tab", "create", "--workspace", ws["workspace"]["workspace_id"],
                       "--label", label, "--no-focus")
        panes.append(made["root_pane"]["pane_id"])
    ok, t = wait_for(lambda: all(s.mirror(p) for p in panes), 15)
    if not ok:
        print(f"not every pane got a mirror after {t}s: see the log; cleanup when done")
        return 1
    print(PHONE_STEPS.format(name=s.name))
    print(f"bridge log: {s.state / (s.name + '.log')}")
    return 0


def cmd_cleanup():
    for name in sorted(set(leftovers()) | set(leftover_cores())):
        print(f"removing {name}")
        remove_session(name)
    for d in Path(tempfile.gettempdir()).glob("hb-ep-*"):  # scratch dirs (shim, state, logs)
        shutil.rmtree(d, ignore_errors=True)
    return 1 if leftovers() or leftover_cores() else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="e2e_panes")
    ap.add_argument("cmd", choices=["run", "server-restart", "tabs", "phone", "cleanup"])
    a = ap.parse_args(argv)
    return {"run": cmd_run, "server-restart": cmd_server_restart, "tabs": cmd_tabs,
            "phone": cmd_phone, "cleanup": cmd_cleanup}[a.cmd]()


if __name__ == "__main__":
    sys.exit(main())
