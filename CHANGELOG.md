# Changelog

## 0.1.0-dev

- Added a consumer config pack: starter files in `templates/consumer-config/`
  for each tool that takes a project config (doc drift, cited paths, style,
  template conformance, branch names, diff buckets, rollup), a
  `pack.manifest.json` that records each file's tool, what it restores, and how
  to verify it (plus work retained in the project and known losses), a guide, and
  `scripts/config_pack_check.py`, which confirms a pack is complete and well
  formed. The pack keeps project-specific values in the project so the kit stays
  generic and a project can be rebuilt from its pack alone. The pack also holds
  `review-loop` and `miro-boards` files: project defaults for the review loop
  guard and Miro helper, which take flags and read no config, so the check
  validates their shape for an agent or hook wrapper to pass along.
- Added `examples/confluence-tdd-flow`, a step-by-step live flow for a technical
  design document: `acli` sign-in check, page-tree download, a dummy TDD with
  three Mermaid diagrams and the renderer's directives, binding to an existing
  draft with a `confluence:page` directive, Miro create packets and binding,
  storage rendering, and a guarded draft-only write. The write reads a scoped
  token from the macOS Keychain, goes through the Atlassian gateway, checks page
  id, title, draft status and version before and just before writing, keeps a
  backup, verifies the structure afterward, and is a dry run unless `--yes`. It
  can create the throwaway draft under a parent page (dry run unless `--yes`)
  and hands Miro board creation to an agent with the connector. It refuses a
  published-page binding. A `download-page` step saves one page, by ID or URL and
  optionally its draft, as local Markdown. The README adds `acli` install and
  sign-in steps. The installed `acli` has no page update.
  A test runs the flow against a fake `acli`, Keychain, and Confluence.
- The page-tree downloader's conversion warning now names what was flattened or
  dropped (page links, panel macros, unconverted macros, attachment or user
  references, app macros) instead of one generic message, and the run summary
  lists each warning with its page. A table of contents macro no longer
  warns. The converter writes a Confluence page link as `Label (URL)` using the
  site's title-based `/display/KEY/Title` address when the downloader supplies
  the site, else as text naming the page, space, and section. The address is
  built from the title and not checked against the site; a `--page-ids` file
  pins resolved pages to exact `/pages/ID` URLs, and the warnings list the
  pages still to resolve.
- The Confluence export converter no longer prints Miro embed macros as text,
  which copied the embed's access token into the Markdown and made the storage
  renderer fail on the raw iframe. It writes a `confluence:miro` directive with
  the board id only, and drops other app macros. Found by a live page download.
- Added `examples/confluence-miro-roundtrip`, an offline walkthrough that runs
  the Confluence export converter, page-tree downloader (with a fake `acli`),
  and storage renderer, and the Miro Mermaid helper's check, prepare, bind,
  update, and inspect steps, on fixtures; a test keeps it running. The Miro
  guide now notes the `canvas_` connector tool prefix and composer skill.
- Added two documentation checks ported from a consuming project. The cited-paths
  check reports files cited in documents that no longer exist, with skip words
  and a skip marker; its output matched the source byte for byte on 43 real
  documents and crafted failure cases. The doc drift check warns when changed
  code lacks its owner's documentation update, using the project contract for
  ownership and a drift config for categories and rules; 19 of 20 scenario
  comparisons matched the source, the difference being an omitted empty heading.
  Ownership matching differs by design (whole words, ambiguity reported).
- Added a read-only template conformance scan ported from a consuming project:
  it applies the kit's template heading checks to files, by document family,
  with filename rules, template and instance checks, strict mode, and a
  Markdown report. Families, headings, labels, and skip patterns come from a
  JSON config. Output and exit codes matched the source on 8 scenarios and 59
  real documents. The source's heading fixer is not included.
- Added a warning-only document style check ported from a consuming project:
  status-marker format, mixed marker styles, and duplicate `##` headings in
  Markdown task lists. Document families, the status emoji vocabulary, and the
  markers to flag come from an optional JSON config; `--fail-on-warnings` is
  new. Output matched the source byte for byte on 45 real documents.
- Added a branch cleanup advisor ported from a consuming project: it reports
  merged, diverged, and stale local and remote branches and prints the delete
  commands without running them. Protected names and prefixes and the base
  branch fallbacks are options with neutral defaults. The port no longer
  suggests `git push origin --delete origin`, which the source did in any clone
  with `origin/HEAD` because git shortens that ref to the remote's name.
- Session reports now include usage by session type: primary, delegated
  (sub-agent), and unknown/legacy sessions with a combined total, counting turns
  that forked sub-agent rollouts inherit from their parent once. Codex turns
  record their turn id so this works. Matches the source report's totals on its
  fixture (190 tokens combined, 150 primary, 40 delegated, 1 duplicate excluded).
  The headline token total is labelled primary-only. Usage from turns that never
  close (Claude sub-agent files) is counted in this section and noted.
