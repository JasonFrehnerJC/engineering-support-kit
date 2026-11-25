# Changelog

## 0.1.0-dev

- Hardened the session monitor's loopback server: requests must carry a
  loopback `Host`, POSTs must be same-origin `application/json` JSON objects,
  and malformed bodies return 400 instead of dropping the connection.
- Fixed a dashboard XSS where a crafted session id could run script via an
  inline click handler.
- Rejected skill names that could escape the kit or install folder (contract
  validation, schema pattern, and an installer guard).
- Kept fenced code untouched by later passes in both Confluence tools, kept
  nested list indentation in exports, and stopped a Miro link from swallowing
  the rest of its paragraph.
- Defined the shared workflow and core/adapter boundary.
- Added the project contract schema and shipped-capability registry.
- Added deterministic project, route, owner, seam, and skill commands.
- Added Codex, Claude, Gemini, JetBrains, shell adapters, fixtures, and tests.
- Added an optional Rider 2026.2 status-widget plugin that consumes the
  session monitor's verified loopback endpoint, prefers server-sent updates,
  opens the existing dashboard, and records bounded split/continue decisions.
- Fixed Miro embeds in the Confluence storage renderer: emit the editor's
  `data-card-appearance="embed"` anchor, which renders as a board after
  publishing, instead of an `ac:link` Smart Link that published pages show as
  a link. Existing embed layout and width are preserved.
- Added dependency-free Codex/Claude session monitoring, sanitized history,
  aggregate support reporting, split advice, project configuration, and
  deterministic adapter fixtures.
- Added Gemini CLI and Junie session-source adapters with explicit capability
  gaps for telemetry their local artifacts do not expose.
- Derived project labels from Git when configuration omits one and added a
  sanitized repository label to every recent-session summary.
- Added dashboard cache/helper summaries, category cost breakdowns, sanitized
  turn diagnostics, Codex duration/TTFT, and current/latest-30/all report
  generation in JSON or Markdown.
- Added explicit sensitive-content viewing/reporting for prompts, responses,
  commands, and paths, plus session-aware and timestamped report filenames.
- Added dashboard drill-down from sanitized diagnostics and category costs into
  turns, plus hover details and turn selection on chart points and bars.
- Added per-session Markdown reports (`report --per-session`), semantic
  owner/deliverable/branch split evidence, and opt-in inheritance of the
  previous category for short unmatched follow-up turns.
- Added the opt-in `match_user_message_first` category setting, which
  classifies a turn from the user's request before considering the agent's
  final message, so long summaries no longer decide the category.
