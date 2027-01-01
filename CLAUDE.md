# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is
A bridge that makes agents running in the herdr TUI visible and drivable from the official Herdr
mobile/desktop apps, which only talk to herdr-core (`hc`). Status: v0.3.0 (shell panes,
herdr tabs as app tabs, survives a herdr-core restart) released and installed from GitHub
(`herdr plugin install`), a bridge running in each session. Read `GLOSSARY.md` (vocabulary), `docs/adr/` (decisions)
before working. `docs/FINDINGS.md` (spike results, design decisions, per-ticket findings) is a long
dated log: search it for the area you are changing. Local, untracked notes (not in the public
repo): the current work's brief and tickets in `.scratch/terminal-panes/` (ticket 07 holds the
release checklist), the original brief in `.scratch/original-brief.md`.

## Architecture (decided, see ADRs)
- One **bridge** per herdr session, started detached by a herdr plugin `[[startup]]` hook, bound to
  that session's `HERDR_SOCKET_PATH`; Python 3 stdlib only (ADR 0002).
- Per pane, **agent pane** or **shell pane**: one **mirror** (hc terminal running `herdr terminal
  attach <terminal_id>`). An agent pane's mirror announces its **Inbox status** via OSC 7501; one
  made for a shell pane announces none, so it is listed in its Space and not in the Inbox. One
  mirror per pane across shell -> agent -> shell: the pane's first agent gains a status on it in
  place, it stays (idle) after the agent exits, and only a different agent replaces it. Only without
  laptop focus detection (not macOS) also one **anchor** (an `hc attach` viewer in a pty sized to
  the pane's inner size, resized on herdr `layout.updated`).
- The mirror program chooses the agent's size: the TUI pane's while anything but Herdr.app is in
  front, the desktop app's while it is, and an unexplained size (the phone) while it's there. The
  bridge tells it the TUI size and the focus over the control socket (ADR 0003, superseding the
  desktop part of ADR 0001).
- While Herdr.app runs, bridge Spaces keep the app's arrangement; a TUI opened then takes the
  app's split ratios (`arrange.py`); on app quit the TUI's arrangement is written back.
- Bridge logic talks to the world only through a herdr port and a core port.
- One app **Space** per herdr workspace, with an **app tab** per herdr tab (its id follows its herdr
  tab), kept in the hc doc `herdr-app` by read-modify-write; the bridge only changes Spaces it
  owns, and in them never the user's own tabs or blocks.

## Code map
- `herdr-plugin.toml`: plugin manifest; its `[[startup]]` hook runs `python3 -m herdr_bridge.launch`,
  which spawns `python3 -m herdr_bridge` detached. The bridge holds `<state>/<session>.lock` (flock)
  for its whole life and logs to `<state>/<session>.log`.
- `herdr_bridge/`: `bridge.py` (logic), `ports.py` (port interfaces + events), `herdr_adapter.py` /
  `core_adapter.py` (real ports), `mirror.py` (the mirror program), `anchor.py`, `control.py`
  (per-mirror status/view socket), `focus.py` (frontmost app, app running, TUI clients),
  `arrange.py` (app proportions -> herdr splits), `spaces.py`, `naming.py`, `launch.py`.
- State dir: `$HERDR_PLUGIN_STATE_DIR` (`~/.local/state/herdr/plugins/herdr-bridge` under the plugin),
  else `~/.local/state/herdr-bridge`.

## Running and testing
- Unit tests (fakes, no herdr needed): `python3 -m unittest discover -s tests -t .`; GitHub runs
  them on every push, on macOS and Linux (`.github/workflows/tests.yml`).
- Live tests (throwaway `test-*` workspaces only): `HERDR_BRIDGE_LIVE_TESTS=1 python3 -m unittest
  discover -s tests -t .`. Known flaky: `test_inner_size_in_a_split_tab_matches_what_the_agent_sees`
  (herdr doesn't always resize an unviewed workspace's pty).
- End-to-end (shell panes): `python3 -m tests.live.e2e_panes run | server-restart | tabs | cleanup`. It
  starts a throwaway herdr session `test-ep-*` with its own herdr-core; a `python3` shim on that
  server's PATH points the installed plugin's startup hook at this checkout.
- Does the app match herdr? `python3 -m tests.live.compare` (read-only, on the real sessions): every
  workspace's tabs and panes, and whether each bridge runs. Run it before a release, after an
  upgrade, and first when something looks wrong in the app.
- v1 end-to-end + phone checklist: `python3 -m tests.live.e2e_v1 run | phone | cleanup` (SIGKILLs
  and relaunches one real bridge: ask first).
- Never run the bridge by hand without `--workspace <test workspace>` unless the user says so: the
  plugin's bridges already cover every pane, and a second unscoped one would resize real agents.
- Ask before linking/unlinking the plugin or restarting herdr servers (`herdr server stop` ends all
  panes). Kill a stray bridge by PID (its process shows as `Python`). A test that needs a server
  restart starts its own session: `herdr --session test-<id> server`.
- Live tests can use a throwaway herdr-core: set `HC_SESSION=test-<id>` (stop it with
  `HC_SESSION=test-<id> hc server stop`).
- `lsappinfo` answers for the macOS login session its caller belongs to. A herdr server that outlives
  a logout stays in the old session, with every shell and bridge under it: `lsappinfo front` is NULL
  there for good, so there is no laptop focus. Say which focus a size test ran with.

## Hard-won facts (CONFIRMED in docs/resize-spike-results.md)
- hc terminals without an OSC 7501 status are not in the phone's Inbox; one that a Space block points at is still listed in that Space (phone-checked 2026-12-14).
- When the last viewer detaches, an hc terminal falls back to 200x120, not its `terminal.run` size.
- `hc connect` is newline-delimited JSON-RPC; `terminal.attach` needs framed mode, so use `hc attach`
  in a pty instead.
- `hc rm` takes one terminal per call.
- This repo is often worked on from a pane in a non-default herdr session: target a session with
  `HERDR_SOCKET_PATH=~/.config/herdr[/sessions/<name>]/herdr.sock`.
- End viewers by terminating the `hc attach` process, never by typing ctrl+\ into it.

## Safety rules when testing
- Only touch throwaway workspaces/panes you created. Never attach to, send keys to, resize, kill or
  close the user's real agents.
- `hc kill`/`hc rm` only on terminals named `spike-*`/`test-*` or labelled `source=herdr-tui` that you created.
- Phone-side behaviour must be checked by the user; never guess it.
- The user's real Spaces live in the hc doc `herdr-app`: only read-modify-write it at the read
  version, and leave every Space the bridge didn't create untouched.

## Spike tools (local branch `prototype/resize-spike`, throwaway, not pushed)
The resize spike's scripts live only on that branch (`git show prototype/resize-spike:spike/<file>`):
`hcrpc.py` (one hc JSON-RPC call), `herdr-events.py` (print herdr events), `sized-attach.py`,
`anchor.py`, `fake-agent.sh` (prints its `stty size`), `mirror-wrapper.sh`, and the phone-test log.

## Agent skills

### Issue tracker
Issues and specs are local, untracked markdown files under `.scratch/<feature>/` (gitignored). See `docs/agents/issue-tracker.md`.

### Triage labels
Default vocabulary: needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix. See `docs/agents/triage-labels.md`.

### Domain docs
Single-context: root `GLOSSARY.md` + `docs/adr/`. See `docs/agents/domain.md`.
