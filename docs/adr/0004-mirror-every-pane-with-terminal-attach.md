# Mirror every pane with `herdr terminal attach`

Decided 2026-12-17. Built 2026-12-28: every mirror runs `herdr terminal attach` (mirror version 3), and shell panes are mirrored with no Inbox status (Space only). Built 2026-12-29: an agent starting in a mirrored shell pane gives its mirror a status in place (same address and name); a different agent later still replaces it. Every mirror, for an agent pane or a shell pane, runs `herdr terminal attach <terminal_id>`. It attaches to any pane's live stream with or without an agent, redraws the full screen for a late joiner, leaves herdr's agent detection alone, and stays attached while the pane switches between shell and agent, so one mirror can serve a pane while it switches (unless a different agent takes the pane over, which replaces the mirror) (CONFIRMED, docs/FINDINGS.md 2026-12-14 and 2026-12-16). `herdr agent attach`, used so far, refuses a pane with no agent. The catch: `terminal attach` is not listed in `herdr --help`, so a herdr update could change or drop it.

Known costs:
- herdr allows one attached client per pane, shared by both attach commands. A `--takeover` by anyone else (a test bridge, a hand-run attach) ends the bridge's mirror, and the bridge counts any unasked end as a dismissal. Only `--workspace` (test) bridges pass `--takeover`.
- An Inbox status can't be cleared in place, so after its agent exits a mirror stays in the Inbox as idle.
- Not checked: whether a pane's `terminal_id` survives a herdr server restart or handoff (needs a real restart).

## Considered Options
- Keep `agent attach` for agent panes, `terminal attach` only for shells: two mechanisms, and a mirror would still have to be swapped when an agent exits. Rejected.
- A polled mirror (`pane read --ansi` + `send-text`): lossy snapshots, cursor unknown. Rejected.
- A wrapper that shares the pane's pty: streams well, but hides agents started inside it from herdr's detection. Rejected.
- Ask herdr upstream for a pane attach: not needed, `terminal attach` already is one.
