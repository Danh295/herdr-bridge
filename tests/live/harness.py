"""Shared harness for opt-in tests against the real herdr and hc.

Tests only run when HERDR_BRIDGE_LIVE_TESTS=1. Everything they touch is throwaway: a herdr
workspace labelled `test-bridge-*` with a fake agent in it, and hc terminals named `test-*`
labelled `source=herdr-tui`. Cleanup is registered before use, so it runs even on failure.
"""
import json
import os
import subprocess
import time
import unittest
import uuid
from pathlib import Path

from herdr_bridge.core_adapter import HcConnect, find_tool
from herdr_bridge.ports import DocConflict
from herdr_bridge.herdr_adapter import socket_path_from_env

LIVE = os.environ.get("HERDR_BRIDGE_LIVE_TESTS") == "1"
live_only = unittest.skipUnless(LIVE, "set HERDR_BRIDGE_LIVE_TESTS=1 to run live adapter tests")

FAKE_AGENT = str(Path(__file__).resolve().parent / "fake_agent.sh")


def short_id() -> str:
    return uuid.uuid4().hex[:6]


class Herdr:
    """The herdr CLI pinned to one session socket."""

    def __init__(self, socket_path=None):
        self.socket_path = socket_path or socket_path_from_env()
        self.bin = find_tool("herdr", "/opt/homebrew/bin/herdr")

    def __call__(self, *args):
        out = subprocess.run([self.bin, *args], capture_output=True, text=True, check=True,
                             env=dict(os.environ, HERDR_SOCKET_PATH=self.socket_path)).stdout
        return json.loads(out)["result"] if out.strip().startswith("{") else out


def is_test_space(space) -> bool:
    return isinstance(space, dict) and str(space.get("name", "")).startswith("test-")


def user_part(value) -> str:
    """JSON (original key order, nothing normalised) of everything that is not a `test-*` Space:
    the other top-level keys and the non-test Spaces in order."""
    value = value or {}
    return json.dumps([[(k, v) for k, v in value.items() if k != "spaces"],
                       [s for s in value.get("spaces", []) if not is_test_space(s)]])


def guard_user_spaces(test: unittest.TestCase):
    """Any bridge run writes the user's real `herdr-app` doc (app Spaces, ticket 11). Cleanup
    (registered first, so it runs last, after bridges and workspaces are gone) removes leftover
    `test-*` Spaces by read-modify-write and asserts that everything else is byte-identical."""
    core = HcConnect(Herdr().socket_path)
    test.addCleanup(core.close)
    before = user_part(core.doc_get("herdr-app")[1])

    def check():
        core.reconnect()  # a test may have restarted herdr-core since (ticket 08)
        for _ in range(5):
            version, value = core.doc_get("herdr-app")
            if not value or not any(is_test_space(s) for s in value.get("spaces", [])):
                break
            try:
                core.doc_set("herdr-app", dict(value, spaces=[s for s in value["spaces"]
                                                              if not is_test_space(s)]), version)
                break
            except DocConflict:
                continue
        test.assertEqual(user_part(core.doc_get("herdr-app")[1]), before,
                         "the user's herdr-app Spaces/keys changed during a live test")
    test.addCleanup(check)


class ThrowawayWorkspace:
    """A `test-bridge-<id>` workspace whose one pane runs the fake agent, reported to herdr
    as agent `agent` with status `status`."""

    def __init__(self, test: unittest.TestCase, agent="claude", status="blocked", herdr=None):
        self.herdr = herdr or Herdr()
        guard_user_spaces(test)
        self.label = f"test-bridge-{short_id()}"
        r = self.herdr("workspace", "create", "--label", self.label, "--no-focus")
        self.workspace_id = r["workspace"]["workspace_id"]
        test.addCleanup(self.close)
        self.pane_id = r["root_pane"]["pane_id"]
        self.herdr("pane", "run", self.pane_id, FAKE_AGENT)
        self.wait_output("fake agent ready")
        self.herdr("pane", "report-agent", "--source", "herdr-bridge-test", "--agent", agent,
                   "--state", status, self.pane_id)
        self.agent = agent
        self.terminal_id = self.herdr("pane", "get", self.pane_id)["pane"]["terminal_id"]

    def read(self) -> str:
        r = self.herdr("pane", "read", self.pane_id)
        return r.get("read", {}).get("text", "") if isinstance(r, dict) else str(r)

    def wait_output(self, text, timeout=10.0) -> str:
        end = time.time() + timeout
        while True:
            screen = self.read()
            if text in screen or time.time() > end:
                return screen
            time.sleep(0.3)

    def reported_size(self):
        """The fake agent's last `size=ROWS COLS`, as (cols, rows)."""
        screen = self.read()
        rows, cols = screen.rsplit("size=", 1)[1].split()[:2]
        return int(cols), int(rows)

    def report(self, state: str):
        """Report this pane's agent state to herdr (idle|working|blocked|unknown; herdr itself
        turns an unseen working->idle into done)."""
        self.herdr("pane", "report-agent", "--source", "herdr-bridge-test", "--agent", self.agent,
                   "--state", state, self.pane_id)

    def herdr_status(self) -> str:
        return self.herdr("pane", "get", self.pane_id)["pane"]["agent_status"]

    def split(self):
        """Split the fake agent's pane (the new pane is a plain shell)."""
        self.herdr("pane", "split", self.pane_id, "--direction", "right")

    def close(self):
        try:
            self.herdr("workspace", "close", self.workspace_id)
        except subprocess.CalledProcessError:
            pass


def remove_terminal_later(test: unittest.TestCase, core, terminal: str):
    """Kill + rm one hc terminal at cleanup (core refuses anything not labelled source=herdr-tui)."""
    def cleanup():
        try:
            core.remove_mirror(terminal)
        except Exception:
            pass
    test.addCleanup(cleanup)
