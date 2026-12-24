# Mirror every pane with `herdr terminal attach`

Every mirror, for an agent pane or a shell pane, runs `herdr terminal attach <terminal_id>`. It attaches to any pane's live stream with or without an agent, redraws the full screen for a late joiner, leaves herdr's agent detection alone, and stays attached while the pane switches between shell and agent, so one mirror serves a pane for its whole life (CONFIRMED, docs/FINDINGS.md 2026-12-14 and 2026-12-16). `herdr agent attach`, used before, refuses a pane with no agent. The catch: `terminal attach` is not listed in `herdr --help`, so a herdr update could change or drop it.

## Considered Options
- Keep `agent attach` for agent panes, `terminal attach` only for shells: two mechanisms, and a mirror would still have to be swapped when an agent exits. Rejected.
- A polled mirror (`pane read --ansi` + `send-text`): lossy snapshots, cursor unknown. Rejected.
- A wrapper that shares the pane's pty: streams well, but hides agents started inside it from herdr's detection. Rejected.
- Ask herdr upstream for a pane attach: not needed, `terminal attach` already is one.
