# Engineering Support Kit

`engineering-support-kit` is a small, project-parameterized collection of
engineering workflow guidance, deterministic repository-routing helpers, and
AI-client adapters.

The kit helps a person or approved assistant find project-owned truth. It does
not own a consuming project's architecture, ownership, commands, plans,
constraints, or current state.

## v0.1 Scope

- one concise engineering workflow;
- a dependency-free JSON project contract;
- project, route, ownership, and changed-path validation;
- deterministic route, owner, and code-seam lookup;
- one canonical repository-orientation skill;
- copy-with-provenance skill installation and drift detection;
- adapters for Codex, Claude, Gemini, JetBrains, and shell;
- portable local session monitoring, history, support reports, and split advice
  for Codex, Claude Code, Gemini CLI, and Junie, including a window-over-window
  retrospective;
- document tools: a Confluence export converter, a Markdown to Confluence
  storage renderer (optional `Markdown` dependency), read-only template heading
  checks and a config-driven template conformance scan, a warning-only
  task-list style check, a cited-paths check, a doc drift check, a config pack
  check (see [consumer config pack](docs/consumer-config-pack.md)), a Markdown
  rollup builder, a Mermaid ↔ Miro binding helper, and two tools that call a
  user-installed command: a Confluence page-tree downloader (Atlassian CLI) and
  a Mermaid diagram exporter (`mmdc`);
- workflow checks: a review loop guard that bounds review and fix cycles, git
  helpers (merge markers, branch names, diff scope, branch cleanup), and a
  session prompt contract validator;
- an opt-in governance policy hook for Claude Code and Codex (consumer-owned
  policy, deny or ask only, redacted audit log) with an example policy (see
  [Decision 0003](docs/decisions/0003-governance-policy-hook.md));
- an optional Rider status-bar plugin that reads the session monitor's
  sanitized loopback contract (see
  [Decision 0002](docs/decisions/0002-optional-tools-outside-the-core.md));
- fixture repositories and standard-library tests.

Persistent agents, MCP servers, external-service integrations that hold
credentials or call service APIs directly, local-model orchestration, other IDE
plugins, and automated project-document writes are outside v0.1.

## Quick Start

Copy the project contract template into the consuming project:

```bash
mkdir -p .engineering-support-kit
cp tools/engineering-support-kit/templates/project.contract.json \
  .engineering-support-kit/project.contract.json
```

Validate it:

```bash
python3 tools/engineering-support-kit/scripts/support-kit \
  --project .engineering-support-kit/project.contract.json \
  project.validate
```

Resolve a task:

```bash
python3 tools/engineering-support-kit/scripts/support-kit \
  --project .engineering-support-kit/project.contract.json \
  route.resolve --task "Find the owner and test command for WidgetService"
```

See [docs/integration.md](docs/integration.md) for setup, adapters, version
updates, and rollback. Session support is documented in
[session_support/README.md](session_support/README.md). Helpers still under
consideration are tracked in
[docs/porting-candidates.md](docs/porting-candidates.md).

## Tool Guides

Most of these tools work on their own, without a project contract. The doc
drift check reads the contract's ownership rules, and the governance hook needs
a policy file your project owns.

- [Confluence export converter](docs/tools/confluence-export-converter.md):
  Confluence page exports to Markdown.
- [Confluence storage renderer](docs/tools/confluence-storage-renderer.md):
  Markdown to Confluence storage format.
- [Template heading checks](docs/tools/template-heading-checks.md): read-only
  checks of a document's headings against template rules.
- [Template conformance check](docs/tools/template-conformance-check.md): scan
  documents against their templates' heading rules, by family.
- [Confluence page-tree downloader](docs/tools/confluence-page-tree-downloader.md):
  a page's children to Markdown through the Atlassian CLI.
- [Markdown rollup builder](docs/tools/markdown-rollup.md): one document from
  chosen sections of several.
- [Miro Mermaid helper](docs/tools/miro-mermaid-helper.md): bind Mermaid
  diagrams in Markdown to Miro boards.
- [Mermaid diagram export](docs/tools/diagram-export.md): render titled
  Mermaid diagrams to SVG and PNG.
- [Cited paths check](docs/tools/doc-cited-paths-check.md): find documents that
  cite files that no longer exist.
- [Doc drift check](docs/tools/doc-drift-check.md): warn when changed code lacks
  its owner's documentation update.
- [Document style check](docs/tools/doc-style-check.md): warning-only checks of
  task-list Markdown (marker format, mixed styles, duplicate headings).
- [Review loop guard](docs/tools/review-loop-guard.md): keep review and fix
  cycles bounded by one recorded contract.
- [Git helpers](docs/tools/git-helpers.md): merge-marker, branch-name, and
  diff-scope checks.
- [Branch cleanup advisor](docs/tools/branch-cleanup-advisor.md): suggest merged
  and stale branches to delete, without deleting.
- [Governance policy hook](governance/README.md): check tool calls against a
  policy your project owns.
- [Session prompt contract](docs/tools/session-prompt-contract.md): scope a
  session before it starts.

## Example

[examples/confluence-miro-roundtrip](examples/confluence-miro-roundtrip/README.md)
runs the Confluence converter, page-tree downloader, and storage renderer and
the Miro Mermaid helper together, offline, on fixtures.

## Authority

- Shared capability contracts and implementations are authoritative here.
- Project values and project truth are authoritative in the consuming project.
- Installed skills and generated files are derived artifacts.
- Examples are illustrative and non-authoritative.

## License

No license has been selected. All rights remain reserved until the repository
owner adds an explicit license.
