"""Ticket 11: one app Space per herdr workspace, kept in the hc doc `herdr-app`."""
import copy
import os
import tempfile
import unittest
from unittest import mock

from herdr_bridge.bridge import Bridge
from herdr_bridge.ports import (AgentPane, ListingComplete, MirrorEnded, PaneClosed, PanePresent, Size,
                                StatusChanged, WorkspaceRenamed)
from herdr_bridge.spaces import DOC, DesiredSpace, merge_spaces, space_id
from tests.fakes import FakeCore, FakeHerdr


def pane(pane_id="w1:p1", ws="w1", label="Portfolio", agent="claude", status="idle", cwd="/work/a"):
    return AgentPane(pane_id, label, agent, status, Size(100, 40), workspace_id=ws, cwd=cwd)


USER_SPACE = {"id": "spUSER", "name": "mine", "folder": "/x", "tabs": [{"id": "tbU", "name": "main"}]}


class Case(unittest.TestCase):
    session = "default"

    def setUp(self):
        d = tempfile.mkdtemp(prefix="hbs")
        env = mock.patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": d})
        env.start()
        self.addCleanup(env.stop)
        self.core = FakeCore()
        self.herdr = FakeHerdr(session=self.session)
        self.bridge = Bridge(self.herdr, self.core)
        self.bridge._spaces_ready = self.listing_done  # prune only after ListingComplete

    listing_done = True

    def handle(self, *events):
        for e in events:
            self.bridge.handle(e)

    def doc(self):
        return self.core.docs[DOC][1]

    def spaces(self):
        return {s["name"]: s for s in self.doc()["spaces"]}

    @staticmethod
    def blocks(space):
        return [b["content"]["terminal"] for b in space["tabs"][0]["root"]["children"]]


class SpacesFromMirrors(Case):
    def test_mirrors_in_two_workspaces_yield_two_spaces_with_the_right_blocks(self):
        self.handle(PanePresent(pane("w1:p1", "w1", "Portfolio")),
                    PanePresent(pane("w1:p2", "w1", "Portfolio")),
                    PanePresent(pane("w2:p1", "w2", "herdr setup")))

        spaces = self.spaces()
        self.assertEqual(set(spaces), {"Portfolio", "herdr setup"})
        self.assertEqual(self.blocks(spaces["Portfolio"]), ["t1", "t2"])
        self.assertEqual(self.blocks(spaces["herdr setup"]), ["t3"])
        self.assertEqual(spaces["Portfolio"]["id"], space_id("default", "w1"))
        self.assertEqual(spaces["Portfolio"]["folder"], "/work/a")

    def test_the_block_points_straight_at_the_mirror_and_matches_the_app_shape(self):
        self.handle(PanePresent(pane()))
        tab = self.spaces()["Portfolio"]["tabs"][0]
        self.assertEqual(tab["name"], "main")
        self.assertEqual(tab["root"]["type"], "row")
        self.assertEqual(tab["root"]["id"], tab["id"])
        block = tab["root"]["children"][0]
        self.assertEqual((block["type"], block["content"]), ("block", {"terminal": "t1"}))
        self.assertTrue(block["id"].startswith("p") and len(block["id"]) == 33)
        self.assertTrue(tab["id"].startswith("tb") and self.spaces()["Portfolio"]["id"].startswith("sp"))

    def test_a_non_default_session_names_its_spaces_with_the_session(self):
        self.herdr = FakeHerdr(session="personal")
        self.bridge = Bridge(self.herdr, self.core)
        self.handle(PanePresent(pane()))
        self.assertEqual(set(self.spaces()), {"Portfolio (personal)"})

    def test_a_recreated_mirror_updates_its_block(self):
        self.handle(PanePresent(pane(agent="claude")), PanePresent(pane(agent="codex")))
        self.assertEqual(self.blocks(self.spaces()["Portfolio"]), ["t2"])
        self.assertEqual(len(self.doc()["spaces"]), 1)

    def test_removing_a_pane_removes_its_block_and_then_the_empty_space(self):
        self.handle(PanePresent(pane("w1:p1")), PanePresent(pane("w1:p2")))
        self.handle(PaneClosed("w1:p1"))
        self.assertEqual(self.blocks(self.spaces()["Portfolio"]), ["t2"])
        self.handle(PaneClosed("w1:p2"))
        self.assertEqual(self.doc()["spaces"], [])

    def test_a_dismissed_mirror_loses_its_block_and_a_revival_brings_it_back(self):
        self.handle(PanePresent(pane(status="idle")))
        self.handle(MirrorEnded("t1"))
        self.assertEqual(self.doc()["spaces"], [])
        self.handle(StatusChanged("w1:p1", "blocked"))
        self.assertEqual(self.blocks(self.spaces()["Portfolio"]), ["t2"])

    def test_rename_renames_the_space(self):
        self.handle(PanePresent(pane()))
        self.handle(WorkspaceRenamed("w1", "Renamed"))
        self.assertEqual(set(self.spaces()), {"Renamed"})
        self.assertEqual(self.spaces()["Renamed"]["id"], space_id("default", "w1"))

    def test_a_tracked_pane_announced_with_a_new_label_renames_its_space(self):
        # e.g. the workspace.renamed event was missed; the next PanePresent carries the new label
        self.handle(PanePresent(pane()))
        self.handle(PanePresent(pane(label="Renamed")))
        self.assertEqual(set(self.spaces()), {"Renamed"})

    def test_the_folder_is_kept_once_the_space_exists(self):
        self.handle(PanePresent(pane()), PanePresent(pane("w1:p2", cwd="/work/b")))
        self.handle(PaneClosed("w1:p1"))  # p2 is now the first pane, with another cwd
        self.assertEqual(self.spaces()["Portfolio"]["folder"], "/work/a")

    def test_a_status_change_writes_nothing(self):
        self.handle(PanePresent(pane()))
        writes = len(self.core.doc_writes)
        self.handle(StatusChanged("w1:p1", "working"), PanePresent(pane(status="working")))
        self.assertEqual(len(self.core.doc_writes), writes)

    def test_clean_stop_removes_the_bridge_spaces(self):
        self.core.docs[DOC] = (1, {"spaces": [USER_SPACE]})
        self.handle(PanePresent(pane("w1:p1", "w1")), PanePresent(pane("w2:p1", "w2", "Other")))
        self.bridge._clean_stop()
        self.assertEqual(self.doc(), {"spaces": [USER_SPACE]})