- Added the Codex adapter for the governance policy hook: a deny-only, fail-closed
  hook and a generator for Codex exec-policy prefix rules, both reading the
  consumer's policy. The adapter takes its repository root from Git, never
  from `CLAUDE_PROJECT_DIR`. Hook decisions matched the source hook on 892 comparisons
  across both enforcement modes. Decision 0003 has an addendum.
- Added an opt-in governance policy hook ported from a consuming project: a
  policy engine, a fail-closed Claude Code adapter, an audit summary, and an
  example policy under `governance/`, with Decision 0003. The policy is always
  consumer-owned (no default); project values (paired suffixes, nested
  repositories, local servers) moved into policy fields, and state and
  environment names are kit-neutral. Decisions matched the source engine on all
  266 of its fixtures. The Codex adapter is not included.
- Added generic workflow tools ported from a consuming project, each with tests:
  a review loop guard, merge-marker, branch-name, and diff-scope git helpers,
  a session prompt contract validator, and a window-over-window session
  retrospective. Project values (branch prefixes, diff buckets, owner lookup,
  base branches) are parameters with neutral defaults.
- The Confluence storage renderer escapes tag-like prose that names no HTML
  element (`List<Node>`, `<placeholder>`) instead of failing XML validation;
  real HTML, code spans, and code blocks are untouched.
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
- Contract validation reports malformed field types instead of crashing, and
  every command except `project.validate` refuses an invalid contract.
- The Claude sessions root now matches Claude Code's folder encoding, so
  project paths containing `.`, `_`, or spaces resolve.
- Moved project-specific bindings out of shipped code: the Rider plugin reads
  start scripts and its state root from an optional
  `.engineering-support-kit/session-monitor.json`, and searches the example
  and fallback state roots; split-report helper suggestions come from the
  category config's `split_helper_candidates` (JSON key renamed to
  `helper_candidate_recommendations`). The hygiene scan now covers adapters,
  tests, and docs, and reads private terms from an untracked local file.
- Live event streams share one snapshot per second, unchanged state is no
  longer rewritten, a failed snapshot no longer ends the stream, and POST
  handler failures return JSON errors.
- Confluence storage task tables are opt-in through `TaskTableSpec`, and
  existing assignees follow the task key instead of the row position.
- The storage validator accepts HTML named entities, raw `<br>`/`<hr>` are
  self-closed, the export converter escapes pipes in table cells, and
  Markdown-dependent renderer tests skip when Markdown is not installed.
- Confluence export converter: escape body text that Markdown would read as a
  heading, list, quote, rule, or fence; use a longer fence (and inline span)
  when code contains backticks; keep lists, headings, paragraphs, and code
  inside table cells as `<br>`-separated cell text instead of spilling them
  before the table; and keep a link's URL when its text is inline code.
- Ownership `contains` rules match whole words (splitting paths, snake_case,
  and CamelCase, with a simple plural), so `ui` no longer matches `build`.
- Session controls (phase, decision, thresholds, dismissals) save to the
  session the snapshot showed, under its id, even if a newer session appears
  mid-request.
- A Confluence directive indented inside a list item stays in that item; the
  `mire` alias and `focusMode` behavior for new Miro embed cards are
  documented.
- The monitor caches complete session metadata and unchanged subagent progress
  instead of re-reading every transcript each second, and parses transcripts
  in bounded chunks.
- Split `session_monitor.py` into `session_sources`, `session_analytics`, and
  `session_reports`, re-exporting their public names; removed duplicated
  report helpers.
- `check_heading_order` flags tail headings that precede any required heading.
- Stopped tracking IDE `.idea/` files.
- Documentation review: fixed the session setup steps (copy the category rules
  too), stated that the local state root holds raw tool-call arguments,
  documented the local server rules for host dashboards, `check_heading_order`,
  and skill install destinations and name rules; added Decision 0002 for the
  optional renderer dependency and the Rider plugin; completed the capability
  registry; removed a stray client-specific `run-workflow` skill.
- The Rider plugin resolves a relative `state_root` against its settings
  file's folder, matching the monitor.
- Added standalone guides for the Confluence export converter, the Confluence
  storage renderer, and the template heading checks under `docs/tools/`.
- Added the remaining document tools: a Confluence page-tree downloader (via
  the Atlassian CLI), a Markdown rollup builder, a Mermaid ↔ Miro binding
  helper, and a Mermaid diagram exporter (via `mmdc`), each with tests and a
  guide. The storage renderer now drops `confluence:omit` regions, and
  Decision 0002 covers tools that call user-installed commands.
