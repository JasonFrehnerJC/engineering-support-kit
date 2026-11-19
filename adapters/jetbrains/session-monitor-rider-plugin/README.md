# Engineering Session Monitor Rider Plugin

This private/local Rider plugin keeps the current session visible in the IDE
status bar while preserving the monitor service as the only owner of session
parsing and state.

The widget shows completed turns, context usage, current phase, and warning
severity. Its popup can start or reconnect the monitor, open the localhost
dashboard, refresh state, and record or clear bounded split/continue decisions.

## Build

The build targets an explicit local Rider installation and requires its bundled
Java runtime:

```bash
export JAVA_HOME="/path/to/Rider.app/Contents/jbr/Contents/Home"
./gradlew -PriderPath="/path/to/Rider.app" buildPlugin
```

The installable archive is written under `build/distributions/`. Install it
through Rider's `Settings > Plugins > Install Plugin from Disk` action.

## Runtime Contract

- discovers the newest `server-*.json` or legacy `server.json` under
  `${SESSION_MONITOR_STATE_ROOT:-~/.codex/session-monitor}`
- verifies `/api/health` and the saved instance token before trusting a port
- reads only the sanitized `/api/state` response
- sends bounded decision mutations only through `/api/decision`
- opens the existing loopback dashboard for detailed controls
- never reads rollout files, prompts, responses, commands, or paths

Set `SESSION_MONITOR_COMMAND` when `codex-monitor` is not installed at
`/opt/homebrew/bin/codex-monitor` and the current project does not contain
`Assets/JF/Tools~/ai/session_monitor.sh` (or the older
`Assets/JF/Tools/ai/session_monitor.sh`).