class UserDataIsUntouched(Case):
    def test_user_spaces_and_other_keys_survive_every_kind_of_change(self):
        other = {"prefs": {"theme": "dark"}, "spaces": [USER_SPACE, {"id": "spU2", "name": "n", "extra": [1]}]}
        self.core.docs[DOC] = (7, copy.deepcopy(other))
        self.handle(PanePresent(pane()), PanePresent(pane("w1:p2")), WorkspaceRenamed("w1", "R"),
                    PaneClosed("w1:p1"), ListingComplete(), PaneClosed("w1:p2"))
        self.assertEqual(self.doc(), other)

    def test_a_space_that_is_not_bridge_owned_is_never_removed_even_if_named_alike(self):
        lookalike = {"id": "spNOTMINE", "name": "Portfolio", "folder": "/y", "tabs": []}
        self.core.docs[DOC] = (1, {"spaces": [lookalike]})
        self.handle(PanePresent(pane()), ListingComplete(), PaneClosed("w1:p1"))
        self.assertEqual(self.doc()["spaces"], [lookalike])

    def test_a_missing_doc_is_not_created_when_there_is_nothing_to_show(self):
        self.handle(ListingComplete())
        self.bridge._clean_stop()
        self.assertEqual(self.core.doc_writes, [])


class Conflicts(Case):
    def test_a_version_conflict_is_retried(self):
        self.core.doc_conflicts = 2
        self.handle(PanePresent(pane()))
        self.assertEqual(self.blocks(self.spaces()["Portfolio"]), ["t1"])

    def test_the_retry_rereads_so_a_concurrent_user_change_is_kept(self):
        self.core.docs[DOC] = (1, {"spaces": []})
        real_set = self.core.doc_set
        calls = []

        def racing_set(name, value, version):
            if not calls:  # the app writes its own Space just before our write lands
                calls.append(1)
                self.core.docs[DOC] = (version + 1, {"spaces": [USER_SPACE]})
            real_set(name, value, version)
        self.core.doc_set = racing_set
        self.handle(PanePresent(pane()))
        self.assertEqual(set(self.spaces()), {"mine", "Portfolio"})

    def test_giving_up_after_repeated_conflicts_is_logged_and_does_not_stop_mirroring(self):
        self.core.doc_conflicts = 99
        with self.assertLogs("herdr_bridge", "ERROR"):
            self.handle(PanePresent(pane()))
        self.assertEqual(self.core.docs[DOC][1], None)
        self.assertEqual(self.bridge.mirrors, {"w1:p1": "t1"})

    def test_a_failing_doc_does_not_stop_mirroring(self):
        def broken(name):
            raise RuntimeError("hc down")
        self.core.doc_get = broken
        with self.assertLogs("herdr_bridge", "ERROR"):
            self.handle(PanePresent(pane()))
        self.assertEqual(self.bridge.mirrors, {"w1:p1": "t1"})


