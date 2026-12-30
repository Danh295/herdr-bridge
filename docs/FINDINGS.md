# Findings log

## 2026-12-06 — Phase 1 (spike wrap-up)
- Laptop: the `bridge-spike` workspace view stayed live while `herdr agent attach` (no `--takeover`) ran from core. (CONFIRMED by user)
- Phone: `spike-mirror` was **not listed anywhere** in the official app, even though it was live and streaming on the Mac (`hc read t8` showed ticks at cols=200 rows=120). Its `hc get` had `status:null`. (CONFIRMED)
  - GUESS: core terminals with no OSC 7501 status don't appear in the app. `spike-osc` did appear, and it had emitted OSC 7501. So every mirror should emit OSC 7501 at startup.
- When the attach client was killed, the real pane went back to its laptop size: ticks went from `cols=200 rows=120` to `cols=177 rows=50` within ~3s. (CONFIRMED) So the resize lasts only while a mirror is attached.
- `hc rm` takes a single terminal. `hc rm a b` fails with "unexpected argument". (CONFIRMED)
- A Claude pane in a named herdr session (here `personal`) has HERDR_SOCKET_PATH set to that session's socket. To reach `default`, set `HERDR_SOCKET_PATH=$HOME/.config/herdr/herdr.sock`. (CONFIRMED)

## 2026-12-06 — Phase 2 (resize spike)
See `docs/resize-spike-results.md`. Short version: terminal.run `size` works initially. When the last viewer detaches, the core terminal falls back to 200x120. An anchor viewer per mirror fixes laptop resizes and the fallback. The phone app resizes the real pane while it's open, and closing the app restores it.

## 2026-12-06 — Design decisions (grilling)
- Vocabulary: see `GLOSSARY.md`. ADRs: 0001 accept phone resize; 0002 one bridge per session via plugin (Python 3 stdlib).
- v1 mirrors **agent panes only**. Mirroring every pane (per-pane shells with a neutral status, or a session mirror running a herdr TUI client) is a follow-up spike, together with `herdr terminal session observe/control`.
- Covers **all running herdr sessions**; mirror labels carry session + pane ids.
- Phone name: `<workspace label>/<agent>`, slugified to hc's name rules, suffix on collision.
- Status: working/blocked/done/idle 1:1, unknown→idle. A mirror is removed only when its pane closes; an agent restarting in the same pane reuses the mirror.
- Killing a mirror from an app never touches the real agent; it becomes a dismissed mirror until the agent next becomes blocked or done.
- Adoption on start: only `source=herdr-tui` terminals; keep live ones whose pane exists (re-anchor), remove finished/orphaned ones, create missing ones.
- Clean server stop: the bridge removes its session's mirrors.
- No input arbitration between phone and laptop.
- Done when: (1) agent panes from all sessions in Inbox with status tracking ≤~2s; (2) phone typing reaches the agent; (3) laptop size right after real resize/zoom/split and after the app fully closes; (4) bridge restart leaves no duplicates/orphans; (5) pane close removes mirror, dismiss holds until blocked/done; (6) killing a mirror never affects the real agent. All tested on throwaway panes with a final phone check.

## 2026-12-06 — Ticket 01 (tracer bridge)
- `session.snapshot` returns panes, agents, workspaces and one layout per tab (all tabs, incl. `zoomed`) in one call. Non-agent panes have `agent: null` (status `unknown`). (CONFIRMED)
- Inner-size rule: split tab → rect−2 both ways now CONFIRMED by the live adapter test (fake agent's `stty size` after a split); alone → rect CONFIRMED. Zoomed panes: still a GUESS (no border assumed).
- Mirror names use `.` instead of `/` (`herdr-setup.claude`): `/` is outside hc's name rules and reads as a `machine/t7` address. (Decision; needs the user's OK.)
- Mirrors are created with `no_parent` + `no_notify` so they never end with, or type notes into, whatever terminal launched the bridge.
- Session label `herdr_session` = session name from the socket path (`default`, `personal`, `work`).

## 2026-12-06 — Spaces spike (ticket 10)
- The apps keep Spaces in the hc document `herdr-app` (`doc.get`/`doc.set`, versioned; each write emits a `doc` event on `hc events`). CONFIRMED.
  Shape: `{"spaces":[{"id":"sp<32hex>","name":…,"folder":<path>,"tabs":[{"id":"tb<32hex>","name":"main","root":{"type":"row","id":<tab id>,"children":[{"type":"block","id":"p<32hex>","content":{"terminal":"t17"}}]}}]}]}`. Blocks reference terminals **by address**.
- Adding an existing terminal to a Space from the phone does **not** reference it: the app creates a new login shell (identity `herdr-mobile`, label `herdr.seen=0`) and runs `hc attach <mirror>` in it. That shell passes the mirror's OSC status through, so it shows in the Inbox as a second entry named `herdr-core`, and it resizes the agent like any viewer. CONFIRMED (t17).
- A Space written by us with a block pointing **directly** at the mirror (`content.terminal = t14`) is listed on the phone, opens, shows live output and takes typing, and creates no extra terminal or Inbox entry. CONFIRMED by user + event log.
- `hc events --doc '*'` heard nothing; plain `hc events` carries doc events.
- Open: whether the app later rewrites or drops blocks pointing at removed addresses; whether it keeps our Space when it writes `herdr-app` itself (writes are read-modify-write by version, so ours must be too).

## 2026-12-06 — Ticket 03 (mirrors follow pane lifecycle)
- herdr socket event envelope: `{"event": "pane_created", "data": {..., "type": "pane_created"}}` (names use underscores; subscriptions use dots). First reply is `{"id":…,"result":{"type":"subscription_started"}}`. CONFIRMED by recording a throwaway workspace.
  - `pane_created`: `data.pane` = `{pane_id, workspace_id, tab_id, terminal_id, agent_status:"unknown", cwd, …}`. No `agent`, no workspace label (re-read a snapshot).
  - `pane_agent_detected`: `data` = `{agent, pane_id, workspace_id}`. Fires once when the agent is first detected/reported, not again for a restart in the same pane.
  - `pane_closed`: `data` = `{pane_id, workspace_id}`.
  - `layout_updated`: `data.layout` = `{workspace_id, tab_id, zoomed, panes:[{pane_id, rect, focused}], splits, area}`. Fires after pane_created and pane_closed too.
  - `workspace_closed`: `data` = `{workspace_id, workspace:{label, pane_count,…}}`. Closing a workspace emits **only** this: no `pane_closed` and no `layout_updated` for its panes, so the adapter remembers pane -> workspace and synthesises PaneClosed. CONFIRMED.
