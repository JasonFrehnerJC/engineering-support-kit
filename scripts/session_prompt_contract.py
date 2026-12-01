#!/usr/bin/env python3
"""Build, validate, and render a scoped session-prompt contract.

A contract states one session's mode, owner, goal, observable deliverables,
constraints, verification, and a real stopping point, so a session stays
narrow and can be split deliberately. The tool never looks up ownership: pass
`--owner`, or it records `unknown` and adds a constraint to resolve it.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence

MODES = ("Builder", "Reviewer", "Planner", "Debugger")
DEFAULTS = {
    "Builder": (
        ["implemented change", "validation evidence", "owning-doc sync decision"],
        "Stop after the implementation is verified; split before another owner or independent deliverable.",
    ),
    "Reviewer": (
        ["prioritized findings with evidence", "missing-coverage risks", "concise review summary"],
        "Stop after verified findings are delivered; use a new Builder session for fixes.",
    ),
    "Planner": (
        ["owning seam", "bounded scope and estimate", "next locked decision"],
        "Stop when ownership and the next decision are explicit.",
    ),
    "Debugger": (
        ["root cause with runtime or source evidence", "smallest matching fix recommendation"],
        "Stop when the failure source is isolated; do not implement without explicit authorization.",
    ),
}
VAGUE_STOPS = {"done", "when done", "finished", "complete"}


def clean_list(value: object) -> list[str]:
    return [str(item).strip() for item in value] if isinstance(value, list) else []


def validate(contract: object) -> list[str]:
    if not isinstance(contract, dict):
        return ["Contract must be a JSON object."]
    errors = []
    if contract.get("schema_version") != 1:
        errors.append("schema_version must be 1.")
    mode = str(contract.get("mode") or "")
    if mode not in MODES:
        errors.append(f"mode must be one of: {', '.join(MODES)}.")
    owner = str(contract.get("owner") or "").strip()
    if not owner:
        errors.append("owner is required.")
    if not str(contract.get("goal") or "").strip():
        errors.append("goal is required.")
    deliverables = clean_list(contract.get("deliverables"))
    if not deliverables or any(not item for item in deliverables):
        errors.append("deliverables must contain at least one observable result.")
    stopping = str(contract.get("stopping_point") or "").strip()
    if not stopping or stopping.lower().strip(". ") in VAGUE_STOPS:
        errors.append("stopping_point must state a completion or split condition, not merely 'when done'.")
    constraints = clean_list(contract.get("constraints"))
    combined = " ".join(constraints).lower()
    if mode == "Reviewer" and not any(
        term in combined for term in ("do not implement", "fixes are allowed", "implementation is allowed")
    ):
        errors.append("Reviewer contract must say whether implementation/fixes are allowed.")
    if mode == "Builder" and not clean_list(contract.get("verification")):
        errors.append("Builder contract must state the expected verification level.")
    if owner.lower() == "unknown" and not any(
        "resolve" in item.lower() and "owner" in item.lower() for item in constraints
    ):
        errors.append("Unknown owner requires a constraint explaining how ownership will be resolved.")
    if owner.lower() == "cross-system" and not any(
        "narrow" in item.lower() or "decision" in item.lower() for item in constraints
    ):
        errors.append("Cross-system owner requires the decision that will narrow ownership.")
    return errors


def render(contract: dict[str, Any]) -> str:
    errors = validate(contract)
    if errors:
        raise ValueError("\n".join(errors))
    lines = [f"Mode: {contract['mode']}", f"Owner: {contract['owner']}", "", "Goal:", str(contract["goal"]).strip()]
    for field, title in (
        ("deliverables", "Deliverables"),
        ("constraints", "Constraints"),
        ("inputs", "Inputs"),
        ("verification", "Verification"),
    ):
        values = clean_list(contract.get(field))
        if values:
            lines += ["", f"{title}:", *[f"- {item}" for item in values]]
    lines += ["", "Stopping point:", str(contract["stopping_point"]).strip()]
    continuation = str(contract.get("continuation_rule") or "").strip()
    if continuation:
        lines += ["", "Continuation rule:", continuation]
    return "\n".join(lines) + "\n"


def infer_mode(text: str) -> str:
    lower = text.lower()
    words = set(re.findall(r"[a-z]+", lower))
    if words & {"debug", "diagnose"} or "root cause" in lower:
        return "Debugger"
    if words & {"review", "audit"} or "review comments" in lower:
        return "Reviewer"
    if words & {"build", "implement", "fix", "add", "update", "change", "complete"}:
        return "Builder"
    if words & {"plan", "scope", "estimate", "triage"}:
        return "Planner"
    return "Builder"


def from_text(text: str, owner: str = "unknown", mode: str | None = None) -> dict[str, Any]:
    rough = " ".join(text.split())
    mode = mode or infer_mode(rough)
    if mode not in MODES:
        raise ValueError(f"mode must be one of: {', '.join(MODES)}.")
    owner = owner.strip() or "unknown"
    deliverables, stopping = DEFAULTS[mode]
    constraints = ["Keep unrelated local changes out of scope."]
    verification = []
    if mode == "Reviewer":
        constraints.append("Do not implement fixes in this session.")
    if mode == "Builder":
        verification.append("Run the narrowest deterministic checks available and report unavailable validation.")
    if owner.lower() == "unknown":
        constraints.append("Resolve the owner with the project's owner lookup before broad reading.")
    if owner.lower() == "cross-system":
        constraints.append("Lock the decision that narrows this to one owner before implementation.")
    return {
        "schema_version": 1,
        "mode": mode,
        "owner": owner,
        "goal": rough.rstrip(".") + ".",
        "deliverables": list(deliverables),
        "constraints": constraints,
        "inputs": [],
        "verification": verification,
        "stopping_point": stopping,
        "continuation_rule": "Start a continuation session before adding another owner, mode, or independent deliverable.",
    }


def read_contract(path: str) -> Any:
    return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("new", help="Print a starter contract.")
    for name, help_text in (("validate", "Check a contract file."), ("render", "Print the prompt for a valid contract.")):
        item = sub.add_parser(name, help=help_text)
        item.add_argument("contract")
    text = sub.add_parser("from-text", help="Draft a contract from a rough task description.")
    text.add_argument("text")
    text.add_argument("--owner", default="unknown")
    text.add_argument("--mode", choices=MODES)
    args = parser.parse_args(argv)

    if args.command == "new":
        print(json.dumps(from_text("Describe one concrete task"), indent=2))
        return 0
    if args.command == "from-text":
        contract = from_text(args.text, args.owner, args.mode)
        print(json.dumps({"contract": contract, "errors": validate(contract)}, indent=2))
        return 0
    try:
        contract = read_contract(args.contract)
    except (OSError, json.JSONDecodeError) as error:
        print(f"session-prompt-contract: {error}", file=sys.stderr)
        return 2
    errors = validate(contract)
    if errors:
        print("\n".join(f"- {item}" for item in errors), file=sys.stderr)
        return 1
    if args.command == "validate":
        print("Session prompt contract is valid.")
    else:
        print(render(contract), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
