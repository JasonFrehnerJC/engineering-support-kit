# Decision 0001: Keep Stable Contracts Separate From Adapters

- **Status:** Accepted for v0.1
- **Date:** 2026-07-28

## Decision

The core uses dependency-free Python and JSON contracts. Project values live in
a project-owned manifest. Codex, Claude, Gemini, JetBrains, and shell bindings
live in adapters.

## Consequences

- The same deterministic capabilities can be used by humans and multiple
  clients.
- Client changes do not require changing conceptual contracts.
- Project-specific paths and policies do not enter the shared implementation.
- YAML, IDE plugins, external integrations, and MCP can be added only through
  later evidence-backed decisions.

