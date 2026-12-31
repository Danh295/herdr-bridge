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
The per-mirror Unix socket the bridge writes to so the mirror announces a new Inbox status; it also carries the TUI pane's size and the laptop focus.
_Avoid_: control channel, mirror socket

**Viewer**:
Anything attached to a mirror: the phone app, the desktop app, or (without laptop focus detection) the anchor.
_Avoid_: client, watcher

**Anchor**:
The viewer the bridge keeps attached to a mirror to hold the pane's laptop size; used only where there is no laptop focus detection (ADR 0003).
_Avoid_: pin, keeper

**Laptop focus**:
Which laptop screen is in front: the TUI (anything but Herdr.app frontmost) or the desktop app. The agent's size follows it.
_Avoid_: active viewer, winner

**Size policy**:
The mirror's rule for the agent's size: the TUI pane's, the desktop app's while it is in front, or the phone's while it is viewing.
_Avoid_: resize logic

**Phone (inferred)**:
A size change the mirror can't explain as the TUI's, a known desktop-app size or headless; hc doesn't say which viewer sized a terminal, so the phone is a guess.
_Avoid_: mobile viewer

**Grace**:
A few seconds in which a mirror takes size changes to be the desktop app's, not the phone's: after a mirror starts, the app launches, or the bridge changes a Space.
_Avoid_: debounce, cooldown

**App proportions**:
The split ratios of a bridge Space in the desktop app, given to the TUI's splits when a TUI opens while the app runs.
_Avoid_: app layout (the app's structure is not copied)

**Bridge**:
The long-running process that keeps mirrors in step with TUI panes; one per herdr session, started by the plugin (ADR 0002).
_Avoid_: daemon, relay, sync

**Inbox status**:
The agent state a mirror announces to the apps; only mirrors with one are listed in the Inbox. A shell pane's mirror has none until an agent runs in its pane.
_Avoid_: OSC state, badge

**Dismissed mirror**:
A mirror that ended without the bridge asking, usually closed from an app; the pane itself keeps running. It stays gone until its pane's agent next becomes blocked or done, another agent starts in the pane (any agent, for a shell pane or once its agent exited), or the bridge restarts. It comes back named and announced for the agent running then.
_Avoid_: hidden, muted

**Adoption**:
A starting bridge taking ownership of mirrors left by an earlier bridge for panes that still exist. A running bridge does the same with its own mirrors when herdr-core comes back after a restart.
_Avoid_: reattach, recovery

**Space**:
An app-side group of terminals; the bridge keeps one per herdr workspace, with an app tab per herdr tab, holding that workspace's mirrors arranged as in the TUI.
_Avoid_: workspace (on the app side), folder

**App tab**:
A tab inside a Space; a bridge Space has one per herdr tab that has a mirror, named and ordered as in herdr. Its id follows its herdr tab for that tab's whole life.
_Avoid_: page, herdr tab (that is the TUI's)

**Block**:
One terminal slot inside an app tab; a bridge Space has one block per mirror, in its herdr tab's app tab.
_Avoid_: tile, cell
