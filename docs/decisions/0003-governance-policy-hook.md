# Decision 0003: Offer an Opt-In Governance Policy Hook

- **Status:** Accepted for v0.1
- **Date:** 2026-11-30

## Context

A consuming project used a hook that checks each agent tool call against its
authority matrix and blocks or flags the ones the matrix forbids or reserves
for a person: reading credentials, committing, pushing, deleting, writing to
external services, editing the client's own configuration. It proved useful, and
its engine is general: the project-specific parts are the rules and a few path
patterns, not the code.

Unlike the other shipped tools, this one can stop an agent's work, so it needs
its own decision rather than a tool guide alone.

## Decision

The kit ships the engine, a Claude Code hook adapter, an audit summary tool, and
an example policy under `governance/`, with these rules:

- **Opt-in, installed by the consumer.** The kit never installs the hook or
  edits a consuming project's client settings. A person reviews and makes that
  change, as the workflow requires for any write to a consuming project.
- **The policy belongs to the consumer.** There is no default policy. The engine
  and adapter take `--policy PATH` (or `SUPPORT_KIT_GOVERNANCE_POLICY`) and
  refuse to run without one, so a project never silently gets example rules.
  `policy.example.json` is illustrative and non-authoritative.
- **Deny and ask only; never allow.** A rule yields `deny` or `ask`. A call that
  matches no rule produces no decision, so the client's own permission checks
  keep working. The adapter never emits `allow`, because a hook allow would skip
  those checks.
- **Fail closed.** The adapter blocks the call (exit 2) when the policy is
  missing or invalid, the event cannot be read, or evaluation fails. Consumers
  set `"onFailure": "block"` so a timeout or crash also blocks. Recording the
  files a session has read is best-effort and never blocks.
- **Two enforcement modes.** `prompt` (the default) makes ask-class rules ask.
  `log` lets them run and records them; deny rules always block. `log` is a
  project's deliberate choice and is never the example policy's setting.
- **Audit with redaction.** Every deny and ask is appended to a local, owner-only
  JSONL file with the redacted command or the tool and its target. Entries never
  hold file contents, other tool input, tool output, or the raw session id, and
  credential-shaped values are masked. Old files are pruned on a retention
  period.
- **Standard library only,** like the core, and the engine reads no network.

Project values stay in the project's policy: which paths are secret, which
nested repositories exist, which suffixes move in pairs, which servers are local,
and which tools are reviewed. The engine's unparsed-shell result uses the fixed
rule id `unparsed-shell`.

## Consequences

- The hook is a backstop, not an authority. The project's governance document
  remains the authority, and the policy header lists what the hook cannot see
  (obfuscated shell, symlinks, scripts it does not read).
- A project that adopts it should keep a fixture table for its own policy, as the
  kit does for the example, and compare decisions before switching an existing
  hook to the kit's engine.
- Hooks for other clients are separate decisions. A Codex adapter needs the
  generated prefix-rule files and is not part of this decision.
