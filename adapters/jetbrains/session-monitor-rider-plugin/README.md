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

- discovers the newest `server-*.json` or legacy `server.json` across its state
  roots (see below)
- verifies `/api/health` and the saved instance token before trusting a port
- reads only the sanitized `/api/state` response
- sends bounded decision mutations only through `/api/decision`
- opens the existing loopback dashboard for detailed controls
- never reads rollout files, prompts, responses, commands, or paths

## Project Settings

The plugin holds no project-specific paths. It reads the optional
`.engineering-support-kit/session-monitor.json` in the project Rider has open.
That is the same file the session monitor uses as its project config (see the
kit's `docs/integration.md`), so the plugin and the monitor share one
`state_root`. The monitor ignores the plugin-only `monitor_scripts` key. A
project that keeps its monitor config elsewhere can use a file with just these
two keys:

```json
{
  "state_root": "~/.engineering-session-monitor",
  "monitor_scripts": [
    "/usr/local/bin/session-monitor",
    "tools/session_monitor.sh"
  ]
}
```

- `state_root` should match the monitor's own `state_root` setting. It may use
  `~/` or `${HOME}`; a relative path resolves against the settings file's
  folder, as it does for the monitor.
- `monitor_scripts` lists candidates for the **Start monitor** action, in order.
  Each entry is absolute, `~/`-relative, or relative to the project root. The
  first existing file wins; executable files run directly and anything else
  runs through `bash`, always with `start --no-open`.

State roots are searched in this order: `SESSION_MONITOR_STATE_ROOT` (which
replaces the rest when set), the project's `state_root`,
`~/.engineering-session-monitor` (the example config's root), then
`~/.codex/session-monitor` (the monitor's built-in fallback).
`SESSION_MONITOR_COMMAND` overrides `monitor_scripts` for starting the monitor.
