"""Opt-in: app Spaces against the real herdr-core `herdr-app` doc (HERDR_BRIDGE_LIVE_TESTS=1).

The doc holds the USER's real Spaces. These tests only add `test-*` Spaces, only through
read-modify-write at the read version, and assert that every other Space and every other
top-level key is byte-identical before and after. Cleanup removes the `test-*` Spaces again.
"""
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from herdr_bridge.bridge import Bridge
from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import HerdrSocket
from herdr_bridge.ports import DocConflict
from herdr_bridge.spaces import DOC
from tests.live.harness import ThrowawayWorkspace, is_test_space, live_only, short_id, user_part
from tests.live.viewer import wait_until


class SpacesCase(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": tempfile.mkdtemp(prefix="hb")})
        env.start()
        self.addCleanup(env.stop)
        self.core = HcConnect(os.path.expanduser(os.environ.get("HERDR_SOCKET_PATH") or
                                                 "~/.config/herdr/herdr.sock"))
        self.addCleanup(self.core.close)
        self.before_version, self.before = self.core.doc_get(DOC)
        self.before_user = user_part(self.before)
        self.addCleanup(self.assert_user_part_unchanged)  # runs after the test-* cleanup below
        self.addCleanup(self.remove_test_spaces)

    def remove_test_spaces(self):
        for _ in range(5):
            version, value = self.core.doc_get(DOC)
            if not value or not any(is_test_space(s) for s in value.get("spaces", [])):
                return
            value = dict(value, spaces=[s for s in value["spaces"] if not is_test_space(s)])
            try:
                self.core.doc_set(DOC, value, version)
                return
            except DocConflict:
                continue

    def assert_user_part_unchanged(self):
        _, now = self.core.doc_get(DOC)
        self.assertEqual(user_part(now), self.before_user)

    def owned_test_spaces(self):
        return [s for s in (self.core.doc_get(DOC)[1] or {}).get("spaces", []) if is_test_space(s)]


@live_only
class DocRoundTrip(SpacesCase):
    def test_doc_get_set_round_trip_and_a_stale_version_conflicts(self):
        version, value = self.core.doc_get(DOC)
        space = {"id": "sp" + "0" * 30 + "ff", "name": "test-bridge-doc-roundtrip", "folder": "/tmp",
                 "tabs": []}
        mine = dict(value or {}, spaces=list((value or {}).get("spaces", [])) + [space])

        self.core.doc_set(DOC, mine, version)
        new_version, read_back = self.core.doc_get(DOC)
        self.assertGreater(new_version, version)
        self.assertIn(space, read_back["spaces"])

        with self.assertRaises(DocConflict):  # the version we first read is stale now
            self.core.doc_set(DOC, read_back, version)
        self.assertIn(space, self.core.doc_get(DOC)[1]["spaces"])  # and nothing was written


@live_only
class BridgeSpacesLive(SpacesCase):
    def setUp(self):
        super().setUp()
        # A Space the bridge does not own, standing in for the user's: it must survive untouched.
        version, value = self.core.doc_get(DOC)
        self.canary = {"id": "sp" + "c" * 30 + "aa", "name": "test-canary-" + short_id(),
                       "folder": "/tmp", "extra": {"k": [1, 2]},
                       "tabs": [{"id": "tb" + "c" * 30 + "aa", "name": "main"}]}
        self.core.doc_set(DOC, dict(value or {}, spaces=list((value or {}).get("spaces", []))
                                    + [self.canary]), version)
        self.ws = ThrowawayWorkspace(self, agent="claude", status="idle")
        self.herdr = HerdrSocket(self.ws.herdr.socket_path, workspace_id=self.ws.workspace_id)
        self.bridge = Bridge(self.herdr, HcConnect(self.ws.herdr.socket_path))
        self.thread = threading.Thread(target=self.bridge.run, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_bridge)

    def stop_bridge(self):
        self.bridge.stop()
        self.thread.join(15)
        self.bridge.core.close()

    def our_space(self):
        return next((s for s in self.owned_test_spaces() if s["id"] != self.canary["id"]), None)

    @property
    def name_prefix(self):
        return self.ws.label

    def test_workspace_becomes_a_space_with_a_direct_block_renames_and_goes_on_stop(self):
        self.assertTrue(wait_until(lambda: self.ws.pane_id in self.bridge.mirrors, 15))
        address = self.bridge.mirrors[self.ws.pane_id]
        self.assertTrue(wait_until(lambda: self.our_space() is not None, 10))
        space = self.our_space()
        self.assertEqual(space["name"], self.ws.label if self.herdr.session == "default"
                         else f"{self.ws.label} ({self.herdr.session})")
        children = space["tabs"][0]["root"]["children"]
        self.assertEqual([b["content"] for b in children], [{"terminal": address}])
        self.assertEqual(user_part(self.core.doc_get(DOC)[1]), self.before_user)

        new_label = self.ws.label + "-renamed"
        self.ws.herdr("workspace", "rename", self.ws.workspace_id, new_label)
        self.assertTrue(wait_until(
            lambda: any(s["name"].startswith(new_label) for s in self.owned_test_spaces()), 10))
        self.assertEqual(len(self.owned_test_spaces()), 2)  # renamed in place (+ the canary)

        self.bridge.stop()
        self.thread.join(20)
        self.assertEqual(self.owned_test_spaces(), [self.canary])  # only the bridge's Space went
        self.assertEqual(user_part(self.core.doc_get(DOC)[1]), self.before_user)

    def test_a_shell_pane_beside_the_agent_has_a_status_less_mirror_placed_as_in_the_tui(self):
        self.assertTrue(wait_until(lambda: self.ws.pane_id in self.bridge.mirrors, 15))
        self.ws.split()  # a shell pane to the right of the agent
        shell = lambda: next((p for p in self.bridge.mirrors if p != self.ws.pane_id), None)
        self.assertTrue(wait_until(lambda: shell() is not None, 15))
        agent_addr, shell_addr = self.bridge.mirrors[self.ws.pane_id], self.bridge.mirrors[shell()]
        core = self.bridge.core
        self.assertTrue(wait_until(lambda: (core.get(agent_addr).get("status") or {}).get("state")
                                   == "idle", 10))
        self.assertTrue(core.get(shell_addr)["name"].endswith(".shell"))
        time.sleep(2)  # any status push (track_pane's first report, a layout re-read) lands by now
        self.assertIsNone(core.get(shell_addr).get("status"))

        def side_by_side():
            space = self.our_space()
            root = space and space["tabs"][0]["root"]
            return bool(root) and root["type"] == "row" and [
                c.get("content", {}).get("terminal") for c in root["children"]] == [agent_addr,
                                                                                     shell_addr]
        self.assertTrue(wait_until(side_by_side, 10), self.our_space())

    def test_closing_the_pane_removes_the_block_and_the_empty_space(self):
        self.assertTrue(wait_until(lambda: self.our_space() is not None, 15))
        self.ws.close()
        self.assertTrue(wait_until(lambda: self.owned_test_spaces() == [self.canary], 10))
