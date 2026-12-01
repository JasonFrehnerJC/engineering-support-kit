# Governance Policy Hook

An opt-in backstop that checks each agent tool call against a policy your
project owns. It can `deny` a call or make the client `ask`; it never allows
one. The policy is your authority matrix in machine-readable form; your own
governance document stays the authority. See
[Decision 0003](../docs/decisions/0003-governance-policy-hook.md).

## Requirements

- Python 3.9 or later. Standard library only. No network access.
- Claude Code or Codex, for the shipped adapters. The engine is client-neutral.

## Files

| File | Purpose |
| --- | --- |
| `governance_policy.py` | Engine: loads a policy, evaluates one event, keeps the audit log and the per-session "seen files" list. Also a CLI (`--check`, `--evaluate`, `--record-seen`). |
| `governance_claude_hook.py` | Claude Code `PreToolUse` and `PostToolUse` adapter. Fails closed. |
| `governance_codex_hook.py` | Codex `PreToolUse` and `PostToolUse` adapter. Deny-only, because Codex hooks cannot ask. Fails closed. |
| `governance_codex_rules.py` | Generates Codex exec-policy prefix rules from the policy, so Codex itself prompts for canonical spellings. |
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
| `codex_prefixes` | Optional, per rule: canonical command prefixes for Codex when a rule's shell clause cannot be turned into one. |
| `mcp.local_servers` | Local MCP servers whose write verbs are not external writes. |
| `allowlist` | Reviewed tools that skip the unreviewed-tool rule. |
| `ask_enforcement` | `prompt` (default) asks; `log` lets ask-class calls run and records them. Deny always blocks. |
| `audit_retention_days` | Days of audit files to keep (default 90). |

A shell command the engine cannot parse with confidence, such as `eval` or a
variable used as a command name, asks under the fixed rule id `unparsed-shell`.

## Codex

Codex hooks cannot ask: an `ask` decision is ignored and the call continues. So
the Codex adapter works with generated Codex prefix rules, which make Codex
prompt for plain spellings of ask-class commands:

1. Generate the rules from your policy and keep the file under `.codex/rules/`:

   ```bash
   python3 governance/governance_codex_rules.py \
     --policy .engineering-support-kit/governance-policy.json \
     --output .codex/rules/governance.rules
   ```

   Run it again with `--check` in CI to catch a stale file. Deny rules become
   `forbidden` for exact prefixes only; ask rules become `prompt` and may
   over-match. Conditions a prefix cannot express are listed in the file header
   as hook-only.

2. Review, then wire the hook in `.codex/hooks.json`. The kit never does this:

   ```json
   {
     "hooks": {
       "PreToolUse": [{"matcher": "^(Bash|apply_patch|mcp__.*)$", "hooks": [{
         "type": "command",
         "command": "python3 \"$(git rev-parse --show-toplevel)/tools/engineering-support-kit/governance/governance_codex_hook.py\" --policy \"$(git rev-parse --show-toplevel)/.engineering-support-kit/governance-policy.json\" --pre",
         "timeout": 10
       }]}],
       "PostToolUse": [{"matcher": "^(Bash|apply_patch)$", "hooks": [{
         "type": "command",
         "command": "python3 \"$(git rev-parse --show-toplevel)/tools/engineering-support-kit/governance/governance_codex_hook.py\" --policy \"$(git rev-parse --show-toplevel)/.engineering-support-kit/governance-policy.json\" --post",
         "timeout": 10
       }]}]
     }
   }
   ```

What the adapter does with `ask_enforcement` `prompt`:

| Call | Result |
| --- | --- |
| Deny rule | Deny. |
| Ask rule, and Codex will prompt (the prefix rules cover every ask-class piece of the command) | Silent; Codex prompts. |
| Ask rule, and Codex would not prompt (`env git push`, `git -C x push`, a chain Codex cannot split) | Deny, naming a plain spelling Codex does prompt on, if one exists. |
| Ask rule in `bypassPermissions` or `dontAsk` mode | Deny; no prompt would happen. |
| `apply_patch` hitting an ask rule | Deny; Codex cannot prompt for patches. |
| MCP or app tool hitting an ask rule | Silent only when your Codex config makes Codex prompt for that tool (`default_tools_approval_mode` `writes` or `prompt`, a user reviewer); otherwise deny. |
| Other Codex tools | Not governed here. |

**Where Codex fails open.** Unlike Claude Code, Codex has no `onFailure: block`:
if the hook times out, crashes, or Python is missing, Codex runs the call. The
adapter exits 2 (block) on every error it can catch, but it cannot cover those
cases. Also, for a plain spelling such as `git push` the hook stays silent
because it assumes Codex will prompt, and that is true only if
`.codex/rules/governance.rules` was generated from this same policy and is
current. If the file is missing or stale, that command runs with no prompt. Check
it in CI with `--check`, and regenerate it whenever the policy changes.

The adapter finds the repository from `SUPPORT_KIT_GOVERNANCE_REPO_ROOT`, else
`git rev-parse --show-toplevel` in the hook's working directory. It does not use
`CLAUDE_PROJECT_DIR`, which Codex can inherit from a Claude session's shell.

With `ask_enforcement` `log`, ask-class calls run and are audited, the generated
rules contain deny rules only, and deny rules still block. The Codex config files
read for the MCP check are `$CODEX_HOME/config.toml` (default `~/.codex`) and
`.codex/config.toml` in the project. The prefix rules and the `codex_prefixes`
rule field were checked with codex-cli 0.167.1; re-check them when you upgrade.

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
| `SUPPORT_KIT_GOVERNANCE_REPO_ROOT` | Repository root. Default: `CLAUDE_PROJECT_DIR` then the Git top level for the Claude adapter; the Git top level only for the Codex adapter. |
| `CODEX_HOME` | Codex adapter only: where Codex's `config.toml` is read from (default `~/.codex`). |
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

Adapters for other clients, such as Antigravity's rule and permission files.
Contract checks that tie a policy to a project's governance document stay in the
project.
