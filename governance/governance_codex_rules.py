#!/usr/bin/env python3
"""Generate Codex exec-policy prefix rules from a governance policy.

The Codex hook (governance_codex_hook.py) uses the same patterns to decide whether
Codex itself will prompt for a command, so the generated file and the hook must come
from the same policy. Output is one Starlark file for Codex's `.codex/rules/`.

Mapping:
  deny rule  -> Codex "forbidden", only for exact prefixes (never over-match)
  ask rule   -> Codex "prompt"; may over-match (extra friction, never less safety)
  conditions a prefix cannot express -> listed as hook-only in the file header

CLI:
  governance_codex_rules.py --policy P --output FILE          write the rules file
  governance_codex_rules.py --policy P --output FILE --check  exit 1 if FILE is stale
  governance_codex_rules.py --policy P                        print the rules to stdout
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

CODEX_VERSION_TESTED = "0.167.1"

Element = Union[str, list[str]]
Pattern = list[Element]

PREFIX_KEYS = {"program", "subcommand", "args_prefix", "args_prefix_any"}
UNDER_APPROX_KEYS = {"has_flag"}      # emitted as the next position: canonical order only
OVER_APPROX_KEYS = {"lacks_flag"}     # dropped: the prefix matches more than the rule (prompt only)
NON_SHELL_REASON = {
    "read_path": "needs path analysis of tool and shell reads",
    "write_path": "needs path analysis of tool and shell writes",
    "whole_file_write": "needs path analysis of whole-file writes",
    "whole_file_overwrite": "needs the session seen list",
    "tool": "a tool call, not a shell command",
    "mcp_verb": "an MCP tool call, not a shell command",
    "not_allowlisted": "a tool call, not a shell command",
}


@dataclass
class CodexRule:
    rule_id: str
    decision: str
    pattern: Pattern
    justification: str
    match: list[str] = field(default_factory=list)
    not_match: list[str] = field(default_factory=list)
    approximation: str = "exact"


@dataclass
class Generated:
    rules: list[CodexRule]
    hook_only: list[str]


# ---------------------------------------------------------------------------
# Prefix expansion
# ---------------------------------------------------------------------------


def _as_list(value: Any) -> list[str]:
    return list(value) if isinstance(value, list) else [value]


def _element(values: list[str]) -> Element:
    return values[0] if len(values) == 1 else list(values)


def clause_patterns(clause: dict[str, Any], decision: str) -> tuple[list[Pattern], str, Optional[str]]:
    """Return (patterns, approximation, hook_only_reason) for one shell clause."""
    keys = set(clause) - {"kind"}
    if "program" not in keys:
        return [], "", "no program"
    unsupported = keys - PREFIX_KEYS - UNDER_APPROX_KEYS - OVER_APPROX_KEYS
    if unsupported:
        return [], "", "uses " + ", ".join(sorted(unsupported))
    if keys & OVER_APPROX_KEYS and decision == "forbidden":
        return [], "", "lacks_flag cannot be exact for a forbidden rule"
    if "has_flag" in keys and not ({"subcommand", "args_prefix", "args_prefix_any"} & keys):
        return [], "", "flag without a fixed position"
    base: Pattern = [_element(_as_list(clause["program"]))]
    if "subcommand" in clause:
        base.append(_element(clause["subcommand"]))
    tails: list[list[str]] = [[]]
    if "args_prefix" in clause:
        tails = [list(clause["args_prefix"])]
    elif "args_prefix_any" in clause:
        tails = [list(t) for t in clause["args_prefix_any"]]
    patterns: list[Pattern] = []
    for tail in tails:
        pattern = base + list(tail)
        if "has_flag" in clause:
            pattern.append(_element(clause["has_flag"]))
        patterns.append(pattern)
    approximation = "exact"
    if "has_flag" in keys:
        approximation = "under: flag must follow the prefix directly"
    if keys & OVER_APPROX_KEYS:
        approximation = "over: also prompts when " + ", ".join(clause["lacks_flag"]) + " is present"
    return patterns, approximation, None


def _shell_clauses(match: dict[str, Any]) -> list[dict[str, Any]]:
    kind = match.get("kind")
    if kind == "shell":
        return match.get("any") or [{k: v for k, v in match.items() if k != "kind"}]
    if kind == "any":
        return [sub for sub in match["any"] if sub.get("kind") == "shell"]
    return []


def _non_shell_kinds(match: dict[str, Any]) -> list[str]:
    if match.get("kind") == "any":
        return sorted({sub["kind"] for sub in match["any"] if sub.get("kind") != "shell"})
    return [] if match.get("kind") == "shell" else [match.get("kind", "?")]


# ---------------------------------------------------------------------------
# Example selection (validated by Codex at load time)
# ---------------------------------------------------------------------------


def _argv(example: str) -> Optional[list[str]]:
    if "  #" in example or any(op in example for op in ("&&", "||", ";", "|", ">", "<", "$(", "`", "\n")):
        return None
    try:
        argv = shlex.split(example)
    except ValueError:
        return None
    if not argv or argv[0][:1].isupper() or argv[0].startswith("mcp__"):
        return None
    return argv


def prefix_matches(pattern: Pattern, argv: list[str]) -> bool:
    if len(argv) < len(pattern):
        return False
    for element, token in zip(pattern, argv):
        if token not in (element if isinstance(element, list) else [element]):
            return False
    return True


def _examples(rule: dict[str, Any], pattern: Pattern) -> tuple[list[str], list[str]]:
    hits, misses = [], []
    for example in rule.get("examples", {}).get("hit", []):
        argv = _argv(example)
        if argv and prefix_matches(pattern, argv):
            hits.append(example)
    for example in rule.get("examples", {}).get("miss", []):
        argv = _argv(example)
        if argv and not prefix_matches(pattern, argv):
            misses.append(example)
    return hits, misses


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def generate(policy: dict[str, Any]) -> Generated:
    rules: list[CodexRule] = []
    hook_only: list[str] = []
    for rule in policy["rules"]:
        decision = "forbidden" if rule["decision"] == "deny" else "prompt"
        citation = rule.get("matrix_action") or rule.get("platform_rule") or "unreviewed tool"
        justification = f"{rule['id']}: {citation}"
        for kind in _non_shell_kinds(rule["match"]):
            hook_only.append(f"{rule['id']}: {kind} match ({NON_SHELL_REASON.get(kind, 'needs the hook')})")
        emitted = 0
        for clause in _shell_clauses(rule["match"]):
            patterns, approximation, reason = clause_patterns(clause, decision)
            if reason:
                program = ",".join(_as_list(clause.get("program", "?")))
                hook_only.append(f"{rule['id']}: {program} clause {reason}")
                continue
            for pattern in patterns:
                hits, misses = _examples(rule, pattern)
                rules.append(CodexRule(rule["id"], decision, pattern, justification, hits, misses, approximation))
                emitted += 1
        for pattern in rule.get("codex_prefixes", []):
            hits, misses = _examples(rule, pattern)
            rules.append(CodexRule(rule["id"], decision, pattern, justification, hits, misses,
                                   "under: canonical spelling from codex_prefixes"))
            emitted += 1
        if not emitted and not _shell_clauses(rule["match"]) and not _non_shell_kinds(rule["match"]):
            hook_only.append(f"{rule['id']}: no shell clauses")
    return Generated(rules=rules, hook_only=hook_only)


def enforced(gen: Generated, policy: dict[str, Any]) -> Generated:
    """The rules clients enforce: all of them, or deny rules only when ask_enforcement is 'log'."""
    if policy.get("ask_enforcement", "prompt") != "log":
        return gen
    return Generated(rules=[r for r in gen.rules if r.decision == "forbidden"], hook_only=gen.hook_only)


def _starlark_str(value: str) -> str:
    return json.dumps(value)


def _starlark_pattern(pattern: Pattern) -> str:
    parts = []
    for element in pattern:
        parts.append("[" + ", ".join(_starlark_str(v) for v in element) + "]" if isinstance(element, list)
                     else _starlark_str(element))
    return "[" + ", ".join(parts) + "]"


def render_codex_rules(gen: Generated, policy: dict[str, Any]) -> str:
    lines = [
        "# GENERATED by governance_codex_rules.py — do not edit by hand.",
        f"# Source: the project governance policy (schema {policy.get('schema_version')}).",
        f"# Format: Codex exec-policy prefix rules; checked with codex-cli {CODEX_VERSION_TESTED}.",
        "# deny -> forbidden (exact prefixes only); ask -> prompt (may over-match).",
        f"# ask_enforcement: {policy.get('ask_enforcement', 'prompt')} ('log' emits deny rules only;"
        " ask-class commands run and the hook logs them).",
        "# Prefix rules match argv literally: `env git push` or `git -C x push` are not matched here;",
        "# the Codex governance hook covers those spellings and the hook-only clauses below.",
        "#",
        "# Hook-only (not expressible as a prefix):",
    ]
    lines += [f"#   - {item}" for item in gen.hook_only]
    lines.append("")
    for rule in gen.rules:
        lines.append(f"# {rule.rule_id} ({rule.approximation})")
        lines.append("prefix_rule(")
        lines.append(f"    pattern = {_starlark_pattern(rule.pattern)},")
        lines.append(f"    decision = {_starlark_str(rule.decision)},")
        lines.append(f"    justification = {_starlark_str(rule.justification)},")
        if rule.match:
            lines.append("    match = [" + ", ".join(_starlark_str(m) for m in rule.match) + "],")
        if rule.not_match:
            lines.append("    not_match = [" + ", ".join(_starlark_str(m) for m in rule.not_match) + "],")
        lines.append(")")
        lines.append("")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--policy", required=True, help="governance policy file")
    parser.add_argument("--output", help="rules file to write (default: print to stdout)")
    parser.add_argument("--check", action="store_true", help="with --output: exit 1 if the file is stale")
    args = parser.parse_args(argv)
    if args.check and not args.output:
        parser.error("--check needs --output")
    try:
        policy = json.loads(Path(args.policy).read_text(encoding="utf-8"))
        text = render_codex_rules(enforced(generate(policy), policy), policy)
    except (OSError, KeyError, ValueError) as exc:
        print(f"governance_codex_rules: {exc}", file=sys.stderr)
        return 2
    if not args.output:
        print(text, end="")
        return 0
    target = Path(args.output)
    current = target.read_text(encoding="utf-8") if target.exists() else None
    if args.check:
        if current != text:
            print(f"STALE: {target} (run governance_codex_rules.py without --check)")
            return 1
        print(f"PASS: {target} is current")
        return 0
    if current != text:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
