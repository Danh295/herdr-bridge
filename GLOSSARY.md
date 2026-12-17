# herdr-bridge

Makes agents running in the herdr TUI visible and usable from the official Herdr mobile and desktop apps, which only talk to herdr-core.

## Language

**Agent pane**:
A herdr TUI pane that herdr reports as running an agent (detected or registered). A pane turns from shell pane to agent pane and back as agents start and exit; its mirror stays, unless a different agent takes the pane over.
_Avoid_: agent terminal, session

**Shell pane**:
A herdr TUI pane with no agent, whatever runs in it (a shell, vim, a dev server).
_Avoid_: terminal pane, plain pane

**Mirror**:
The herdr-core terminal that stands in for one TUI pane, agent pane or shell pane, so the apps can see and drive it.
_Avoid_: proxy, clone, core pane

**Status socket**:
The per-mirror Unix socket the bridge writes to so the mirror announces a new Inbox status.
_Avoid_: control channel, mirror socket

**Viewer**:
Anything attached to a mirror: the phone app, the desktop app, or the anchor.
_Avoid_: client, watcher

**Anchor**:
The viewer the bridge keeps attached to a mirror to hold the pane's laptop size.
_Avoid_: pin, keeper

**Bridge**:
The long-running process that keeps mirrors in step with TUI panes across herdr sessions.
_Avoid_: daemon, relay, sync

**Inbox status**:
The agent state a mirror announces to the apps; only mirrors with one are listed in the Inbox. A shell pane's mirror has none until an agent runs in its pane.
_Avoid_: OSC state, badge

**Dismissed mirror**:
A mirror that ended without the bridge asking, usually closed from an app; the pane itself keeps running. It stays gone until its pane's agent next becomes blocked or done, or, for a shell pane, until an agent starts in it.
_Avoid_: hidden, muted

**Adoption**:
A starting bridge taking ownership of mirrors left by an earlier bridge for panes that still exist.
_Avoid_: reattach, recovery

**Space**:
An app-side group of terminals; the bridge keeps one per herdr workspace, holding that workspace's mirrors arranged as in the TUI.
_Avoid_: workspace (on the app side), folder

**Block**:
One terminal slot inside a Space's tab; a bridge Space has one block per mirror.
_Avoid_: tile, cell
