# Resize spike results (2026-12-06)

Setup: throwaway workspace `resize-spike` (`wF`, default session), pane `wF:p1` running `fake-agent.sh` (prints `stty size` = rows cols). The laptop size was 177x50. The mirror `spike-resize` ran `mirror-wrapper.sh` (OSC 7501 + `herdr agent attach wF:p1`).

## (a) terminal.run with size = pane size → real pane unchanged — CONFIRMED
`hcrpc.py terminal.run {size:{cols:177,rows:50}, ...}` → `hc get`: `cols 177 rows 50`, status `{app:claude,state:blocked}`; pane ticks stayed `size=50 177`.

## (b) Following laptop resizes
- Without help, the mirror does **not** follow. CONFIRMED: after splitting the tab, layout gave p1 an 89-wide rect, but p1 stayed `size=50 177`. The control pane p2 (no mirror) got `48 86`. While a mirror is attached, the attach client's size wins.
- `terminal.attach` over plain `hc connect` → error `needs_framed` ("attach needs a framed connection"). Not pursued. Used `hc attach` in a sized pty instead (`sized-attach.py`).
- A viewer attach **does** resize the core terminal, and the pane follows. CONFIRMED: viewer at 87x48 → core `87 48`, ticks `48 87`.
- **When the last viewer detaches, the core goes to hc's headless default 200x120, not the terminal.run size.** CONFIRMED: ticks went to `size=120 200` right after detach. The same thing happened in the 2s gap when the anchor restarted.
- **Anchor viewer mechanism works**: `anchor.py` keeps `hc attach` open in a pty sized to the pane, resizing it on herdr `layout.updated`. CONFIRMED: closing the split → anchor 87x48 → 175x48, and the pane followed the anchor. But 175x48 was the wrong target (the pane was alone at a 177x50 rect). That was the border bug patched afterwards. The patched rule never ran against a live `layout.updated` event, because the anchor was restarted by hand at 177x50.
- Laptop resizes were only simulated (split/close inside herdr). Whether `layout.updated` fires for a real window resize or zoom is a GUESS (untested).
- The pane's inner size isn't in the API (only `rect`). Rule used: inner = rect when the pane is alone in its tab, rect−2 when the tab is split. GUESS (2 data points: 88x50→86x48 split; 177x50→177x50 alone).

## (c) Phone — CONFIRMED by user and recorder (`phone-test-recorder.log`)
- With OSC 7501, the mirror **is listed** on the phone, opens, and shows live ticks. This supports the earlier GUESS that no OSC means not listed.
- **Opening it on the phone resized the real pane to the phone's size**: at 14:35:54 core → `67 48`, and pane ticks → `48 67`. The anchor (177x50) was attached the whole time and did not win.
- Leaving the terminal screen in the app did **not** restore the size. A temporary 177x50 viewer won while attached (14:36:29), then the size reverted to 67x48 when it detached (14:36:35).
- **Fully closing the app restored 177x50** (14:37:22), via the anchor.
- Model that fits all observations (GUESS): the most recently attached viewer that's still connected sets the size. The phone app stays attached while the app is open, even off-screen. The app is not in observe mode.

## Phone docs
No Herdr mobile docs were found (llms.txt index, cli-reference). No documented watch-only mode in the app (GUESS that none exists; docs searched partially).

## Design note for Phase 3
`anchor.py`/`sized-attach.py` detach by typing `\x1c` (ctrl+\). If hc ever passed that byte through, it would reach the real agent via `herdr agent attach`. A daemon should end viewers by terminating the `hc attach` process, never by typing into it.

## Verdict
Partly workable:
- Solved: initial size (a); laptop resizes (b) and the 200x120 fallback, both via an anchor viewer per mirror.
- Not solved: while the phone app is open on that terminal (and until the app is closed), the real agent sees the phone's size. The laptop view of that pane is wrong during that time.

## Options for the phone resize
1. **Accept it** (tmux "latest client" behaviour). Use case: you're away from the laptop while on the phone. Closing the app restores the size. Cheapest; the anchor makes recovery automatic.
2. **Anchor re-asserts** its size (bump the pty size so it becomes "most recent" again). That fights the phone: the phone view would be 177 wide on a 67-col screen and both sides would keep flipping. Not recommended.
3. **Size-decoupling wrapper**: the mirror runs `herdr agent attach` inside an inner pty owned by the wrapper. The wrapper sizes it from herdr layout and ignores the outer core terminal's SIGWINCH. The real pane never changes size; the phone gets a 177-col stream on a 67-col screen, so the rendering may be garbled unless the app scrolls or scales horizontally. Needs a phone check. This makes the anchor unnecessary.
4. **TUI-side observe (new lead, docs only)**: herdr 0.9.5 has `herdr terminal session observe <target> [--cols N] [--rows N]` and `... control <target> [--takeover] [--cols N] [--rows N]` (CONFIRMED in `--help`). The cli-reference says observers have no "input, resize, scroll, or takeover authority". A mirror running `observe` would never resize the real pane, but phone typing would not reach the agent. Whether `control --cols/--rows` pins the size is untested. Worth a short spike before option 3.
5. Ask upstream (herdr-core) for a per-viewer "don't resize" flag, or check whether the app has a watch-only mode. Out of our control.

Recommendation: prototype with **option 1 + anchor** (smallest, already shown to work). Then try option 3 as a follow-up spike if seeing the phone size on the laptop is a real problem.
