# Decision 0002: Allow Optional Tools Outside the Dependency-Free Core

- **Status:** Accepted for v0.1
- **Date:** 2026-11-25

## Context

Decision 0001 keeps the core dependency-free and defers IDE plugins and other
additions to later evidence-backed decisions. Two tools have since shipped with
demonstrated use in a consuming project:

- the Markdown to Confluence storage renderer, which needs the third-party
  `Markdown` package to parse Markdown; and
- a Rider status-bar plugin that shows the session monitor's state, which needs
  the JetBrains platform SDK and a Gradle build; and
- a Confluence page-tree downloader and a Mermaid diagram exporter, which call
  user-installed commands (the Atlassian CLI `acli` and Mermaid's `mmdc`).

## Decision

Both are allowed as optional tools, isolated from the core:

- The renderer imports `Markdown` only when it runs. The pinned version lives in
  `scripts/requirements-confluence-storage.txt`, installed in an isolated
  environment. Core commands, the export converter, and session support stay on
  the standard library, and renderer tests that need `Markdown` skip without it.
- The plugin lives under `adapters/jetbrains/session-monitor-rider-plugin/` with
  its own build. It consumes only the session monitor's sanitized loopback
  contract (`/api/health`, `/api/state`, `/api/events`, `/api/decision`) and
  never reads transcripts. Project-specific settings, such as start scripts,
  come from the consuming project's configuration, not from the plugin.
- The downloader and exporter look for `acli` or `mmdc` at run time and fail
  with a clear message when it is missing. The kit neither installs these
  commands nor holds credentials or site addresses: `acli` uses the user's own
  sign-in. Tests replace both commands with fakes, so the suites need neither.
- The Miro helper never calls Miro; an agent's Miro connector does the board
  work with the packets it prepares.

## Consequences

- Consumers that do not use these tools need nothing beyond Python 3.9.
- Changing the monitor's loopback contract requires updating and rebuilding the
  plugin; the contract version in each snapshot makes the change visible.
- Further optional tools follow the same rule: isolate the dependency, keep
  project values in the consumer, and record the decision here.
