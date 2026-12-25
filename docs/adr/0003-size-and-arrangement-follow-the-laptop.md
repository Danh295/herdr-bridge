# The agent's size follows the laptop screen in front; arrangements are independent

Supersedes the size part of ADR 0001 for the desktop app. The Herdr desktop app keeps every mirror attached at its own pane sizes, and herdr-core gives a terminal the size of its latest (or latest resizing) viewer, so the TUI showed agents shrunk with blank rows below. A program has one screen size, so the TUI and the app can't both be right at once. The user chose: the agent takes the size of the laptop screen in front (the TUI's pane size, or the app's while Herdr.app is frontmost); the phone still resizes it while open; arrangements stay independent while both run, and whichever opens later takes the other's (the TUI only its proportions).

How:
- The mirror program owns the agent's size (it already sat between hc and `herdr agent attach`). The bridge tells it the TUI pane size and the focus (`lsappinfo`, settled 1 s) over the control socket; `mirror.SizePolicy` decides.
- hc doesn't say which viewer set a size, so the phone is inferred: a size change while the TUI is in front that is neither the TUI's, one of the app's last 4 known sizes, nor headless 200x120. Changes within 5 s of a new mirror are the app attaching it; so are changes within 8 s of the bridge noticing Herdr.app launch, and a "phone" seen up to 4 s before that notice (the bridge polls for the app every 2.5 s, so the app may attach first). Checked with the real phone (docs/FINDINGS.md, 2026-12-25).
- Herdr.app pauses while its window is covered and resizes its panes only once uncovered, so no time window is long enough. When the bridge adds a mirror to a Space or changes its block's size while the app runs, it tells that mirror to expect the app: the next unexplained size is the app's, however late. It doesn't apply while a phone is being followed, and ends when the app has resized the mirror, has been in front, or quits.
- While Herdr.app runs, the bridge keeps its Spaces' trees and only adds/removes its own blocks; on quit it writes the TUI's arrangement back. A new mirror goes where the TUI has it if the app still arranges the others as the TUI does (sizes aside) with the user's own blocks after them, else at the end. Until a starting bridge has listed every pane, it removes no block of a mirror it hasn't adopted yet. The user's own blocks in a bridge Space (mods, and terminals the app made) are never removed, also when the Space's last mirror goes; the bridge records the ids of the blocks it made in its state file, because the app's own ids look the same. A TUI client attaching while the app runs gets the app's split ratios (`herdr pane resize`).
- Mirrors carry `mirror_version=2`; older ones are replaced at adoption.

Known limits (GUESS, from how hc reports sizes):
- A Herdr.app window resize or zoom while the app is in the background, or a Space it re-lays out on its own, looks like the phone: the TUI's agents take the app's size until the focus next changes or the app's viewer reports a known size again. Space changes the bridge itself makes, and the app launching (an 8 s grace window), don't.
- The phone app stays attached after leaving an agent's screen or the app, so the agent keeps the phone's size until the app is closed from the App Switcher or the laptop focus changes.
- A phone opened on a mirror that still expects the app is taken for the app: that phone gets the TUI's size, until Herdr.app has been in front once or quits. The app catching up after that phone is then taken for the phone.
- A phone attaching while the app is in front, inside one of those grace windows (a new mirror's, the app launching), or in the 4 s before the app launches or that mirror's own block changes, is taken for the app: its size becomes a known app size, so while the TUI is in front that phone gets the TUI's size rather than its own. The TUI's agents aren't affected.
- Focus, app running and TUI open are polled (0.5 s, 2.5 s, 2.5 s): a TUI closed and reopened within one poll doesn't take the app's proportions. The app is recognised by bundle id `dev.herdr.app` and TUI clients by a `herdr` process in `ps`; if either is wrong the bridge behaves as if the app is never running, or the TUI never reopens.
- With focus detection there are no anchors; a mirror nobody views sits at hc's 200x120, which the mirror maps to the TUI size.
- A new mirror placed as in the TUI resets that Space's block sizes to the TUI's, including ones dragged in the app.
- Mirrors adopted from an older bridge are replaced, so a deploy recreates every mirror once (open phone views close).

## Considered Options
- Pin the agent to the TUI always: the app would show cut-off agents permanently.
- App always wins: the original complaint.
- Ask upstream for a per-viewer no-resize attach in the apps (`terminal.attach` has `observe`, the apps don't use it): still worth asking; it would make the phone independent too.
