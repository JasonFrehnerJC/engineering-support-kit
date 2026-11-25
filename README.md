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
  for Codex, Claude Code, Gemini CLI, and Junie;
- offline document tools: a Confluence export to Markdown converter, a
  Markdown to Confluence storage renderer (its one optional dependency,
  `Markdown`, is isolated to that tool), and read-only template heading checks;
- an optional Rider status-bar plugin that reads the session monitor's
  sanitized loopback contract (see
  [Decision 0002](docs/decisions/0002-optional-tools-outside-the-core.md));
- fixture repositories and standard-library tests.

Persistent agents, MCP servers, external-service integrations, local-model
orchestration, other IDE plugins, and automated project-document writes are
outside v0.1.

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
[session_support/README.md](session_support/README.md).

## Tool Guides

These tools also work on their own, without a project contract:

- [Confluence export converter](docs/tools/confluence-export-converter.md):
  Confluence page exports to Markdown.
- [Confluence storage renderer](docs/tools/confluence-storage-renderer.md):
  Markdown to Confluence storage format.
- [Template heading checks](docs/tools/template-heading-checks.md): read-only
  checks of a document's headings against template rules.

## Authority

- Shared capability contracts and implementations are authoritative here.
- Project values and project truth are authoritative in the consuming project.
- Installed skills and generated files are derived artifacts.
- Examples are illustrative and non-authoritative.

## License

No license has been selected. All rights remain reserved until the repository
owner adds an explicit license.
