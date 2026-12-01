#!/usr/bin/env python3
"""Keep staged review/fix cycles bounded by one explicit, recorded contract.

Standard library plus git. State lives in a JSON file you choose.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

GATE_PRIORITIES = {"P0", "P1"}
FINDING_ORIGINS = ("original", "regression", "pre-existing", "cleanup")
FINDING_STATUSES = ("open", "closed", "deferred")
EVIDENCE_STATUSES = ("pending", "passed", "failed", "not-applicable")
MAX_FULL_REVIEW_CYCLES = 2


def run_git(args: Sequence[str], cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=False
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.rstrip("\n")


def repo_root(cwd: Path) -> Path:
    return Path(run_git(("rev-parse", "--show-toplevel"), cwd)).resolve()


def staged_paths(root: Path) -> list[str]:
    output = run_git(("diff", "--cached", "--name-only", "--diff-filter=ACMR"), root)
    return [line for line in output.splitlines() if line]


def index_hash(root: Path) -> str:
    return run_git(("write-tree",), root)


def current_branch(root: Path) -> str:
    return run_git(("branch", "--show-current"), root)


def comparison_base(root: Path, explicit: str | None = None) -> str:
    if explicit:
        return explicit
    result = subprocess.run(["git", "rev-parse", "--abbrev-ref", "@{upstream}"], cwd=root, text=True, capture_output=True, check=False)
    if result.returncode == 0:
        return result.stdout.strip()
    head = subprocess.run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd=root, text=True, capture_output=True, check=False)
    candidates = ([head.stdout.strip()] if head.returncode == 0 and head.stdout.strip() else []) + [
        "origin/main", "origin/master", "main", "master", "HEAD^",
    ]
    for candidate in candidates:
        result = subprocess.run(["git", "rev-parse", "--verify", candidate], cwd=root, capture_output=True, check=False)
        if result.returncode == 0:
            return candidate
    return "HEAD"


def git_context(root: Path, base: str | None = None) -> dict[str, str]:
    selected_base = comparison_base(root, base)
    return {
        "branch": current_branch(root),
        "headCommit": run_git(("rev-parse", "HEAD"), root),
        "comparisonBase": selected_base,
        "comparisonBaseCommit": run_git(("rev-parse", selected_base), root),
    }


def context_mismatches(state: dict[str, Any], root: Path) -> list[str]:
    expected = state.get("gitContext")
    if not expected:
        return []
    actual = git_context(root, str(expected.get("comparisonBase") or "HEAD"))
    labels = {"branch": "branch", "headCommit": "HEAD", "comparisonBaseCommit": "comparison base"}
    return [f"{labels[key]} changed ({expected.get(key) or '<none>'} -> {actual.get(key) or '<none>'})" for key in labels if expected.get(key) != actual.get(key)]


def scoped_status(root: Path, scope: Sequence[str]) -> dict[str, str]:
    args = ["status", "--short", "--untracked-files=all", "--", *scope]
    output = run_git(args, root)
    result: dict[str, str] = {}
    for line in output.splitlines():
        if len(line) < 4:
            continue
        code = line[:2]
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        result[path] = code
    return result


def ambiguous_statuses(statuses: dict[str, str]) -> dict[str, str]:
    return {
        path: code
        for path, code in statuses.items()
        if len(code) == 2 and code[0] not in (" ", "?") and code[1] not in (" ", "?")
    }


def diff_check(root: Path, scope: Sequence[str]) -> tuple[bool, str]:
    result = subprocess.run(
        ["git", "diff", "--cached", "--check", "--", *scope],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0, (result.stdout + result.stderr).strip()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise RuntimeError(f"Review state does not exist: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--state", required=True, type=Path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Keep staged review/fix cycles bounded by one explicit contract."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    start = subparsers.add_parser("start", help="Capture the staged review contract.")
    add_common_arguments(start)
    start.add_argument("--scope", action="append", default=[])
    start.add_argument("--acceptance", action="append", default=[])
    start.add_argument("--validation", action="append", default=[])
    start.add_argument("--owner", default="unspecified")
    start.add_argument("--base", help="Comparison base to bind to this review contract.")

    review = subparsers.add_parser("review", help="Begin a full gate-review cycle.")
    add_common_arguments(review)

    finding = subparsers.add_parser("finding", help="Add or update one finding.")
    add_common_arguments(finding)
    finding.add_argument("--id", required=True)
    finding.add_argument("--priority", required=True, choices=("P0", "P1", "P2", "P3"))
    finding.add_argument("--origin", required=True, choices=FINDING_ORIGINS)
    finding.add_argument("--status", required=True, choices=FINDING_STATUSES)
    finding.add_argument("--summary", required=True)

    evidence = subparsers.add_parser("evidence", help="Record build or test evidence.")
    add_common_arguments(evidence)
    evidence.add_argument("--build", choices=EVIDENCE_STATUSES)
    evidence.add_argument("--tests", choices=EVIDENCE_STATUSES)
    evidence.add_argument("--note")

    check = subparsers.add_parser("check", help="Evaluate whether another review or commit is appropriate.")
    add_common_arguments(check)
    check.add_argument("--json", action="store_true")
    return parser


def command_start(args: argparse.Namespace, root: Path) -> int:
    scope = args.scope or staged_paths(root)
    if not scope:
        raise RuntimeError("No staged files found; pass --scope or stage the bounded slice first.")
    state = {
        "schemaVersion": 2,
        "createdAt": now(),
        "repoRoot": str(root),
        "owner": args.owner,
        "gitContext": git_context(root, args.base),
        "scope": sorted(dict.fromkeys(scope)),
        "acceptance": args.acceptance,
        "validation": args.validation,
        "baselineIndexHash": index_hash(root),
        "lastReviewedIndexHash": None,
        "fullReviewCycles": 0,
        "findings": [],
        "evidence": {"build": "pending", "tests": "pending", "notes": []},
    }
    save_state(args.state, state)
    print(f"Created review contract: {args.state}")
    print(f"Scope: {len(state['scope'])} file(s); owner: {state['owner']}")
    return 0


def command_review(args: argparse.Namespace, root: Path) -> int:
    state = load_state(args.state)
    mismatches = context_mismatches(state, root)
    if mismatches:
        raise RuntimeError("Review contract Git context changed: " + "; ".join(mismatches) + ". Start a new contract.")
    ambiguous = ambiguous_statuses(scoped_status(root, state["scope"]))
    if ambiguous:
        details = ", ".join(f"{code} {path}" for path, code in sorted(ambiguous.items()))
        raise RuntimeError(
            "Review target is ambiguous because scoped files have staged and unstaged changes: "
            + details
        )
    if state["fullReviewCycles"] >= MAX_FULL_REVIEW_CYCLES:
        raise RuntimeError(
            "Two full review cycles are already recorded. Verify accepted findings only, "
            "defer P2/P3 cleanup, or start a new review contract."
        )
    if state["fullReviewCycles"] > 0:
        evidence = state["evidence"]
        if evidence["build"] not in ("passed", "not-applicable"):
            raise RuntimeError("Build gate is not satisfied for another full review.")
        if evidence["tests"] not in ("passed", "not-applicable"):
            raise RuntimeError("Test gate is not satisfied for another full review.")
    state["fullReviewCycles"] += 1
    state["lastReviewedIndexHash"] = index_hash(root)
    state["lastReviewAt"] = now()
    save_state(args.state, state)
    print(f"Started full gate review cycle {state['fullReviewCycles']}/{MAX_FULL_REVIEW_CYCLES}.")
    return 0


def command_finding(args: argparse.Namespace) -> int:
    state = load_state(args.state)
    item = {
        "id": args.id,
        "priority": args.priority,
        "kind": "gate" if args.priority in GATE_PRIORITIES else "polish",
        "origin": args.origin,
        "status": args.status,
        "summary": args.summary,
        "updatedAt": now(),
    }
    existing = next((entry for entry in state["findings"] if entry["id"] == args.id), None)
    if existing:
        existing.update(item)
    else:
        state["findings"].append(item)
    save_state(args.state, state)
    print(f"Recorded {args.id}: {item['kind']} / {args.status}")
    return 0


def command_evidence(args: argparse.Namespace) -> int:
    state = load_state(args.state)
    if args.build:
        state["evidence"]["build"] = args.build
    if args.tests:
        state["evidence"]["tests"] = args.tests
    if args.note:
        state["evidence"]["notes"].append({"at": now(), "text": args.note})
    save_state(args.state, state)
    print("Updated validation evidence.")
    return 0


def evaluate(state: dict[str, Any], root: Path) -> dict[str, Any]:
    scope = state["scope"]
    statuses = scoped_status(root, scope)
    ambiguous = ambiguous_statuses(statuses)
    clean_diff, diff_output = diff_check(root, scope)
    current_hash = index_hash(root)
    context_changes = context_mismatches(state, root)
    open_gate = [
        item for item in state["findings"]
        if item["kind"] == "gate" and item["status"] == "open"
    ]
    open_polish = [
        item for item in state["findings"]
        if item["kind"] == "polish" and item["status"] == "open"
    ]
    evidence = state["evidence"]
    gates_pass = (
        not context_changes
        and not ambiguous
        and clean_diff
        and not open_gate
        and evidence["build"] in ("passed", "not-applicable")
        and evidence["tests"] in ("passed", "not-applicable")
    )
    if context_changes:
        verdict = "review contract context changed: start a new contract"
    elif ambiguous:
        verdict = "choose staged or working-tree snapshot before review"
    elif open_gate:
        verdict = "fix accepted P0/P1 findings, then verify those findings only"
    elif state["fullReviewCycles"] >= MAX_FULL_REVIEW_CYCLES and not gates_pass:
        verdict = "split required: start a new contract for additional work"
    elif evidence["build"] not in ("passed", "not-applicable"):
        verdict = "build gate not satisfied"
    elif evidence["tests"] not in ("passed", "not-applicable"):
        verdict = "test gate not satisfied"
    elif not clean_diff:
        verdict = "staged diff check failed"
    elif gates_pass:
        verdict = "commit bounded slice; defer open P2/P3 findings"
    else:
        verdict = "continue within the current contract"
    return {
        "verdict": verdict,
        "readyToCommit": gates_pass,
        "contextMismatches": context_changes,
        "fullReviewCycles": state["fullReviewCycles"],
        "maxFullReviewCycles": MAX_FULL_REVIEW_CYCLES,
        "indexChangedSinceLastReview": bool(
            state["lastReviewedIndexHash"] and current_hash != state["lastReviewedIndexHash"]
        ),
        "ambiguousFiles": [{"path": path, "status": code} for path, code in sorted(ambiguous.items())],
        "diffCheckPassed": clean_diff,
        "diffCheckOutput": diff_output,
        "openGateFindings": open_gate,
        "openPolishFindings": open_polish,
        "evidence": evidence,
    }


def command_check(args: argparse.Namespace, root: Path) -> int:
    report = evaluate(load_state(args.state), root)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Verdict: {report['verdict']}")
        print(f"Full review cycles: {report['fullReviewCycles']}/{report['maxFullReviewCycles']}")
        print(f"Build: {report['evidence']['build']}; tests: {report['evidence']['tests']}")
        print(f"Open gate findings: {len(report['openGateFindings'])}")
        print(f"Open polish findings: {len(report['openPolishFindings'])}")
        for mismatch in report["contextMismatches"]:
            print(f"Context changed: {mismatch}")
        if report["ambiguousFiles"]:
            for item in report["ambiguousFiles"]:
                print(f"Ambiguous: {item['status']} {item['path']}")
    return 0 if report["readyToCommit"] else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = repo_root(Path.cwd())
        if args.command == "start":
            return command_start(args, root)
        if args.command == "review":
            return command_review(args, root)
        if args.command == "finding":
            return command_finding(args)
        if args.command == "evidence":
            return command_evidence(args)
        if args.command == "check":
            return command_check(args, root)
        raise RuntimeError(f"Unsupported command: {args.command}")
    except (RuntimeError, json.JSONDecodeError) as error:
        print(f"review-loop-guard: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
