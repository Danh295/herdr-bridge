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

    def test_without_a_focus_it_still_follows_the_outer_size(self):
        # e.g. no focus detection on this machine: the anchors keep today's behaviour
        self.assertEqual(policy(APP, focus=None).target(), APP)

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


if __name__ == "__main__":
    unittest.main()
