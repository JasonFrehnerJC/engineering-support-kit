# Governance Policy Hook

An opt-in backstop that checks each agent tool call against a policy your
project owns. It can `deny` a call or make the client `ask`; it never allows
one. The policy is your authority matrix in machine-readable form; your own
governance document stays the authority. See
[Decision 0003](../docs/decisions/0003-governance-policy-hook.md).

## Requirements

- Python 3.9 or later. Standard library only. No network access.
- Claude Code, for the shipped adapter. The engine is client-neutral.

## Files

| File | Purpose |
| --- | --- |
| `governance_policy.py` | Engine: loads a policy, evaluates one event, keeps the audit log and the per-session "seen files" list. Also a CLI (`--check`, `--evaluate`, `--record-seen`). |
| `governance_claude_hook.py` | Claude Code `PreToolUse` and `PostToolUse` adapter. Fails closed. |
| `governance_audit.py` | Summarizes the audit log by outcome, client, and rule. |
| `policy.example.json` | Example policy. Non-authoritative: copy and edit it. |

## Set up

1. Copy `policy.example.json` into your project, for example
   `.engineering-support-kit/governance-policy.json`, and edit it to match your
   own authority matrix. Check it:

   ```bash
   python3 governance/governance_policy.py --check \
     --policy .engineering-support-kit/governance-policy.json
   ```

2. Review, then add the hook to your project's `.claude/settings.json`. The kit
   never does this for you:

   ```json
   {
     "hooks": {
       "PreToolUse": [{"matcher": "*", "hooks": [{
         "type": "command",
         "command": "python3 \"$CLAUDE_PROJECT_DIR/tools/engineering-support-kit/governance/governance_claude_hook.py\" --policy \"$CLAUDE_PROJECT_DIR/.engineering-support-kit/governance-policy.json\" --pre || exit 2",
         "timeout": 10,
         "onFailure": "block"
       }]}],
       "PostToolUse": [{"matcher": "*", "hooks": [{
         "type": "command",
         "command": "python3 \"$CLAUDE_PROJECT_DIR/tools/engineering-support-kit/governance/governance_claude_hook.py\" --policy \"$CLAUDE_PROJECT_DIR/.engineering-support-kit/governance-policy.json\" --post",
         "timeout": 10
       }]}]
     }
   }
   ```

   `onFailure: "block"` and `|| exit 2` make a crash or timeout block the call
   instead of letting it through. With no policy, or an invalid one, the hook
   blocks every call and says why.

3. Keep your policy file and the hook itself in the policy's `client_config`
   path set so an agent cannot edit its own guardrails without asking.

## Policy format

Rules are checked deny first, then ask; the first matching ask names the
decision. Each rule has an `id`, a `decision`, a `reason`, a `match`, and
`examples` (`hit` and `miss`) that the example tests replay.

Match kinds: `read_path`, `write_path`, `whole_file_write`,
`whole_file_overwrite` (asks before replacing an existing file the session has
not read), `shell` (program, subcommand, flags, arguments), `tool`,
`mcp_verb`, `any`, and `not_allowlisted`. Path sets are named glob lists;
`~/` expands to the home folder.

Fields that carry your project's values:

| Field | Meaning |
| --- | --- |
| `path_sets` | Secret paths, client configuration paths, and any others your rules name. |
| `nested_repositories` | Folders with their own Git repositories, listed in the reason of rules that set `"context": "dirty_tree_status"`. |
| `writers.paired_suffixes` | Suffixes whose files move together, so a `mv` of only those is not a write (used by rules with `allow_paired_move`). |
| `mcp.local_servers` | Local MCP servers whose write verbs are not external writes. |
| `allowlist` | Reviewed tools that skip the unreviewed-tool rule. |
| `ask_enforcement` | `prompt` (default) asks; `log` lets ask-class calls run and records them. Deny always blocks. |
| `audit_retention_days` | Days of audit files to keep (default 90). |

A shell command the engine cannot parse with confidence, such as `eval` or a
variable used as a command name, asks under the fixed rule id `unparsed-shell`.

## Audit log

Each deny and ask appends one JSON line to `~/.engineering-governance/audit/<date>.jsonl`
(mode 0600). Set `SUPPORT_KIT_GOVERNANCE_AUDIT_DIR` to move it. Entries hold the
redacted command or the tool and its target path or URL, the rule, the decision,
the outcome (`denied`, `prompted`, or `passed`), and a hashed session id. They
never hold file contents, other tool input, tool output, or the raw session id.

```bash
python3 governance/governance_audit.py --days 7 [--client claude] [--json]
```

`passed` means the hook let the call through; the client's own checks may still
stop it.

## Environment

| Variable | Use |
| --- | --- |
| `SUPPORT_KIT_GOVERNANCE_POLICY` | Policy path when `--policy` is not given. |
| `SUPPORT_KIT_GOVERNANCE_REPO_ROOT` | Repository root; default `CLAUDE_PROJECT_DIR`, then the Git top level. |
| `SUPPORT_KIT_GOVERNANCE_STATE_DIR` | Seen-files and state folder (default `~/.engineering-governance`). |
| `SUPPORT_KIT_GOVERNANCE_AUDIT_DIR` | Audit folder. |
| `SUPPORT_KIT_GOVERNANCE_AUDIT_RETENTION_DAYS` | Overrides the policy's retention. |
| `SUPPORT_KIT_GOVERNANCE_ASK_ENFORCEMENT` | Overrides `ask_enforcement`, for tests. |

## What it cannot prove

It is a backstop, not an authority, and it reads command lines, not intent. The
example policy's `accepted_gaps` list what it cannot see: obfuscated shell,
symlinked or variable paths, a renamed binary, commands inside a script file,
and scheme-less URLs. A passing policy check does not mean a call is safe.

## Adopting it over an existing hook

If your project already runs its own copy of this engine, compare decisions
before switching: replay the project's own fixture table through both engines
and require the same decision and rule for every call. Keep your previous hook
configured until that matches and you have a rollback.

## Not included

A Codex adapter and the generated Codex prefix rules are not part of this
package. Contract checks that tie a policy to a project's governance document
stay in the project.
