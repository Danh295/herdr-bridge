# One bridge per herdr session, started by a herdr plugin

herdr plugins are global, and their `[[startup]]` hooks run once per session server start with that session's `HERDR_SOCKET_PATH`. We run one bridge per session, launched (detached, with a lock in `HERDR_PLUGIN_STATE_DIR` so a live handoff can't start a second) by the plugin's startup hook, rather than a single launchd agent that discovers all sessions. This gives multi-session support for free, ties each bridge's life to the server it mirrors, and is the shape we'd publish. Startup hooks are not supervised, so the bridge owns its own lifecycle and must stop its processes before the server exits. v1 is Python 3 stdlib.

## Considered Options
- One launchd agent for all sessions: runs without herdr, but duplicates session discovery and outlives the servers it mirrors.
