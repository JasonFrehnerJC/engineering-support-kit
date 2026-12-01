#!/usr/bin/env python3
"""Claude Code hook adapter for a project's governance policy (fail closed).

The project's own governance document is the authority; this hook is a backstop.
It needs an explicit policy file (``--policy PATH`` or SUPPORT_KIT_GOVERNANCE_POLICY)
and blocks every call when none is given or the file is invalid.

  PreToolUse (matcher "*"):
    engine deny                                  -> deny (every permission mode)
    engine ask, ask_enforcement "log"            -> silent; the call runs
    engine ask, ask_enforcement "prompt"         -> ask
    no rule matched                              -> silent
  Every deny and ask is appended to ~/.engineering-governance/audit/<date>.jsonl with
  client "claude" and outcome "denied", "passed", or "prompted" (governance_policy.write_audit).
  "passed" means the hook let the call through; Claude's own permission checks may still stop it.
  PostToolUse: record files the call read or wrote in the session seen list (A11).

The adapter never emits "allow": a hook allow skips Claude's own approval checks
(spike finding 9). Claude lets a call run when a hook exits 1 or times out, so the
settings entry must set "onFailure": "block"; this adapter also exits 2 (block, with
stderr shown to the model) on any error it can catch.

Audit entries hold the redacted command or the target path/URL, never file contents,
other tool input fields, tool output, or the raw session ID.

Usage (from .claude/settings.json):
  governance_claude_hook.py --policy PATH --pre    read one PreToolUse event on stdin
  governance_claude_hook.py --policy PATH --post   read one PostToolUse event on stdin
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

TOOLS_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS_ROOT))

import governance_policy as gp  # noqa: E402

# Input keys that name a target rather than carry content; first match wins.
_TARGET_KEYS = ("file_path", "notebook_path", "path", "url")


def _emit(decision: str, reason: str) -> int:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                             "permissionDecisionReason": reason}}))
    return 0


def audit_summary(event: dict[str, Any], policy: dict[str, Any]) -> str:
    """What the audit log records for a call, already redacted: the shell command, or the tool and its target.

    Commands and URLs are redacted whole; a file path is redacted per segment so it stays
    readable; the tool name is never redacted.
    """
    tool = str(event.get("tool_name") or "")
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    if tool in policy["shell"]["tools"]:
        fields = policy["shell"]["command_field"]
        command = tool_input.get(fields.get(tool, fields["default"]))
        if isinstance(command, str):
            return gp.redact(command)
    for key in _TARGET_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            target = gp.redact(value) if key == "url" else gp.redact_path(value)
            return f"{tool} {target}"[:300]
    return tool[:300]


def pre_tool_use(event: dict[str, Any], policy: dict[str, Any], repo_root: str, state_dir: str) -> int:
    ctx = gp.Context(repo_root=repo_root, seen=gp.load_seen(state_dir, str(event.get("session_id") or "")))
    engine_event = {"tool_name": event.get("tool_name"), "tool_input": event.get("tool_input"),
                    "cwd": event.get("cwd") or repo_root}
    decision = gp.evaluate(engine_event, policy, ctx)
    if decision.decision is None:
        return 0
    reason = f"Governance {decision.rule_id}: {decision.reason}"
    if decision.decision == "deny":
        outcome = "denied"
    elif gp.ask_enforcement(policy) == "log":
        outcome = "passed"
    else:
        outcome = "prompted"
    gp.write_audit(event, decision, outcome, audit_summary(event, policy), client="claude", policy=policy)
    return 0 if outcome == "passed" else _emit(decision.decision, reason)


def post_tool_use(event: dict[str, Any], policy: dict[str, Any], repo_root: str, state_dir: str) -> int:
    ctx = gp.Context(repo_root=repo_root)
    engine_event = {"tool_name": event.get("tool_name"), "tool_input": event.get("tool_input"),
                    "cwd": event.get("cwd") or repo_root}
    gp.record_seen(state_dir, str(event.get("session_id") or ""), gp.seen_paths_from_event(engine_event, policy, ctx))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    policy_path = os.environ.get(gp.POLICY_ENV)
    if args[:1] == ["--policy"] and len(args) >= 2:
        policy_path, args = args[1], args[2:]
    if args[:1] in (["-h"], ["--help"]):
        print((__doc__ or "").strip())
        return 0
    mode = args[0] if args else ""
    if mode not in ("--pre", "--post"):
        print("usage: governance_claude_hook.py [--policy PATH] --pre|--post < event.json", file=sys.stderr)
        return 2
    repo_root = os.environ.get("SUPPORT_KIT_GOVERNANCE_REPO_ROOT") or gp.default_repo_root()
    state_dir = os.environ.get("SUPPORT_KIT_GOVERNANCE_STATE_DIR") or gp.DEFAULT_STATE_DIR
    try:
        if not policy_path:
            raise gp.PolicyError(f"no policy file; pass --policy or set {gp.POLICY_ENV}")
        event = json.loads(sys.stdin.read())
        if not isinstance(event, dict):
            raise ValueError("event is not a JSON object")
        policy = gp.load_policy(Path(policy_path))
        if mode == "--pre":
            return pre_tool_use(event, policy, repo_root, state_dir)
        return post_tool_use(event, policy, repo_root, state_dir)
    except Exception as exc:  # exit 2 blocks the call and shows stderr to the model
        if mode == "--post":
            print(f"governance hook: seen list not updated: {exc}", file=sys.stderr)
            return 0
        print(f"Governance hook could not evaluate this call, so it is blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
