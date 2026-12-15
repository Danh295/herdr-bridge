# The agent's size follows the laptop screen in front; arrangements are independent

Supersedes the size part of ADR 0001 for the desktop app. The Herdr desktop app keeps every mirror attached at its own pane sizes, and herdr-core gives a terminal the size of its latest (or latest resizing) viewer, so the TUI showed agents shrunk with blank rows below. A program has one screen size, so the TUI and the app can't both be right at once. The user chose: the agent takes the size of the laptop screen in front (the TUI's pane size, or the app's while Herdr.app is frontmost); the phone still resizes it while open; arrangements stay independent while both run, and whichever opens later takes the other's (the TUI only its proportions).

How:
- The mirror program owns the agent's size (it already sat between hc and `herdr agent attach`). The bridge tells it the TUI pane size and the focus (`lsappinfo`, settled 1 s) over the control socket; `mirror.SizePolicy` decides.
- hc doesn't say which viewer set a size, so the phone is inferred: a size change while the TUI is in front that is neither the TUI's, the app's last known, nor headless 200x120. Changes within 5 s of a new mirror are the app attaching it. GUESS that this holds for the real phone: the user checks it.
- While Herdr.app runs, the bridge keeps its Spaces' trees and only adds/removes blocks; on quit it writes the TUI's arrangement back. A TUI client attaching while the app runs gets the app's split ratios (`herdr pane resize`).
- Mirrors carry `mirror_version=2`; older ones are replaced at adoption.

Known limits (GUESS, from how hc reports sizes):
- A Herdr.app window resize or zoom while the app is in the background, or a Space it re-lays out on its own, looks like the phone: the TUI's agents take the app's size until the focus next changes or the app's viewer reports a known size again. Space changes the bridge itself makes open a 4 s grace window, so those don't.
- With focus detection there are no anchors; a mirror nobody views sits at hc's 200x120, which the mirror maps to the TUI size.
- Mirrors adopted from an older bridge are replaced, so a deploy recreates every mirror once (open phone views close).

## Considered Options
- Pin the agent to the TUI always: the app would show cut-off agents permanently.
- App always wins: the original complaint.
- Ask upstream for a per-viewer no-resize attach in the apps (`terminal.attach` has `observe`, the apps don't use it): still worth asking; it would make the phone independent too.
