# The agent's size follows the laptop screen in front; arrangements are independent

Supersedes the size part of ADR 0001 for the desktop app. The Herdr desktop app keeps every mirror attached at its own pane sizes, and herdr-core gives a terminal the size of its latest (or latest resizing) viewer, so the TUI showed agents shrunk with blank rows below. A program has one screen size, so the TUI and the app can't both be right at once. The user chose: the agent takes the size of the laptop screen in front (the TUI's pane size, or the app's while Herdr.app is frontmost); the phone still resizes it while open; arrangements stay independent while both run, and whichever opens later takes the other's (the TUI only its proportions).

How:
- The mirror program owns the agent's size (it already sat between hc and `herdr agent attach`). The bridge tells it the TUI pane size and the focus (`lsappinfo`, settled 1 s) over the control socket; `mirror.SizePolicy` decides.
- hc doesn't say which viewer set a size, so the phone is inferred: a size change while the TUI is in front that is neither the TUI's, the app's last known, nor headless 200x120. Changes within 5 s of a new mirror are the app attaching it. GUESS that this holds for the real phone: the user checks it.
- While Herdr.app runs, the bridge keeps its Spaces' trees and only adds/removes blocks; on quit it writes the TUI's arrangement back. A TUI client attaching while the app runs gets the app's split ratios (`herdr pane resize`).
- Mirrors carry `mirror_version=2`; older ones are replaced at adoption.

## Considered Options
- Pin the agent to the TUI always: the app would show cut-off agents permanently.
- App always wins: the original complaint.
- Ask upstream for a per-viewer no-resize attach in the apps (`terminal.attach` has `observe`, the apps don't use it): still worth asking; it would make the phone independent too.
