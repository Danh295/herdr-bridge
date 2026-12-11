# herdr-bridge

A [herdr](https://herdr.dev) plugin that makes the agents running in your herdr TUI show up in the
official Herdr mobile and desktop apps, so you can see and drive them from your phone.

The apps only talk to herdr-core (`hc`), not to the TUI. herdr-bridge fills the gap: for every agent
pane in the TUI it keeps a **mirror**, an `hc` terminal attached to that pane that reports the agent's
status. The mirror shows up in the app's Inbox with the right status (working / blocked / done / idle),
and opening it gives you the live pane, where you can type.

Unofficial community plugin, not affiliated with the herdr project.

## What it does

- One bridge per herdr session, started by the plugin's startup hook. It covers every workspace in
  that session, and runs only while the session's server does.
- A mirror per agent pane (any pane herdr detects or registers as an agent; plain shells are skipped),
  named `<session>.<workspace>.<agent>`. Mirrors follow the panes: a new agent gets a mirror, and
  closing a pane removes its mirror.
- Live Inbox status: the mirror re-announces the agent's status whenever herdr reports a change.
- Keeps the laptop size: an attached viewer holds the mirror at the pane's real size, so the agent
  doesn't get resized to herdr-core's 200x120 default. While the app has a mirror open, the agent
  takes the phone's size; it goes back to the laptop size when the app closes.
- One app Space per herdr workspace, named after the workspace, holding that workspace's mirrors.
  Spaces you made yourself are never changed.
- In the app, **Close terminal** on a mirror only dismisses it: the real agent keeps running, and the
  mirror comes back the next time that agent is blocked or done. **Stop** sends the agent's stop key
  (Esc or Ctrl+C), which reaches the real agent and interrupts it.

## Requirements

- herdr 0.7.0 or newer (tested on 0.9.5), on macOS or Linux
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
- `spaces-<session>.json`: the Space ids the bridge owns
- `mirrors/`: one small control socket per mirror

## Development

Python 3 standard library only. Bridge logic talks to herdr and herdr-core through two ports, so most
of it is tested against fakes:

```sh
python3 -m unittest discover -s tests -t .                            # unit tests
HERDR_BRIDGE_LIVE_TESTS=1 python3 -m unittest discover -s tests -t .  # plus live tests
python3 -m tests.live.e2e_v1 run                                     # end-to-end + phone checklist
```

Live tests create and remove their own `test-*` workspaces and terminals in your running herdr
sessions, and never touch anything else. To run a bridge by hand on one workspace only:
`python3 -m herdr_bridge --socket <herdr socket> --workspace <workspace id>`.

Design notes: [`GLOSSARY.md`](GLOSSARY.md), [`docs/adr/`](docs/adr), and
[`docs/FINDINGS.md`](docs/FINDINGS.md).

## License

[MIT](LICENSE)
