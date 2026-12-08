import re
import unittest

from herdr_bridge.naming import mirror_name, unique_mirror_name

HC_NAME = re.compile(r"^[a-z0-9_.-]{1,32}$")


class MirrorNameFollowsHcRules(unittest.TestCase):
    def test_session_workspace_label_and_agent_joined_with_dots(self):
        self.assertEqual(mirror_name("personal", "Portfolio", "claude"), "personal.portfolio.claude")

    def test_spaces_and_odd_characters_become_dashes(self):
        self.assertEqual(mirror_name("work", "herdr setup", "claude"), "work.herdr-setup.claude")
        self.assertEqual(mirror_name("work", "Foo/Bar (wip)!", "codex"), "work.foo-bar-wip.codex")

    def test_long_labels_are_cut_to_32_keeping_session_and_agent(self):
        name = mirror_name("personal", "a very long workspace label that goes on and on",
                           "antigravity")
        # 32 - len("personal.") - len(".antigravity") = 11 chars of label
        self.assertEqual(name, "personal.a-very-long.antigravity")

    def test_long_session_names_are_capped(self):
        name = mirror_name("/tmp/some/odd/socket/herdr.sock", "Portfolio", "claude")
        self.assertEqual(name, "tmp-some-odd.portfolio.claude")

    def test_label_with_nothing_usable_is_left_out(self):
        self.assertEqual(mirror_name("default", "🚀🚀", "claude"), "default.claude")

    def test_every_result_is_a_valid_hc_name(self):
        for session, label, agent in [("s" * 40, "x" * 80, "y" * 80), ("--", "--", "--"),
                                      ("work", "Ünïcødé", "Claude Code"),
                                      ("default", "a.b_c-d", "agy"), ("", "", "")]:
            with self.subTest(session=session, label=label, agent=agent):
                self.assertRegex(mirror_name(session, label, agent), HC_NAME)


class UniqueMirrorName(unittest.TestCase):
    def test_free_name_is_unchanged(self):
        self.assertEqual(unique_mirror_name("personal", "Portfolio", "claude", {"x"}),
                         "personal.portfolio.claude")

    def test_taken_name_gets_a_numeric_suffix(self):
        taken = {"personal.portfolio.claude", "personal.portfolio.claude-2"}
        self.assertEqual(unique_mirror_name("personal", "Portfolio", "claude", taken),
                         "personal.portfolio.claude-3")

    def test_suffix_fits_within_hc_rules_for_a_maximal_name(self):
        base = unique_mirror_name("personal", "w" * 50, "claude", set())
        got = unique_mirror_name("personal", "w" * 50, "claude", {base})
        self.assertRegex(got, HC_NAME)
        self.assertNotEqual(got, base)
        self.assertTrue(got.endswith("-2"))


if __name__ == "__main__":
    unittest.main()
