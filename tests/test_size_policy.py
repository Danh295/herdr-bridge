"""SizePolicy: which size the mirror gives the real agent pane (size follows the laptop focus)."""
import unittest

from herdr_bridge.mirror import HEADLESS, SizePolicy

TUI, APP, PHONE = (121, 22), (104, 13), (45, 60)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def policy(outer, tui=TUI, focus=None, clock=None):
    """A policy whose bridge spoke long ago (past the attach grace), unless `clock` is given."""
    clock = clock or Clock()
    p = SizePolicy(outer, clock)
    p.on_view(tui, focus)
    clock.now += 60
    return p


class SizePolicyTest(unittest.TestCase):
    def test_without_the_bridge_it_follows_the_outer_size_as_before(self):
        p = SizePolicy(APP)
        self.assertEqual(p.target(), APP)
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)

    def test_without_a_focus_it_still_follows_a_viewers_size(self):
        # e.g. no focus detection on this machine: the anchors keep today's behaviour
        p = policy(TUI, focus=None)
        p.on_outer(APP)
        self.assertEqual(p.target(), APP)

    def test_without_a_focus_a_mirror_never_viewed_follows_the_tui_size(self):
        # its outer size is only the size it was created at: a split or zoom must still reach
        # the pane while focus detection doesn't answer
        p = policy(TUI, focus=None)
        p.on_view((118, 18))
        self.assertEqual(p.target(), (118, 18))

    def test_without_a_focus_and_without_viewers_it_has_the_tui_size(self):
        # e.g. focus detection never answers: nothing else would hold the TUI size
        self.assertEqual(policy(HEADLESS, focus=None).target(), TUI)

    def test_tui_in_front_keeps_the_tui_size_against_the_desktop_app(self):
        p = policy(APP, focus="tui")
        self.assertEqual(p.target(), TUI)

    def test_app_in_front_follows_the_desktop_app(self):
        p = policy(APP, focus="tui")
        p.on_view(focus="app")
        self.assertEqual(p.target(), APP)
        p.on_view(focus="tui")
        self.assertEqual(p.target(), TUI)

    def test_desktop_app_resizing_while_in_front_is_followed(self):
        p = policy(APP, focus="app")
        p.on_outer((90, 30))
        self.assertEqual(p.target(), (90, 30))
        p.on_view(focus="tui")
        p.on_outer((90, 30))
        self.assertEqual(p.target(), TUI)

    def test_app_in_front_with_no_viewer_keeps_the_tui_size(self):
        p = policy(HEADLESS, focus="app")
        self.assertEqual(p.target(), TUI)

    def test_phone_attaching_while_tui_in_front_is_followed_then_released(self):
        p = policy(APP, focus="tui")
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)
        p.on_outer(APP)  # phone gone: the desktop app's viewer is the latest again
        self.assertEqual(p.target(), TUI)

    def test_phone_released_when_the_anchor_or_nobody_is_left(self):
        for back in (TUI, HEADLESS):
            p = policy(TUI, focus="tui")
            p.on_outer(PHONE)
            self.assertEqual(p.target(), PHONE)
            p.on_outer(back)
            self.assertEqual(p.target(), TUI, back)

    def test_coming_back_to_the_laptop_ends_phone_mode(self):
        p = policy(APP, focus="tui")
        p.on_outer(PHONE)
        p.on_view(focus="app")
        p.on_view(focus="tui")
        self.assertEqual(p.target(), TUI)

    def test_tui_resize_is_followed(self):
        p = policy(APP, focus="tui")
        p.on_view(tui=(80, 40))
        self.assertEqual(p.target(), (80, 40))

    def test_anchor_resize_to_the_new_tui_size_is_not_the_phone(self):
        p = policy(TUI, focus="tui")
        p.on_view(tui=(80, 40))
        p.on_outer((80, 40))  # the anchor followed the pane
        self.assertEqual(p.target(), (80, 40))

    def test_the_desktop_app_attaching_a_new_mirror_is_not_the_phone(self):
        clock = Clock()
        p = SizePolicy(HEADLESS, clock)
        p.on_view(TUI, "tui")
        clock.now = 1.5
        p.on_outer(APP)  # the open desktop app picked up the new mirror
        self.assertEqual(p.target(), TUI)
        clock.now = 30
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)
        p.on_outer(APP)
        self.assertEqual(p.target(), TUI)

    def test_a_relayout_grace_makes_app_resizes_not_the_phone(self):
        clock = Clock()
        p = policy(APP, focus="tui", clock=clock)
        p.open_grace(4)
        p.on_outer((60, 15))  # the app re-laid out the Space the bridge changed
        self.assertEqual(p.target(), TUI)
        clock.now += 10
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)
        p.on_outer((60, 15))  # the app's new size is now known: phone gone
        self.assertEqual(p.target(), TUI)


    def test_the_desktop_app_launching_behind_the_tui_is_not_the_phone(self):
        clock = Clock()
        p = policy(HEADLESS, focus="tui", clock=clock)
        p.on_outer(APP)  # the app attached before the bridge noticed it launching
        self.assertEqual(p.target(), APP)  # briefly taken for the phone...
        clock.now += 2.5
        p.open_grace(8)  # ...until the bridge's launch grace arrives
        self.assertEqual(p.target(), TUI)
        p.on_outer((90, 30))  # its other windows attaching
        self.assertEqual(p.target(), TUI)
        clock.now += 30
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)
        p.on_outer(APP)
        self.assertEqual(p.target(), TUI)

    def test_the_app_launching_while_the_phone_is_open_is_still_forgiven(self):
        clock = Clock()
        p = policy(APP, focus="tui", clock=clock)
        p.on_outer(PHONE)
        clock.now += 60
        p.on_outer((90, 30))  # the app launched; it attached after the phone
        clock.now += 2
        p.open_grace(8)
        self.assertEqual(p.target(), TUI)

    def test_a_grace_does_not_forgive_a_phone_seen_long_before(self):
        clock = Clock()
        p = policy(APP, focus="tui", clock=clock)
        p.on_outer(PHONE)
        clock.now += 20
        p.open_grace(4)
        self.assertEqual(p.target(), PHONE)

    def test_a_phone_seen_while_the_app_was_in_front_does_not_hide_the_app_size(self):
        p = policy(APP, focus="app")
        p.on_outer(PHONE)  # phone attached while the app was in front: can't be told apart
        p.on_view(focus="tui")
        self.assertEqual(p.target(), TUI)
        p.on_outer(APP)  # phone gone: the app's size is still known, so this isn't the phone
        self.assertEqual(p.target(), TUI)

    def test_only_a_few_app_sizes_are_remembered(self):
        p = policy(APP, focus="app")
        for cols in range(60, 66):
            p.on_outer((cols, 20))
        self.assertEqual(len(p.app_sizes), 4)
        self.assertNotIn(APP, p.app_sizes)

    # ---- the app pauses while covered and resizes whenever it is next uncovered ----

    def owed(self, outer=APP):
        """TUI in front, the app behind it still has to catch up, long past every grace."""
        clock = Clock()
        p = policy(outer, focus="tui", clock=clock)
        p.expect_app(True)
        clock.now += 600
        return p, clock

    def test_the_covered_app_catching_up_late_is_not_the_phone(self):
        p, clock = self.owed(HEADLESS)
        p.on_outer((30, 41))
        self.assertEqual(p.target(), TUI)
        clock.now += 1
        p.on_outer((34, 41))  # the same catch-up, settling
        self.assertEqual(p.target(), TUI)

    def test_after_the_app_caught_up_the_phone_is_followed_again(self):
        p, clock = self.owed()
        p.on_outer((30, 41))
        clock.now += 60
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)
        p.on_outer((30, 41))
        self.assertEqual(p.target(), TUI)

    def test_the_app_catching_up_at_a_size_it_had_before_counts(self):
        p, clock = self.owed(HEADLESS)
        p.app_sizes = [APP]
        p.on_outer(APP)
        clock.now += 60
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)

    def test_sizes_that_are_not_the_apps_do_not_count_as_catching_up(self):
        p, clock = self.owed()
        p.on_outer(HEADLESS)
        p.on_outer(TUI)
        clock.now += 60
        p.on_outer((30, 41))
        self.assertEqual(p.target(), TUI)

    def test_a_phone_leaving_is_not_the_app_catching_up(self):
        clock = Clock()
        p = policy(APP, focus="tui", clock=clock)
        p.on_outer(PHONE)
        clock.now += 60
        p.expect_app(True)
        self.assertEqual(p.target(), PHONE)  # still open
        p.on_outer(APP)  # back to the size the app had before
        clock.now += 60
        p.on_outer((30, 41))  # only now does the app catch up
        self.assertEqual(p.target(), TUI)

    def test_bringing_the_app_forward_clears_a_phone_mistaken_for_it(self):
        p, clock = self.owed()
        p.on_outer(PHONE)  # opened before the app caught up: the known trade-off
        self.assertEqual(p.target(), TUI)
        p.on_outer(APP)
        p.on_view(focus="app")
        p.on_view(focus="tui")
        clock.now += 60
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)

    def test_an_app_that_was_in_front_has_caught_up(self):
        p, clock = self.owed()
        p.on_view(focus="app")
        p.on_view(focus="tui")
        clock.now += 60
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)

    def test_an_app_that_quit_owes_nothing(self):
        p, clock = self.owed()
        p.expect_app(False)
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)

    def test_an_open_phone_changing_size_is_still_the_phone(self):
        clock = Clock()
        p = policy(APP, focus="tui", clock=clock)
        p.on_outer(PHONE)
        clock.now += 60
        p.expect_app(True)
        p.on_outer((45, 30))  # its keyboard opens
        self.assertEqual(p.target(), (45, 30))

    def test_a_phone_mistaken_for_the_app_is_forgotten_when_the_app_quits(self):
        p, clock = self.owed()
        p.on_outer(PHONE)
        p.on_outer(HEADLESS)
        p.expect_app(False)
        clock.now += 60
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)

    def test_the_apps_caught_up_size_survives_a_phone_open_as_it_comes_forward(self):
        p, clock = self.owed()
        p.on_outer((30, 41))
        clock.now += 60
        p.on_outer(PHONE)
        p.on_view(focus="app")
        p.on_view(focus="tui")
        p.on_outer((30, 41))
        self.assertEqual(p.target(), TUI)

    def test_an_app_that_caught_up_before_the_focus_was_known_counts(self):
        clock = Clock()
        p = SizePolicy(TUI, clock)
        p.expect_app(True)
        p.on_outer((30, 41))
        p.on_view(TUI, "tui")
        clock.now += 60
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)

    def test_an_app_resize_that_beat_the_message_is_the_one_expected(self):
        clock = Clock()
        p = policy(APP, focus="tui", clock=clock)
        p.on_outer((60, 15))  # the app was quicker than the bridge's message
        clock.now += 0.2
        p.expect_app(True)
        self.assertEqual(p.target(), TUI)
        clock.now += 60
        p.on_outer(PHONE)
        self.assertEqual(p.target(), PHONE)


if __name__ == "__main__":
    unittest.main()