- Valid subscription types (from herdr's error message): workspace.{created,updated,metadata_updated,renamed,moved,reordered,closed,focused}, worktree.*, tab.{created,closed,focused,renamed,moved}, pane.{created,closed,updated,focused,moved,exited,agent_detected,output_matched,agent_status_changed,…}.
- No session-wide event says "agent went back to a shell". Not reproducible on a throwaway pane (`pane release-agent` rejected `--source` in a quick try; Ctrl-C on the fake agent left the reported agent in place). Design: the mirror is kept until the pane closes, so an exit needs no handling here; ticket 05's per-pane `pane.agent_status_changed` subscription (hung on the tracked pane) shows it as idle/unknown. Unconfirmed: whether `pane.exited`/`pane.updated` carry it.
- Bridge model: PanePresent is an idempotent "pane looks like this now"; a tracked pane (`TrackedPane`: pane id, mirror address, name) is dropped only by PaneClosed. Mirror names get `-2`, `-3`, … on collision within 32 chars; a closed pane's name is free again; a kept mirror's name stays taken.
- Mirror removal failing (hc down) is logged and the pane forgotten; a leaked mirror is for adoption (ticket 08) to sweep.

## 2026-12-06 — Naming decisions (user)
- Mirror names are `<session>.<workspace label>.<agent>` (e.g. `personal.herdr-setup.claude`): the session prefix keeps two herdr sessions apart; `.` as separator. hc rejects `/ | : @`, spaces and capitals in names; only `a-z 0-9 - _ .` (CONFIRMED by live `terminal.run` attempts).
- A different agent in a pane replaces the mirror under its new name; hc has no terminal rename (CONFIRMED: no such method in `hc schema`).
- State dir default: `$HERDR_PLUGIN_STATE_DIR`, else `~/.local/state/herdr-bridge` (accepted).
- Spaces the user makes in the app are never touched by the bridge; closing one from the app also ends the shell the app made for it (CONFIRMED: t17 finished when `test-space-2` was deleted).

## 2026-12-06 — Ticket 04 (anchor holds laptop size)
- Inner-size rule CONFIRMED live by the fake agent's own `stty size` (opt-in tests): alone in its tab -> rect; split -> rect-2 per axis (e.g. 91x50 rect -> 89x48).
- Zoom: `herdr pane zoom <pane> --on/--off` DOES fire `layout_updated` (one event each way). CONFIRMED. But the event's `panes[].rect` stay the **unzoomed** rects (91x50 each) and `zoomed:true`; the zoomed pane's real size is the tab `area` minus the border: area 182x50 -> agent sees 180x48. CONFIRMED. `inner_sizes` now handles this (focused pane of a zoomed multi-pane tab = area-2). GUESS: what the other, hidden panes of a zoomed tab get (we keep rect-2); GUESS: a lone pane's zoom is a no-op.
- Split fires `layout_updated` with the new rects. CONFIRMED (also from ticket 03).
- 200x120 fallback re-CONFIRMED live: with no anchor, the fake agent goes to 200 cols x 120 rows when the last viewer detaches; with an anchor it returns to its laptop size.
- Real terminal-window resize: NOT checked (needs the user). GUESS it fires `layout_updated` like split/zoom do. Check with `python3 -m tests.live.manual_resize_check`.
- Anchor = `hc attach <addr>` via `subprocess.Popen` on a pty pair sized with TIOCSWINSZ before start (no fork in a threaded process, no controlling tty needed). Ended with SIGTERM (then SIGKILL after 3s). A watcher thread reports unexpected exits as `AnchorDied` into the bridge's event queue.
- Design: the bridge's `run()` pumps the herdr stream into a queue that also receives AnchorDied; all handling happens on one thread. An anchor dying within 10s of its start 5 times in a row is given up on (e.g. its mirror is gone), so a dead mirror cannot cause a respawn loop. `PanePresent` for a tracked pane also resizes its anchor.

## 2026-12-06 — Ticket 05 (live Inbox status)
- Session-wide `pane.updated` does **not** carry agent status: with a session-wide `pane.updated` subscription and a per-pane `pane.agent_status_changed` subscription side by side on a throwaway pane, four `herdr pane report-agent` flips (working, idle, blocked, unknown) produced four per-pane events and **zero** `pane.updated` events. (CONFIRMED) So the adapter opens one `pane.agent_status_changed` subscription per tracked pane (in `track_pane`, closed in `untrack_pane`) and merges them into `events()`.
- Per-pane event: `{"event": "pane.agent_status_changed", "data": {"agent", "agent_status", "pane_id", "workspace_id"}}` (dots in the event name, unlike the underscored session-wide events). Delivery is within ~10-40 ms of the report; the mirror's `hc get` status followed in 0.06-0.11 s end to end. (CONFIRMED)
- `herdr pane report-agent --state` accepts only idle|working|blocked|unknown. herdr itself turns an unseen working -> idle into `done` (the event says `done`). (CONFIRMED)
- A new per-pane subscription starts silent, so `track_pane` also reads `pane.get` once and emits the current status; the bridge drops it when it equals what the mirror already shows.
- The bridge remembers the status each mirror last announced and pushes only changes. A push to a mirror that is not listening yet (just created) is retried for up to 3 s in `HcConnect.set_status`, then logged (not fatal) and retried by the next change.
- Agent exit (PanePresent with `agent` None) re-announces the kept mirror as idle.

## 2026-12-06 — User checks for tickets 04 + 05
- Window resize: herdr sends **no** event (CONFIRMED by user run + an all-session-events recorder): the tab area went 182→188 columns with no `layout_updated` (the new size only surfaced in the next split's event); a second resize produced nothing either (only focus events). Fallback (user-approved): the herdr adapter re-reads `session.snapshot` layouts every 2 s (`RESYNC_SECONDS`) and emits `PaneResized` only for real changes. Not yet re-checked with a real window resize.
- Splits/unsplits: every one fired `layout_updated` and the anchor + fake agent landed on the exact inner size within 1–2 s (92x48, 45x48, 45x23, 45x11, back to 188x50). CONFIRMED by user run.
- Zoom in the user run fired nothing; the pane was alone in its tab then (lone-pane zoom is a no-op, GUESS). Split-tab zoom fires `layout_updated` (CONFIRMED in ticket 04's live tests).
- Phone: Inbox status followed blocked ("needs you" in the app) → working → done; Mac side each change reached `hc get` in ≤0.15 s. CONFIRMED by user.

## Ticket 07: adoption and clean stop

- Adoption reads `session_mirrors` (labels source=herdr-tui AND herdr_session, re-checked client side) before the listing arrives. Live leftovers are adopted when their pane is announced as an agent pane (kept name, new anchor, current status pushed); finished ones are removed at once; the rest are removed at `ListingComplete`. Several leftovers for one pane: the first is kept, the rest removed.
- With `--workspace`, a leftover whose pane exists in another workspace is left alone (`HerdrPort.pane_elsewhere`, via `pane.get`); clean stop removes only mirrors the bridge tracks. So parallel throwaway bridges in one session never remove each other's live mirrors.
- Control sockets: a mirror removes its own socket when it exits gracefully (SIGTERM); only SIGKILL leaves one. `remove_mirror` unlinks it only if nothing listens (refused connect), and adoption sweeps refused sockets older than 30 s. The path is per (herdr socket, pane), so duplicate mirrors of one pane share it (only the first owns it).
- Clean stop = socket closed, `Bridge.stop()`, SIGTERM/SIGINT (`__main__`). A SIGKILLed bridge leaves mirrors; the next start adopts them. The orphaned `hc attach` anchors end with their pty.

## Ticket 06: core events for dismissed mirrors (CONFIRMED live)
- `events.subscribe` on its own `hc connect` (after `hello`): params `{"labels": {"source": "herdr-tui"}}` (also `terminal`, `children_of`, `docs`). Ack: `{"result":{"channel":null,"seq":N,"terminals":[...snapshot]}}`; then newline-JSON notifications `{"method":"event","params":{"type":...,"terminal":"t110","seq":N,"data":{...}}}`.
- Types seen: `created` (data carries address, name, labels, ...), `foreground`, `finished` (data `{exit_code, finished_ms, reason:"killed", signal:1}`), `removed` (data `{}`). Schema also lists lost, restarted, keep, status, turn, title, labels, size, doc, heartbeat (15s), `missed`.
- `hc kill` emits `finished`; `hc rm` of a finished terminal then emits `removed`. `hc rm` of a live terminal is refused (`kind: live`), so it emits nothing. A bridge-requested removal therefore also produces `finished` and `removed` for its own terminal: the bridge ignores ends of addresses it no longer tracks.
- Not handled: a `missed` notification (subscriber fell behind) is ignored; the subscription is not re-opened if its `hc connect` dies (logged as an error).
- herdr turns a reported working -> idle into `done`, so "idle chatter" in live tests uses working -> unknown.

## 2026-12-06 — User checks for tickets 06 + 07
- Phone kill of a mirror → bridge logged "dismissed", removed the finished terminal; the fake agent kept running at its size; `working` did not revive it; `blocked` revived it (new address, same name), shown on the phone as "needs you". CONFIRMED by user.
- SIGTERM to the bridge → "clean stop done" within ~1 s: mirror and anchor gone, no processes, no control-socket files left. CONFIRMED.

## 2026-12-06 — Ticket 08 (plugin + per-session lock)
Manifest and hook conventions (herdr 0.9.5 docs `plugins.mdx`, `session-state.mdx`; nikok6/herdr-mirror manifest; installed `undo-close`):
- CONFIRMED (docs): manifest is `herdr-plugin.toml` at the plugin root; required top-level `id`, `name`, `version`, `min_herdr_version`; optional `description`, `platforms`. `[[startup]]` takes `command = [argv...]` (no shell). Plugin ids allow letters, digits, `. : _ -`.
- CONFIRMED (docs): runtime commands run with the plugin directory as cwd. So `python3 -m herdr_bridge.launch` imports from the plugin root with no PYTHONPATH. `undo-close` does exactly this (`["python3","-m","herdr_undo_close.cli","record"]`, package dir beside the manifest, no env tricks); herdr-mirror uses relative `./target/release/...` argv, same cwd rule. CONFIRMED (local files).
- CONFIRMED (docs): env injected into hooks: `HERDR_SOCKET_PATH`, `HERDR_BIN_PATH`, `HERDR_ENV=1`, `HERDR_PLUGIN_ID`, `HERDR_PLUGIN_ROOT`, `HERDR_PLUGIN_CONFIG_DIR`, `HERDR_PLUGIN_STATE_DIR` (herdr creates it), `HERDR_PLUGIN_EVENT=startup`.
- CONFIRMED (docs): startup hooks run once per enabled plugin after the session is restored and its socket is ready, started asynchronously; again when a new server takes over in a live handoff; not on client attach, config reload, link or enable. Failure does not stop the server. Plugins are global: every running session runs the hook with its own socket.
- CONFIRMED (docs): a hook is one-shot, "not a supervised daemon"; docs say plugins "must stop detached background processes before their parent command exits", tied to cleanup of obsolete *installed* checkouts. Our detached bridge deliberately outlives the hook (ADR 0002). GUESS: herdr does not kill the hook's process group on exit (we use `start_new_session=True` anyway). RISK for the later install: a GitHub-installed plugin's checkout could be pruned while a bridge still runs from it; a `herdr plugin link`ed local plugin is not managed, so link it (below).
- CONFIRMED (CLI help): `herdr plugin link [--enabled|--disabled] <PATH>` registers a local plugin (PATH = directory with the manifest); it runs no build commands, creates config/state dirs, works with no server running, and refuses ids newer than the binary's version. NOT RUN. Undo with `herdr plugin unlink herdr-bridge`. Link registers globally (all sessions) but startup hooks only fire at the next server start / handoff, so existing servers need a restart.
- Live handoff: CONFIRMED (docs) the new server reruns startup hooks and transfers panes; "subscription streams, client sockets ... may be interrupted". GUESS (unverified, no real server restarted): the socket path stays the same and the old bridge's event stream closes, so the old bridge runs its clean stop (removes mirrors, ~1 s) while the new hook is already starting a new bridge. Hence the lock retry: the new bridge retries for up to 10 s (`LOCK_RETRY_SECONDS`) before concluding "another bridge holds the lock" (CONFIRMED live: `test_a_second_hook_waits_out_a_bridge_that_is_stopping`). The new bridge then adopts nothing from the old one's clean stop (it removed its mirrors), it just creates them afresh; after a SIGKILL it adopts (CONFIRMED live).
- Not checked: the plugin's real behaviour under a herdr-run hook (needs the user's go-ahead to link and restart).

Design as built:
- `herdr-plugin.toml` (id `herdr-bridge`, `min_herdr_version = "0.7.0"` like undo-close; startup argv `python3 -m herdr_bridge.launch`). No `[[build]]`, no actions.
- `herdr_bridge/launch.py` (hook entry): session from `HERDR_SOCKET_PATH` via `session_name`, ensures the state dir, spawns `python3 -m herdr_bridge --socket P --log <state>/<session>.log` (+ any extra args, for `--workspace`), detached (`start_new_session`, stdin /dev/null, stdout+stderr appended to the log), prints one line, exits 0.
- Lock in the bridge process (`__main__`): `fcntl.flock(LOCK_EX|LOCK_NB)` on `<state>/<session>.lock` for its whole life, before touching herdr or hc; pid written into it. Held after retries -> logs "another bridge holds the lock", exit 0. The OS drops it on any exit including SIGKILL (CONFIRMED live), so no explicit release is needed on clean stop. Deviation from the recommendation: none, except a bridge started with `--workspace W` locks `<session>.<W>.lock`, so throwaway runs neither block nor are blocked by the real bridge (otherwise a test run in a session with a real bridge would exit).
- Session names that aren't plain (socket path used as identity) are made file-safe with a hash.
- Logs say why a pane is/isn't mirrored: created ("mirror ..."), adopted, failed ("could not create mirror"), replaced, removed (all existed); added "not mirrored: plain shell, no agent detected" and "not mirrored: its mirror was dismissed". Not added: "out of scope (other workspace)": `--workspace` filtering happens in the herdr adapter (not mine to edit), so those panes never reach the bridge; the startup line "limited to workspace X" is the only trace. Real (unfiltered) bridges have no such panes.
- Other sessions' panes: each bridge only lists and labels its own session's panes (`herdr_session` label, also re-checked in `session_mirrors`), so no cross-session mirrors. CONFIRMED by existing tests; two real sessions not yet run together (needs the go-ahead).
- Live suite: the plain `test_inner_size_in_a_split_tab_matches_what_the_agent_sees` failed here (38x64 vs 79x66) while another agent's live run was using the same session; unrelated to this ticket's files, see report.

## 2026-12-06 — Ticket 11 (one Space per workspace)
- hc document API (CONFIRMED via `hc schema` and live): `doc.get {name}` -> `{value, version}` (version 0 and value null when never written); `doc.set {name, value, version}` -> `{version}`, writes only if `version` is still current. A stale version fails with JSON-RPC error `data.kind == "conflict"` (code -32000); `HcConnect.doc_set` maps it to `DocConflict`. Null deletes the value but keeps the version; values are capped at 1 MiB. Every successful set bumps the version by at least 1.
- Real `workspace_renamed` payload (CONFIRMED by renaming a throwaway workspace): `{"event": "workspace_renamed", "data": {"label": "test-bridge-rec2", "type": "workspace_renamed", "workspace_id": "wKE"}}`. Subscription type `workspace.renamed`. A rename emitted only this event (no `workspace.updated` or `metadata_updated` in the 4 s window). The adapter turns it into `WorkspaceRenamed(workspace_id, label)`.
- Snapshot panes carry `cwd`; `AgentPane` got a defaulted `cwd` field (small extension of `ports.py`) for the Space's `folder`.
- Design: `herdr_bridge/spaces.py` holds the pure logic (`desired_spaces`, `merge_spaces`) and `SpaceSync` (read-modify-write, bounded retry, state file). `Bridge._sync_spaces()` recomputes the desired Spaces from the tracked mirrors and is called after each create/remove point (`_pane_present` creation, `_pane_closed`, `_adopt`, `_mirror_ended`, `_listing_complete`, `_clean_stop`; revive goes through `_pane_present`) and on `WorkspaceRenamed`. It writes nothing when the merged doc equals what was read, so status changes cost no doc writes.
- Nothing is pruned until `ListingComplete` (so a restart does not flicker Spaces away); then bridge Spaces matching no tracked mirror are removed. Doc failures are logged and never stop mirroring; after 5 conflicts in a row the update is logged and dropped (the next event retries).
- Tests never use the real state dir: `tests/__init__.py` points `HERDR_PLUGIN_STATE_DIR` at a throwaway directory unless a test sets its own.
- Decisions (defaults; the user can override):
  - Ids: `sp`/`tb`/`p` + first 32 hex of `sha256("herdr-bridge\0<session>\0<workspace id>[\0tab|\0block\0<pane id>]")`; the tab's root row id equals the tab id (the observed shape). Ownership = ids in `<state dir>/spaces-<session>.json` plus the ids of the Spaces being written. A Space with any other id is never changed or removed.
  - A bridge limited with `--workspace` keeps `spaces-<session>.<workspace id>.json`, so parallel throwaway bridges never sweep each other's Spaces. An unscoped bridge in the same session has its own file.
  - Space name = workspace label, plus ` (<session>)` in a non-default session. Folder = cwd of the first tracked pane of the workspace, else the home directory. One tab `main` with one block per mirror, in tracking order.
  - An owned Space is updated in place (name, folder, its own tab); extra keys and extra tabs the app added to it are kept. If the doc has an unexpected shape the bridge leaves it alone and logs.
  - Clean stop removes the bridge Spaces; SIGKILL leaves them, and the next start sweeps them (only if the state file survived).
- Live (CONFIRMED, opt-in `tests/live/test_spaces_live.py`): the doc round trip with a stale version raising `DocConflict`; a bridge on a throwaway workspace creates its Space with a block `content.terminal == <mirror address>`, a workspace rename renames the Space in place, clean stop and pane close remove it; every non-`test-*` Space and every other top-level key was byte-identical before and after (the user's doc was `{"spaces": []}` during the run; a backup of it was saved first).
- Known, not caused by this ticket: `tests.live.test_adapters.test_inner_size_in_a_split_tab_matches_what_the_agent_sees` fails here also on unmodified master (inner size 38x64 vs the agent's 79x66, observed today from a non-default session); unchanged by this work.
- Phone check (user): not done; each throwaway workspace should show as a Space holding its agent, opening and typing work, no duplicate Inbox entries.

## 2026-12-06 — Merge of 08 + 11; split-tab live test
- `test_inner_size_in_a_split_tab_matches_what_the_agent_sees` now fails (also on cfde6b2, before 08/11): after `herdr pane split` on a throwaway workspace, herdr's layout says the agent pane is 40x66 (inner 38x64), but the fake agent's own `stty size` stays 79x66 for 10+ s, before and after the split. So herdr 0.9.5 did not resize that pane's pty at all. GUESS: herdr now resizes a pane's pty only while some client shows its workspace (nobody views the throwaway one). Ticket 04's anchors still follow the layout; check on a viewed workspace in ticket 09.
- Review fixes after the merge: a tracked pane re-announced with a new label/workspace/cwd resyncs its Space; an existing Space's `folder` is kept (set only at creation); an unknown `herdr-app` shape is warned about once; scoped lock/state files use `@` (`<session>@<workspace>.lock`, `spaces-<session>@<ws>.json`).
- Not done (nits): Space syncs are not coalesced (N panes at start = N doc writes); a user's edits inside the bridge's own `main` tab are overwritten on the next sync.

## 2026-12-07 — Ticket 11 phone check; plugin linked
- Phone (user): "test-phone-spaces (personal)" listed with its agent, opens, typing works, one Inbox entry. CONFIRMED. Bridge clean stop then removed the Space (doc back to `{"spaces": []}`) and the mirror.
- Anchor followed 79x66 -> 188x50 at a time the throwaway workspace was presumably shown on the laptop: fits the GUESS that herdr resizes a pane's pty only while its workspace is viewed.
- `herdr plugin link <repo>` CONFIRMED: registers `herdr-bridge` enabled, creates `~/.local/state/herdr/plugins/herdr-bridge/` (herdr's plugin state dir, shared by all sessions), runs no hook. Restart options: `herdr server stop` ends all panes; live handoff exists only as `herdr update --handoff`.
- Real bridges: instead of restarting servers, the user ran the hook command (`python3 -m herdr_bridge.launch` with HERDR_SOCKET_PATH + HERDR_PLUGIN_STATE_DIR) for default, personal, work. Result CONFIRMED: one bridge per session, per-session `.log`/`.lock`/`spaces-<session>.json` in herdr's plugin state dir; mirrors 5/10/1 = agent panes 5/10/1, no duplicates, no errors; 9 Spaces. Two bridges writing `herdr-app` at once hit one DocConflict, retried fine.
- Not yet seen: the hook firing on a real server start/handoff (it will at the next one).
- Observation: some default-session Spaces are named `formal-request-bot (-)` / `interactive-directory (!)`; GUESS these are the workspace labels as herdr reports them (check whether herdr adds the marker; if it changes with state, Space names would churn).

## 2026-12-07 — Ticket 09 (end-to-end + phone checklist): v1 done
- Script `python3 -m tests.live.e2e_v1 run [--keep] | phone [--answers yyyy] | cleanup`, against the plugin-launched bridges, one `test-e2e-*` workspace per session; results appended to `~/.local/state/herdr-bridge/e2e/results.log`.
- Mac side, all PASS (CONFIRMED): (1) mirror in all 3 sessions 0.21 s after report, status changes 0.10-0.11 s; (3) mirror held at the exact inner size after start/split/zoom on/zoom off (~0.25 s); (4) SIGKILL of the personal bridge + hook relaunch: one bridge, 11/11 live mirrors adopted at the same addresses, mirrored panes == agent panes, no duplicates/finished leftovers/duplicate Spaces; (5) pane close removes mirror + Space block, dismissal holds through working, blocked revives (new address); (6) after `hc kill` of a mirror the pane exists and the fake agent keeps ticking.
- This run the fake agent's own pty DID follow split/zoom (92x48, back to 188x50) on an unviewed throwaway workspace, unlike the earlier split-tab test failure: the "only resized while viewed" GUESS is not confirmed.
- Phone (user, all yes): Inbox lists the 3 agents with status; typing reaches the agent; after fully closing the app the Mac-side sizes were right (177x50, 190x50); closing a mirror from the app dismissed it and changed nothing else.
- The app offers **Stop** and **Close terminal** (no "kill"). **Stop** = hc `terminal.interrupt` ("press the stop key: esc if it reports status, else ctrl+c"); the mirror passes it through, so it reaches the **real agent**: the fake agent got `^C` and exited (CONFIRMED by its pane output, last tick 12 s before the close). For a real agent that means Stop interrupts it (its turn), by design of the app; the user saw no immediate effect on the phone. **Close terminal** ends the mirror -> dismissed (CONFIRMED). Decision for the user: keep Stop passing through (phone can stop an agent) or swallow it in the mirror.
- Review fixes to the e2e script: workspaces are tracked the moment they exist; cleanup also closes stray `test-e2e-*` workspaces and keeps unclosed ones in its state; each check runs guarded (an error is a FAIL, the report is always written); restart check compares only panes mirrored before the kill; bridge pid read without taking the lock. Re-run after the fixes: all PASS. The fake agent's pty this time stayed 38x64 after the split (it followed in the previous run): herdr's pty resizing for unviewed workspaces is inconsistent; recorded as INFO only.
- Decision (user, 2026-12-07): **Stop** in the app keeps passing through to the real agent (interrupts it; useful from the phone). The mirror does not swallow the stop key. Only **Close terminal** (ending the mirror) is covered by "never affects the real agent".

Decision (user, 2026-12-07): the anchor give-up rule stays: after 5 quick deaths in a row (each
within 10 s of starting) the bridge stops respawning that anchor. `CLAUDE.md` now describes the v1
code, tests and plugin; `GLOSSARY.md` gained **Status socket**, **Space** and **Block**.

## 2026-12-10: Spaces keep the panes' arrangement
- Bug (user): two stacked panes beside a tall one showed as three side by side. Cause: `desired_spaces` put every block in one flat row and the panes' rects from herdr were dropped.
- The app nests `{"type": "row"|"column", "id": "s<32hex>", "children": [...]}` and sizes children with `"size": {"weight": <relative>}`. CONFIRMED in the `herdr-app` doc (a Space arranged in the app).
- Fix: each pane's rect (`Place`) is turned into nested rows/columns by straight cuts; moves arrive as `LayoutChanged`. herdr tabs stand side by side in the Space's one tab. The TUI wins: rearranging a bridge Space in the app is undone on the next sync.

## 2026-12-11: Slow clean stop (v0.1.1)
- Symptom (personal.log 2026-12-10): clean stop of 11 mirrors took 11.5 s, longer than a new bridge's 10 s lock wait, so a replacement bridge could give up and leave the session with none.
- The ticket's lead (`unlink_if_unowned(wait=1.0)` in `remove_mirror`) was wrong: timed per step, unlink took 0.000 s and `terminal.kill` took 1.01-1.02 s. CONFIRMED.
- hc kills a plain program in ~20 ms; `hc kill` is "hangup, then escalate", with SIGKILL after ~1 s. CONFIRMED.
- Cause: on SIGHUP, the real `herdr agent attach` writes output and cannot exit while nobody reads its pty (still alive after 4 s; with its output read it exits in 0.07 s, with the master closed in 0.01 s). CONFIRMED. The mirror's `_reap` hung it up and then waited up to 2 s without reading, so hc SIGKILLed every mirror at 1 s, and the mirror never removed its own control socket (the bridge's unlink did).
- Fix: `_reap` closes the pty master before waiting, and waits at most 0.5 s. Real attach: kill 1.02 s -> 0.05-0.09 s; 6 mirrors stopped in 0.49 s (was 6.19 s), sockets removed by the mirrors themselves. Pane closes and dismissals got the same second back.
- A bridge now writes `<session>.stopping` (its pid) as its clean stop begins; `acquire_lock` keeps waiting for as long as the holder's pid is in it, and gives up after 10 s only against a holder that isn't stopping. The lock file stays a bare pid (restart instructions and tests read it). A v0.1.0 bridge does not write the marker.
- Live-suite noise, the same on unmodified HEAD (CONFIRMED by side-by-side runs): (1) the `herdr-app` guard fails because the app rewrites the bridge's Space weights as float32 (`0.87` -> `0.8700000047683716`) and the next bridge sync writes `0.87` back; nothing is rewritten while idle. (2) The real plugin bridge mirrors every throwaway pane too, and `herdr agent attach` allows one client per pane, so adoption/dismissal tests lose that race sometimes (2-3 of 9 runs on both trees). One dismissal failure, traced: the test bridge (same session label) adopted the real bridge's mirror of the throwaway pane, whose status socket is in the real state dir, so `set_status` blocked the test bridge for its 3 s retry and the kill was handled after the test's 5 s wait.

## 2026-12-12: Spike: can a plain shell pane be mirrored? (herdr 0.9.5)
- `herdr agent attach <pane>` on a plain shell pane fails at once with `agent_not_found` (exit 1). Targeting the pane's `terminal_id` fails the same way. CONFIRMED.
- ~~herdr has no other attach~~ Wrong: `herdr terminal attach <terminal_id>` exists but is not listed in `herdr --help` (found via herdr issue #5408); see the next-but-one section.
- `herdr pane report-agent` can make a shell pane an agent, and then attach works: the real plugin bridge mirrored a throwaway shell pane reported as `shell` within 4 s. CONFIRMED. But herdr drops a report whose agent has no detection manifest: `shell` and `terminal` were gone within 0.3 s (once after ~6 s, which ended the bridge's mirror and counted as a dismissal), while `claude` held for the full 25 s (`fallback_reason: default_known_agent_idle_fallback`). CONFIRMED. Reporting shells as a known agent would show the wrong agent in the TUI and app.
- Custom manifests: herdr loads manifests from `~/.local/state/herdr/agent-detection/remote/`, and the binary contains "skipping unknown remote manifest agent". GUESS: only agents compiled into herdr are accepted, so a plugin can't add a `shell` agent. Not tested.
- Still open: a mirror that doesn't attach. It would poll `herdr pane read --source visible --ansi` and type with `pane send-text`/`send-keys`. That would be lossy (a polled snapshot, cursor unknown) and is not tried. Or ask herdr upstream for a pane attach.

## 2026-12-12: Spike: a shareable wrapper for shell panes
- Idea: the pane runs a small wrapper that starts the shell in its own pty, passes it through to the pane, and also streams it to clients on a unix socket; a mirror would be such a client (like Termius over SSH: a live byte stream, not snapshots). Tried on throwaway panes via `herdr pane run <pane> "exec python3 share.py <sock>"`; herdr's `[terminal]` setting (the program new panes run) was not touched.
- Works (CONFIRMED): output reaches a client in 12-25 ms, a 2000-line burst in ~20 ms; client typing reaches the shell; the shell survives a client leaving.
- Late join: a raw stream has no current screen. A size toggle (with a pause between) makes the shell redraw its prompt for a new client, but a client joining while vim was open got nothing. A real screen model (as in tmux) would fix this.
- Blocker (CONFIRMED): herdr detects agents from the pane's foreground process. In a wrapped pane that is the wrapper (`pane process-info` shows Python), so a `claude` started inside it was not detected, while the same process in a plain pane was. Wrapping every pane would hide agents started later in it from herdr (no status, no mirror). Any wrapper has this problem, tmux included. GUESS: the wrapper could watch its inner foreground process and `pane report-agent` on its behalf, but status then depends on herdr applying its screen rules to a reported agent; untested.


## 2026-12-14: Shell panes (design spike + phone check)
- `herdr agent attach` refuses a pane with no agent (`agent_not_found`); `herdr terminal attach <terminal_id>` attaches to it (typing and output work) and stays attached when an agent is reported in the pane. CONFIRMED.
- herdr allows one attached client per pane terminal: a second `terminal attach` fails with `already has an attached client; retry with --takeover`. CONFIRMED.
- An unanchored attach sets the pane to 200x120, so shell mirrors need anchors too. CONFIRMED (`stty size` 120 200).
- OSC 7501: a terminal can gain a status in place, but no 7501 payload clears it (empty, none, clear, end, unknown, ... all ignored). hc 0.1.23 still has no terminal rename. CONFIRMED.
- Phone (user): a status-less mirror is listed in its Space, opens and takes typing, with no Inbox entry; gaining `blocked/claude` in place adds an Inbox entry. The Inbox list labels an entry with its Space's name (else the terminal's cwd folder); the hc name shows only once opened. CONFIRMED.
- A printf of OSC 7501 inside the herdr pane does not reach the mirror's hc status (herdr does not pass it through). CONFIRMED.
- Decisions: `.scratch/terminal-panes/brief.md` (local), summarised in GLOSSARY (**Shell pane**).

## 2026-12-14: `herdr terminal attach` mirrors plain shell panes
- `herdr terminal attach [--takeover] <terminal_id>` (the pane's `terminal_id` from `pane get`) attaches to any pane's live stream; it is not listed in `herdr --help`. On a throwaway plain shell pane (herdr 0.9.5), all CONFIRMED:
  - it attaches with no agent on the pane, and output arrives in ~30 ms;
  - typing through it reaches the shell;
  - a client attaching while vim is open gets the full current screen (herdr redraws for it);
  - detaching leaves the pane running at its own size (188x50);
  - agent detection is untouched: `claude` started in that pane was detected.
- So shell mirrors can work like agent mirrors, with no wrapper and no herdr change. This supersedes the polled-mirror and wrapper ideas above.
- Follow-up checks (2026-12-16, herdr 0.9.5, throwaway panes), all CONFIRMED:
  - **Resize:** the attach sizes the pane to the client, and follows it (100x30, then 70x20). After the client detaches the pane returns to its own size (188x50). Same as `agent attach`, so ADR 0001 and anchors apply unchanged.
  - **One client:** a second attach fails with "terminal ... already has an attached client; retry with --takeover". `--takeover` (must come after the id) ends the old client ("terminal attach taken over") and the new one gets the stream. `agent attach` and `terminal attach` share this slot: a terminal attach failed while the plugin bridge's mirror held the pane via `agent attach`. So the real bridge vs test bridge race applies to shell panes too.
  - **terminal_id is stable** across split, zoom on/off, workspace rename and moving the pane to another tab (the pane id was kept too).
  - **Pane close** ends the attach within 0.1 s ("terminal attach ended: terminal ... not found"), as with `agent attach`.
- Not testable without restarting a server: whether `terminal_id` survives a server restart or handoff.

## 2026-12-14: Size follows focus; arrangements independent (ADR 0003)
- The desktop app (Herdr.app, `herdr-core connect` child) attaches every mirror in its Spaces, so all mirrors were held at app pane sizes (e.g. 104x13 in a 121x22 TUI pane): the "lifted" panes. CONFIRMED (`hc get`, `herdr-app ls`). `hc get`'s `identity` is the terminal type fixed at start, not the last viewer.
- hc `size` events carry no viewer identity, and an older viewer that resizes takes the size back (not only the latest attach). CONFIRMED with two `hc attach` viewers.
- `hc attach --observe` exists (watch only, never resize), but it's the viewer's choice; the apps don't use it. CONFIRMED (`hc attach --help`, `herdr-core connect` args).
- `lsappinfo front` / `find bundleid=dev.herdr.app` work from a detached process. CONFIRMED.
- TUI clients show only in the process list (`herdr`, `herdr --session X`, `herdr session attach X`; they connect via `herdr-client.sock`). GUESS that this covers every way of attaching.
- herdr `session.snapshot` layouts include `splits` (binary, `direction` right|down, `ratio`, `rect`). `pane.resize {pane_id, direction, amount}` moves that pane's edge on `direction` by |amount| of the owning split's ratio; the sign is ignored; ratios clamp at 0.1/0.9. CONFIRMED on throwaway tabs (nested too).
- Live test `tests/live/test_focus_live.py`: its body passed (TUI size held against a desktop-sized viewer, app focus follows it, a later viewer standing in for the phone is followed and released), but the run FAILED its cleanup guard: the user's running personal bridge (old code, covers every workspace) also saw the throwaway pane, failed to mirror it (`name_taken`), and its follow-up sync rewrote its own personal Spaces in `herdr-app` (version 1177), re-arranging them from the TUI as old bridges do on every sync. Live tests in a session with a running bridge make that bridge write the doc: ask first, or run them where no bridge runs.
- Review findings, fixed in code with unit/program tests (CONFIRMED in tests only, not live): with focus detection the anchors are off (an anchor resizing on every TUI layout change took hc's size back from the app); after a bridge Space write while the app runs, mirrors get a 4 s grace so the app's re-layout isn't taken for the phone; whether the app runs is read before the first sync, so a bridge start doesn't overwrite its arrangements.
- Second review (two-axis), fixed with unit tests (not live): Herdr.app launching while the TUI is in front was taken for the phone and shrank the TUI's agents (no app size known yet, and the bridge notices the launch up to 2.5 s late). Now the launch opens an 8 s grace on every mirror and a grace forgives a "phone" seen in the 4 s before it. A phone attaching while the app was in front overwrote the app's only known size, so once it left, the app's own size looked like the phone; mirrors now remember the app's last 4 sizes. GUESS that 8 s covers the real app's launch: the user checks it.
- Not yet checked: the real phone and the real desktop app (user). Untested GUESSes: the 1 s focus settle hides alt-tab flicker; the app re-lays out a changed Space within 4 s.

## 2026-12-24: The bridge and the desktop app fought over the app's own terminals
- Symptom: panes missing from a Space in the app, and stacked TUI panes shown side by side.
- The app gives a pane to every live terminal labelled `herdr.space`/`herdr.tab` (block id `adopt:p:<terminal>`), halving the last pane to make room. The bridge removed every terminal block that wasn't its mirror, so each sync cost a halving: weights reached 1e-15. CONFIRMED (weights in the live doc halved between two readings; two doc versions per bridge write).
- The app's other block ids are `p` + 32 hex, like the bridge's, so ids can't tell them apart. CONFIRMED. The bridge now records the blocks it made in `spaces-<session>.json`.
- With the app open, mirrors were appended to the root one by one, so a bridge restart flattened every Space to a row. CONFIRMED (test, and the 2026-12-17 restart log). They now go where the TUI has them unless the app's arrangement differs.

### The app resizes late when its window is covered
- Symptom: after a bridge restart, three TUI panes stayed about 30 columns wide (the app's sizes) until Herdr.app had been in front once.
- With its window covered by the terminal, Herdr.app attached and resized nothing in the 22 s watched, for a pane added to the Space it was showing. In front, it follows within about a second. CONFIRMED (throwaway workspace).
- GUESS: it catches up when uncovered, past every grace window, and the mirrors took that for the phone. Fixed by expecting the app's next size however late (ADR 0003).
- `hc schema` has nothing that names or lists a terminal's viewers. CONFIRMED (0.1.23).

## 2026-12-25: Phone check of size follows focus
- Real phone through iPhone Mirroring, on a throwaway agent with the TUI in front: opening it took the agent from 180x50 to 67x64, then 67x48 (both followed); closing the app from the App Switcher gave it 180x50 back at once. CONFIRMED.
- Going back to the Inbox (30 s) or to the Home Screen (50 s) did not give the size back: the app stays attached. CONFIRMED.
- Not checked: the on-screen keyboard, which mirroring doesn't show. A stand-in viewer changing size while open is followed. CONFIRMED.
- Codex review: every Space write gave all mirrors a 4 s grace, so an agent starting in any workspace could take a just-opened phone (or one whose keyboard opened then) for the app. That grace is gone; only mirrors whose own block changed expect the app. CONFIRMED (unit tests).
- Known, not fixed, already so in v0.1.1: a mirror dragged to a second tab of its Space in the app is added to the main tab again, and its copy stays in the second tab after the pane closes. CONFIRMED (reproduced with fakes; whether the app offers that drag is not checked).

## 2026-12-28: Terminal panes ticket 01, every mirror attaches by terminal
- A real `herdr api snapshot` (herdr 0.9.5, 16 panes) gives every pane a top-level `terminal_id` string `term_<hex>`. CONFIRMED. The bridge reads it from each snapshot and keeps it in memory only, to recreate a dismissed mirror; it is never saved (it changes on server restart).
- Live, on a throwaway agent pane, a `terminal attach` mirror streams, takes typing, follows Inbox status and resizes the agent; after the fake agent exits it keeps streaming the shell. CONFIRMED (tests/live/test_mirror_live.py, 5/5).
- Only `--workspace` bridges pass `--takeover`. The real plugin bridges (still v0.2.0, mirror version 2) also mirror throwaway panes, and a test bridge now replaces those mirrors as older ones. The launch adoption test had passed only by adopting the real bridge's mirror; it now waits for its own. CONFIRMED.
- Live failures that are the same on the commit before this work (CONFIRMED by a side-by-side run): `test_focus_live` (calls `ManualFocus.start` with too many arguments) and the known flaky split-anchor test. Adoption/clean-stop live tests still lose the attach race now and then.
- Review worry: replacing a mirror (the v2 -> v3 upgrade) creates the new one right after removing the old, without `--takeover`, so herdr might still hold the pane's attach slot and the new mirror would exit and be dismissed. Not reproduced: remove then create at once on a throwaway pane, 5/5 new mirrors stayed live (`remove_mirror` waits up to 1 s for the old mirror's control socket, which seems long enough). If upgraded mirrors ever go missing, look here first.

## 2026-12-28: Terminal panes ticket 02, shell panes show in their Space
- Live, a throwaway workspace with one agent pane and a shell pane split to its right: both get mirrors, the shell's is named `<session>.<workspace>.shell`, its hc `status` stays null (also after the status report `track_pane` sends and layout re-reads), and the Space's root is a row of [agent, shell] as in the TUI. CONFIRMED (tests/live/test_spaces_live.py).
- Open, for ticket 03: when an agent starts in a mirrored shell pane, the bridge still replaces the shell mirror (its app differs), and the new mirror exited by itself (exit code 1) within ~250 ms in 3/3 live runs (test bridge, `--takeover`), so it was dismissed until blocked or done. The real v0.2.0 bridge did not attach (its create failed on a name clash). Ticket 03 keeps one mirror across shell and agent, which removes this replacement; if a replace-then-attach stays for a different agent taking a pane over, look here first.
- An adopted leftover whose pane is now a shell gets no status push (the bridge doesn't know the app it was made for), so a mirror left by a crashed bridge while its agent ran keeps its last Inbox status. Rare (needs a crash and the agent exiting before the restart); ticket 03's territory.
- `test_closing_the_pane_removes_the_block_and_the_empty_space` (live) fails now and then on the commit before this work too (1 of 3 runs on 26d2883). Not caused by shell mirrors.
- Not checked: what the app's **Stop** sends on a mirror with no app (decision D wants ctrl+c through to the shell; the mirror passes any input through, but which key the app sends without an app is unknown). For the ticket 07 phone/app checklist.
- A dismissed mirror made for a shell pane waits for a bridge restart: a blocked/done report alone doesn't revive it (no agent known to revive it as). An agent starting in the pane bringing it back is ticket 05.

## 2026-12-29: Terminal panes ticket 03, one mirror across shell -> agent -> shell
- herdr's per-pane `pane.agent_status_changed` event names the agent (`data.agent`); the adapter used to drop it. `StatusChanged` now carries it, so an agent starting in a pane whose agent-detected event already fired is still noticed, with its name. CONFIRMED live: reporting `codex` on a pane that had been `claude` reached the bridge only this way and replaced the mirror.
- hc's `terminal.list` gives each mirror's current `status` as `{"app", "state"}` (null for a shell mirror). CONFIRMED (read-only listing). A restarted bridge uses it to know whether a kept leftover announces an agent: a mirror whose pane is now a shell is pushed idle; one that never had a status stays out of the Inbox. No label records the agent.
- Live (tests/live/test_shell_agent_live.py, 5/5 each): reporting an agent on a mirrored throwaway shell pane gives the same mirror (same address, `.shell` name) that agent's status in 0.31-0.33 s; a different agent taking an agent pane over ends with a live mirror named and announced for it, still live 3 s later.
- Why ticket 02's replacement mirror exited by itself (code 1, ~250 ms): the mirror program forked `herdr terminal attach` on a fresh pty and sized it only after setting up signals and binding its control socket. herdr's attach exits at once with `terminal reported a zero-sized grid` if it reads its terminal before that. CONFIRMED live: with the control-socket bind slowed by 50 ms, 300 ms or 1 s the attach exited 1 with that error every time; with no delay it stayed. Fixed: the mirror chooses the size before forking and sizes the pty in the child before the attach runs (live: 0.3 s and 1 s delays then stay attached).
- Why ticket 01's remove-then-create passed and ticket 02's did not: GUESS, load. In ticket 02's run the real plugin bridge (then working) made its own mirror for the same pane at the same moment, so two mirror programs and two bridges' Space writes competed for the CPU, and the window is only tens of ms. The race for herdr's one attach slot is not the cause: `terminal attach --takeover` kept the slot against `agent attach` in both orders and with 1 s, 0.1 s and no gap (6/6; the loser exits 1 with "taken over" or "already has an attached client"). CONFIRMED. Not reproduced before the fix in 8 runs today (5 alone, 3 beside a v0.2.0 bridge scoped to the throwaway workspace).
- Seen on the way, not changed: the real `default` session bridge (pid started 2026-12-28 00:32) fails every hc call with `BrokenPipeError` (its `hc connect` child is gone), so it currently makes no mirrors. A bridge restart would fix it; left alone (real bridges are not touched from tickets).
- Test-only: a test bridge in the same session as a real one lists the real bridge's mirrors of the throwaway panes as leftovers (same `herdr_session` label) and replaces the older-version ones.
- Review: only the per-pane event stream names a pane's agent to the bridge; the one-off status read when a pane is tracked does not (it can land after a newer stream event, and a stale agent name would replace a mirror). A revived mirror is made for the agent its blocked/done status names. Known, not fixed (older than this ticket): if a replacement's create fails, the pane's status subscription is already closed, so it stays unmirrored until a bridge restart.

## 2026-12-29: Terminal panes ticket 05, a dismissed shell mirror returns when an agent starts
- Supersedes ticket 02's "a dismissed shell mirror waits for a bridge restart": it now returns when an agent starts in its pane (agent-detected or a status naming an agent), made and named for that agent, with the pane's current terminal. A dismissed agent mirror also returns for a different agent, or for any agent once its own has left. Live: back 0.31-0.32 s after the report (tests/live/test_shell_agent_live.py, 5/5).
- When an agent leaves a pane (`pane release-agent`), herdr's last `pane.agent_status_changed` still names it, with status `unknown`; `pane get` then says agent null, status unknown. CONFIRMED (4/4 probes on a throwaway pane). So the bridge takes status `unknown` as "no agent runs", whatever agent the event names.
- A late `pane_agent_detected` can be read against a snapshot taken after the agent left: the translator keeps the event's agent, so it arrives as that agent with status `unknown`. CONFIRMED (bridge log, 1 in 6 runs, ~0.8 s after the report): it brought a closed mirror back before the fix. Status `unknown` now never brings a mirror back. The same stale event on a live shell mirror gave it that agent's status (idle), listing a plain shell in the Inbox; fixed in ticket 08 (status `unknown` never gains a mirror an agent, nor replaces it for another).
- `herdr pane release-agent` wants the pane id before its options (`release-agent <PANE> --source S --agent A`), unlike its usage line; with the id last it fails with "unknown option". CONFIRMED (herdr 0.9.5).
- Known risk, GUESS: if herdr's detection of a running agent ever reports `unknown` briefly, a mirror closed from the app comes back on that agent's next status. Not seen.