class Reconcile(Case):
    listing_done = False

    def start_with_old_spaces(self):
        """A previous bridge left a Space for workspace w9 (gone now) and one for w1 (still there)."""
        gone = {"id": space_id("default", "w9"), "name": "gone", "folder": "/", "tabs": []}
        stale = {"id": space_id("default", "w1"), "name": "stale", "folder": "/", "tabs": []}
        self.core.docs[DOC] = (3, {"spaces": [USER_SPACE, gone, stale]})
        self.bridge.spaces._store([gone["id"], stale["id"]], [])

    def test_spaces_of_vanished_workspaces_are_swept_once_the_listing_is_complete(self):
        self.start_with_old_spaces()
        self.handle(PanePresent(pane()))
        self.assertIn("gone", self.spaces())  # not pruned before the listing is complete
        self.handle(ListingComplete())
        self.assertEqual(set(self.spaces()), {"mine", "Portfolio"})

    def test_an_unscoped_state_file_is_not_shared_with_other_sessions(self):
        other = Bridge(FakeHerdr(session="work"), self.core)
        self.assertNotEqual(other.spaces.state_path, self.bridge.spaces.state_path)
        self.assertNotEqual(space_id("work", "w1"), space_id("default", "w1"))

    def test_a_workspace_scoped_bridge_keeps_its_own_state_file(self):
        class Scoped(FakeHerdr):
            workspace_id = "w1"
        scoped = Bridge(Scoped(), self.core)
        self.assertNotEqual(scoped.spaces.state_path, self.bridge.spaces.state_path)


class MergeIsPure(unittest.TestCase):
    def test_merge_does_not_modify_its_input(self):
        value = {"spaces": [USER_SPACE]}
        before = copy.deepcopy(value)
        merge_spaces(value, {"spX": {"id": "spX", "name": "n", "folder": "/", "tabs": [{"id": "tb", "name": "main"}]}},
                     set())
        self.assertEqual(value, before)

    def test_extra_keys_and_tabs_the_app_added_to_an_owned_space_are_kept(self):
        sid = space_id("default", "w1")
        existing = {"id": sid, "name": "old", "folder": "/", "color": "red",
                    "tabs": [{"id": "tbOther", "name": "user tab"}]}
        wanted = {"id": sid, "name": "new", "folder": "/n", "tabs": [{"id": "tbMine", "name": "main",
                                                                  "root": {"type": "row", "id": "tbMine", "children": []}}]}
        merged = merge_spaces({"spaces": [existing]}, {sid: wanted}, {sid})["spaces"][0]
        self.assertEqual((merged["name"], merged["color"], merged["folder"]), ("new", "red", "/"))
        self.assertEqual([t["id"] for t in merged["tabs"]], ["tbMine", "tbOther"])

    def test_an_unexpected_doc_shape_is_refused(self):
        with self.assertRaises(ValueError):
            merge_spaces({"spaces": "nope"}, {}, set())
        with self.assertRaises(ValueError):
            merge_spaces([1], {}, set())


if __name__ == "__main__":
    unittest.main()
