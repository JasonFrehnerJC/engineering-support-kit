# Portable Session Support

This dependency-free package provides sanitized local monitoring and reporting
for Codex, Claude Code, Gemini CLI, and Junie sessions.

## Commands

```bash
python3 session_support/session-support \
  --project-config session_support/project.example.json \
  monitor status

python3 session_support/session-support --agent claude history
python3 session_support/session-support --agent gemini monitor status
python3 session_support/session-support --agent junie report
python3 session_support/session-support report
python3 session_support/session-support split
python3 session_support/session-support monitor start
```

Generate sanitized reports for one session, the latest 30, or all discovered
sessions:

```bash
python3 session_support/session-support report --scope current --format markdown --output current.md
python3 session_support/session-support report --scope last-30 --format markdown --output recent.md
python3 session_support/session-support report --scope all --format json --output all.json
python3 session_support/session-support report --scope current --format markdown --include-content --output reports/
python3 session_support/session-support report --scope last-30 --format markdown --per-session --output reports/
```

`--per-session` writes the normal aggregate Markdown report plus one Markdown
report for each session selected by the scope. It requires an output directory
and is intentionally unavailable for JSON, where the aggregate document already
contains structured per-session records. Per-session Markdown includes token
composition, tool-first compliance, category costs, turn trends, highest-cost
turns, and timing/cache problem areas. Prompts and responses remain excluded
unless `--include-content` is explicitly requested.

Every report, in JSON or Markdown, ends with a usage-by-session-type section
(`usage_by_session_type` in JSON): sessions, turns, and input, cached, output,
and reasoning tokens for primary sessions, delegated (sub-agent) sessions, and
unknown/legacy sessions, plus a combined total. The headline token total and the
session table cover primary sessions only; delegated work appears in this section
and in the combined row. Forked delegated sessions repeat their parent's turns, so
a turn that carries a turn id and repeats an earlier turn with the same prompt and
response is counted once, and the section says how many were excluded. Turns
without ids (Claude, Gemini, and Junie sources) are never treated as duplicates.
Scope decides which delegated sessions count: `current` and `last-30` include the
delegated sessions whose parent is in scope, and `all` includes every delegated and
unknown-type session. A source with no token telemetry shows `unavailable`. Claude sub-agent files end
without an end-of-turn marker, so their usage (and that of any other turn still
open) is counted from the file's assistant messages and called out in a note; it
is in this section but not in the headline total or the session table.

The dashboard offers the same three Markdown downloads. It also shows average
cache ratio, helper invocation details, category token cost, highest-cost turn
diagnostics, and Codex duration/TTFT when source timestamps are available.

`--include-content` and the dashboard's matching checkbox are explicit
sensitive-data opt-ins. They add prompts, responses, commands, and paths plus a
warning header. Review these reports before sharing or committing them.

Current-session filenames contain the session ID and start timestamp. Multi-
session filenames contain the scope and generation timestamp. Sensitive report
filenames also end in `-sensitive.md` so they cannot silently replace a
sanitized report generated for the same session.

Dashboard diagnostics are interactive: select a sanitized turn to inspect its
metrics, select a category-cost row to list its contributing turns, and hover a
chart point or bar for its underlying values. Selecting any turn opens the same
detail panel; prompts, responses, commands, and paths appear there only while
the sensitive-content checkbox is enabled.

Turn details always list sanitized tool names and counts. Enabling sensitive
content additionally shows each tool call's captured arguments; those arguments
may contain source, paths, identifiers, or secrets and require the same review
as prompts and responses.

Copy `project.example.json` into the consuming repository, then configure its
agent roots, category rules, helper prefixes, warning thresholds, local state
root, labels, and continuation defaults. Paths may use `${HOME}` and paths
relative to the project-config file. `category_config` is one of those relative
paths, so copy `categories.example.json` alongside the config (or point
`category_config` at your own rules); omit it to use the kit's example rules.

Warning severity uses semantic owner, deliverable/task, and branch/worktree
evidence. Turn count, context use, and helper coverage remain informational;
category and phase accumulation remain advisory. Category rules may enable
bounded inheritance for short unmatched follow-ups so terse continuation turns
retain the preceding workflow category.

Category rules may also list `split_helper_candidates`: project helper scripts
to suggest when a split is recommended. Each rule gives a `script`, the
`keywords` that trigger it, a `reason`, and optionally the
`artifact_suffixes` it accepts. The kit ships no helper rules of its own.

