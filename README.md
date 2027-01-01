# herdr-bridge

A [herdr](https://herdr.dev) plugin that makes the agents running in your herdr TUI show up in the
official Herdr mobile and desktop apps, so you can see and drive them from your phone.

The apps only talk to herdr-core (`hc`), not to the TUI. herdr-bridge fills the gap: for every pane
in the TUI it keeps a **mirror**, an `hc` terminal attached to that pane. An agent's mirror reports
the agent's status, so it shows up in the app's Inbox with the right status (working / blocked /
done / idle). Every mirror is listed in its workspace's Space, and opening it gives you the live
pane, where you can type.

Unofficial community plugin, not affiliated with the herdr project.

## What it does

- One bridge per herdr session, started by the plugin's startup hook. It covers every workspace in
  that session, and runs only while the session's server does.
- A mirror per pane, agent or shell. An agent pane's (any pane herdr detects or registers as an
  agent) is named `<session>.<workspace>.<agent>`; a shell pane's `<session>.<workspace>.shell`.
  A mirror made for a shell pane announces no status, so it is listed in its Space but not in the
  Inbox. (A pane whose agent exits keeps that agent's mirror, shown as idle.)
  Mirrors follow the panes: a new pane gets a mirror, and closing a pane removes its mirror.
- Live Inbox status: the mirror re-announces the agent's status whenever herdr reports a change.
- The agent's size follows the laptop screen in front: the TUI pane's size, or, while the Herdr
  desktop app is the frontmost app, the app's pane size. While the phone has a mirror open, the
  agent takes the phone's size; it goes back when the phone closes it. (macOS; elsewhere the
  bridge holds the TUI pane's size with an attached viewer, and any app open on a mirror resizes
  the agent while it is.)
- TUI and desktop app keep their own pane arrangements while both are open. Opening the app shows
  the TUI's arrangement; opening the TUI while the app runs gives its splits the app's proportions
  (only proportions: a split the app arranges along the other axis is left alone).
- One app Space per herdr workspace (also one with only shell panes), named after the workspace,
  with one tab per herdr tab, named and ordered as in herdr, each holding that tab's mirrors
  arranged as in the TUI. Spaces you made yourself are never changed; nor are tabs you add to a
  bridge Space, or blocks you add to its tabs. A mirror you drag into a tab of your own stays
  there (and only there) until its pane closes; dragged into another herdr tab's tab, it goes
  back to its own.
- In the app, **Close terminal** on a mirror only dismisses it: the real agent keeps running, and the
  mirror comes back the next time that agent is blocked or done, or when another agent starts in
  the pane (a shell's, when an agent starts in it, or when the bridge restarts). **Stop** sends the agent's stop key (Esc or Ctrl+C), which reaches the real agent and
  interrupts it. On a shell's mirror it sends Ctrl+C.
- If herdr-core restarts (an update or a crash), the bridge carries on by itself: it keeps its
  mirrors and picks them up again within a few seconds.

## Requirements

- herdr 0.7.5 or newer (tested on 0.9.5), on macOS or Linux
- herdr-core (`hc`) on your `PATH` or at `~/.local/bin/hc`, paired with the Herdr app
- `python3` 3.9 or newer (standard library only, nothing to install)

## Install

```sh
herdr plugin install Danh295/herdr-bridge
```

Startup hooks run when a herdr server starts, so the bridge starts with each session's next server
start (or live handoff, e.g. `herdr update --handoff`). Already-running sessions don't get a bridge
until then.

For local development, link a checkout instead: `herdr plugin link /path/to/herdr-bridge`.

## Upgrading to 0.3.0

0.3.0 mirrors shell panes too: every pane now shows in its workspace's Space, not only agents. A
shell's mirror stays out of the Inbox until an agent starts in it. Mirrors now attach with `herdr
terminal attach`, so the first start of 0.3.0 replaces every mirror once: phone or desktop views
open on a mirror close then, and reopen from the Space.

A workspace with several herdr tabs now shows as several tabs in its Space; before, all its panes
stood side by side in one tab `main`. The first tab keeps that tab's place (and the blocks you
added there). Going back to 0.2.0 after this: a workspace with one herdr tab is fine, but in one
with several, every mirror goes into the first tab again and the other tabs keep their copies,
so close those tabs in the app.

## Update and uninstall

```sh
herdr plugin update herdr-bridge
herdr plugin uninstall herdr-bridge
```

A running bridge keeps its current version until its herdr server restarts: herdr keeps the old
install's files while anything still uses them. To stop a bridge now, send it SIGTERM (its pid is in
the lock file below). It removes its mirrors and Spaces on the way out.

## Logs and state

Everything lives in the plugin state dir, `~/.local/state/herdr/plugins/herdr-bridge/`:

- `<session>.log`: what the bridge did, including why each pane was or wasn't mirrored
- `<session>.lock`: held by the running bridge (one per session), with its pid inside
- `<session>.stopping`: written by a bridge as it stops, so a new bridge waits for it instead of
  giving up
- `spaces-<session>.json`: the Space, tab and block ids the bridge made, and which herdr tab
  keeps each Space's first tab id
- `mirrors/`: one small control socket per mirror

## Known limits

- macOS: if you log out and back in while a herdr server keeps running, its bridge can no longer tell
  which app is in front, and panes take their size from whatever has them open. Restarting that herdr
  server from a terminal opened after the login fixes it (this closes its panes).

## Development

Python 3 standard library only. Bridge logic talks to herdr and herdr-core through two ports, so most
of it is tested against fakes:

```sh
python3 -m unittest discover -s tests -t .                            # unit tests
HERDR_BRIDGE_LIVE_TESTS=1 python3 -m unittest discover -s tests -t .  # plus live tests
python3 -m tests.live.e2e_panes run                                  # end-to-end, shell panes
python3 -m tests.live.e2e_panes server-restart                       # herdr server stop + start
python3 -m tests.live.compare                                        # do your apps match herdr? (read-only)
```

`e2e_panes` starts its own throwaway herdr session and herdr-core, so it never touches your real
ones. It needs the plugin installed or linked: the throwaway server's startup hook is what starts
the bridge (pointed at your checkout). (The older `e2e_v1` checks the v1 agent features against your running bridges and restarts
one of them.)

Live tests create and remove their own `test-*` workspaces and terminals in your running herdr
sessions, and never touch anything else. To run a bridge by hand on one workspace only:
`python3 -m herdr_bridge --socket <herdr socket> --workspace <workspace id>`.

Design notes: [`GLOSSARY.md`](GLOSSARY.md), [`docs/adr/`](docs/adr), and
[`docs/FINDINGS.md`](docs/FINDINGS.md).

## License

[MIT](LICENSE)
