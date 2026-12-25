# Accept that the phone resizes the agent while it is viewing

_Superseded in part by ADR 0003: with focus detection (macOS) there are no anchors, and the desktop app no longer resizes the agent while the TUI is in front. The phone part still holds._

herdr-core gives a terminal the size of its most recently attached viewer, and the phone app attaches as a full (resizing) viewer for as long as the app is open. So opening a mirror on the phone resizes the real agent pane on the laptop to the phone's size; when the app disconnects, the anchor restores the laptop size (both confirmed in `docs/resize-spike-results.md`). We accept this for v1: phone use usually means the laptop is unattended, and the alternatives either can't take input (`herdr terminal session observe`) or garble the phone view (a wrapper that pins the inner size).

## Considered Options
- Anchor re-asserts its size: fights the phone; both sides thrash. Rejected.
- Observe-only mirrors: no resize, but no typing from the phone. Kept as a follow-up spike, with `herdr terminal session control --cols/--rows`.
- Size-decoupling wrapper: pane never resizes; phone receives a laptop-width stream. Unverified on the phone.