Set `"match_user_message_first": true` in the category rules to classify each
turn from the user's request alone first. The agent's final message is
consulted only when the request matches no rule and short-follow-up
inheritance does not apply. This keeps long agent summaries, which tend to mention docs,
review, or findings, from deciding the category. The setting is off by default.

The project label is optional. When omitted, the monitor derives the current
Git repository name. For selected and recent sessions, source metadata takes
precedence so the dashboard can identify sessions from different repositories
without exposing absolute paths.

## Retrospective

`session_retrospective.py` compares two consecutive windows of primary
(non-subagent) sessions: sessions, turns, median length, long and mixed
sessions, split warnings, helper coverage, tokens per turn, token
concentration, and 40+ turn decision coverage. It reads the same project
config and session sources as the monitor, and its output excludes prompts,
responses, commands, and paths.

```bash
python3 session_support/session_retrospective.py --window 30
python3 session_support/session_retrospective.py --days 7 --format json --output week.json
python3 session_support/session_retrospective.py --current-week --agent claude
```

`--window N` compares the latest N sessions with the N before them; `--days N`
compares the latest N calendar days with the preceding N (in local time, with
`--end-at` to fix the end); `--since` and `--current-week` start the latest
window at a date. `--agent` defaults to the config's `default_agent`. When
source history begins after the requested comparison start, the report marks
the comparison incomplete instead of presenting partial deltas. Token totals
are usage telemetry, not cost.

## Contracts

- live snapshot: version 4
- aggregate support report: version 1
- adapters: `codex`, `claude`, `gemini`, `junie`
- Gemini telemetry: tokens, cache, thought/reasoning tokens, and tool calls;
  context-window size and child agents are unavailable
- Junie telemetry: completed/active tasks, terminal/tool activity, helpers, and
  model usage; reasoning tokens, context-window size, and child agents are
  unavailable
- unavailable telemetry: `null` plus a `false` source capability
- local server: loopback-only HTTP and server-sent events

The live snapshot, history, and default report contracts exclude prompts,
responses, commands, environment values, and session paths. History is a
sanitized metric summary, not a transcript export. Content appears only through
the explicit opt-ins above (`--include-content`, the dashboard checkbox, and
the `/api/content` endpoint behind it).

The local state root is not sanitized: saved parser state includes each turn's
raw tool-call arguments, which can contain commands, paths, and secrets. Keep
it local and private. It is disposable, so delete it rather than share it.

### Local Server Rules

The server binds to `127.0.0.1` and rejects requests a browser could forge from
another site:

- every request must carry a loopback `Host` (`127.0.0.1`, `localhost`, or
  `[::1]` with the server's port), which blocks DNS rebinding;
- a POST must send `Content-Type: application/json` with a JSON object body of
  at most 1 MB, and any `Origin` header must be the server's own origin;
- failures return a JSON `{"error": ...}` body with a 4xx or 5xx status.

A host dashboard supplied through `SESSION_MONITOR_DASHBOARD` is served from the
same origin, so it meets these rules by posting JSON with `fetch`. Session ids
and labels come from transcript files: render them with escaping or
`textContent`, and never interpolate them into inline event-handler source.

## Module Layout

- `session_monitor.py`: the entry point, monitor state and controls, the
  loopback HTTP server, and the CLI. It re-exports the public names below, so
  existing `import session_monitor` consumers keep working.
- `session_sources.py`: transcript readers for each agent and the incremental
  parser.
- `session_analytics.py`: phases, token use, warnings, thresholds, and
  decisions.
- `session_reports.py`: number, table, and status formatting for reports.
- `session_workflow_support.py`: shared classification plus the portable
  split-report API (`parse_rollout`, `SessionSummary`, `render_split_report`).

## Install And Update

Pin an exact support-kit revision or copy this directory with
`provenance.json`. Review configuration locally before running it. Updates
replace package-owned files only; project configuration and local state remain
consumer-owned.

Run tests:

```bash
python3 -m unittest discover -s session_support/tests -p 'test_*.py'
```

Rollback by restoring the prior pinned revision or prior provenance-recorded
copy. Local state is disposable and may be removed independently; see the
sensitivity note under Contracts.

Host launchers can pass their own project config and set
`SESSION_MONITOR_DASHBOARD` to a local HTML file. The monitor keeps its
loopback health and decision endpoints available to that dashboard. The
`decision` command accepts `continue`, `split`, or `clear`. Recording a
decision requires a bounded reason and writes only to the configured local
monitor state. Hosts can disable recording in their project config.
