"""Pure helpers of the v1 end-to-end script (ticket 09)."""
import os
import tempfile
import unittest

from herdr_bridge.ports import MirrorInfo

from tests.live.e2e_report import PHONE_CHECKLIST, Report, duplicates, load_state, parse_answers, save_state


class PhoneAnswers(unittest.TestCase):
    def test_one_answer_per_checklist_item_y_passes_n_fails(self):
        self.assertEqual(len(PHONE_CHECKLIST), 4)
        self.assertEqual(parse_answers("yYny"), [True, True, False, True])

    def test_items_name_their_criterion_and_the_close_the_app_step_has_no_verdict(self):
        self.assertEqual([c for c, _ in PHONE_CHECKLIST], ["1", "2", None, "6"])

    def test_a_wrong_number_of_answers_or_other_letters_is_refused(self):
        for bad in ("yyy", "yyyyy", "yyxy", ""):
            with self.assertRaises(ValueError):
                parse_answers(bad)


class RunState(unittest.TestCase):
    def test_what_run_left_behind_reaches_phone_and_cleanup(self):
        path = os.path.join(tempfile.mkdtemp(prefix="hbe"), "e2e.json")
        state = {"workspaces": [{"socket": "/s/herdr.sock", "workspace_id": "wA", "pane_id": "wA:p1"}]}
        save_state(path, state)
        self.assertEqual(load_state(path), state)

    def test_no_state_file_means_nothing_left_behind(self):
        self.assertEqual(load_state("/nonexistent/e2e.json"), {"workspaces": []})


class Reporting(unittest.TestCase):
    def test_a_criterion_passes_only_if_none_of_its_checks_failed(self):
        r = Report()
        r.check("1", "mirror appears", True, "t5 after 0.4s")
        r.check("1", "status follows", False, "still idle after 2s")
        r.check("4", "no duplicates", True, "")
        self.assertEqual(r.verdicts(), {"1": "FAIL", "4": "PASS"})
        self.assertFalse(r.ok)

    def test_info_lines_never_fail_a_criterion(self):
        r = Report()
        r.check("3", "anchor holds the inner size", True, "89x48")
        r.info("3", "agent pty size", "79x66 (workspace not viewed)")
        self.assertEqual(r.verdicts(), {"3": "PASS"})
        self.assertTrue(r.ok)

    def test_the_summary_shows_every_check_with_its_evidence(self):
        r = Report()
        r.check("5", "pane close removes its mirror", False, "t9 still live")
        text = r.render()
        self.assertIn("FAIL", text)
        self.assertIn("pane close removes its mirror", text)
        self.assertIn("t9 still live", text)


class Duplicates(unittest.TestCase):
    def test_a_pane_with_two_live_mirrors_is_a_duplicate(self):
        mirrors = [MirrorInfo("t1", "a", "w1:p1", True), MirrorInfo("t2", "a-2", "w1:p1", True),
                   MirrorInfo("t3", "b", "w1:p2", True)]
        self.assertEqual(duplicates(mirrors), ["w1:p1"])

    def test_a_finished_leftover_beside_a_live_mirror_is_not_a_duplicate(self):
        mirrors = [MirrorInfo("t1", "a", "w1:p1", True), MirrorInfo("t2", "a", "w1:p1", False)]
        self.assertEqual(duplicates(mirrors), [])


if __name__ == "__main__":
    unittest.main()
