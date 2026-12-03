#!/usr/bin/env python3
"""Check a project's support-kit configuration pack against its manifest.

A pack is a folder of JSON configuration files, usually
`.engineering-support-kit/`, plus a `pack.manifest.json` that lists each file,
the kit tool that reads it, and what it restores. The check reads only. It
confirms every listed file exists and has the shape its tool expects, that each
entry says how to verify it, and that no JSON file in the pack is unlisted.

Exit 0: pack is complete. Exit 1: problems found. Exit 2: bad usage.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

KIT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_NAME = "pack.manifest.json"

Problems = list[str]


def _is_str_list(value: Any, *, allow_empty: bool = True) -> bool:
    return (
        isinstance(value, list)
        and (allow_empty or bool(value))
        and all(isinstance(item, str) and item for item in value)
    )


def _regex_problem(value: Any, label: str) -> Problems:
    if not isinstance(value, str) or not value:
        return [f"{label} must be a non-empty string"]
    try:
        re.compile(value)
    except re.error as error:
        return [f"{label} is not a valid regular expression: {error}"]
    return []


def _object(payload: Any) -> Problems:
    return [] if isinstance(payload, dict) else ["top level must be a JSON object"]


def _entries(payload: dict, key: str, required: Sequence[str]) -> tuple[list[dict], Problems]:
    items = payload.get(key)
    if not isinstance(items, list) or not items:
        return [], [f"`{key}` must be a non-empty list"]
    problems: Problems = []
    good: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            problems.append(f"`{key}[{index}]` must be an object")
            continue
        for field in required:
            if not item.get(field):
                problems.append(f"`{key}[{index}].{field}` is required")
        ident = item.get("id") or item.get("name")
        if isinstance(ident, str):
            if ident in seen:
                problems.append(f"`{key}` has a duplicate entry `{ident}`")
            seen.add(ident)
        good.append(item)
    return good, problems


def validate_doc_drift(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    categories, found = _entries(payload, "categories", ["name"])
    problems += found
    names = {item.get("name") for item in categories}
    code = payload.get("code_categories")
    if not _is_str_list(code, allow_empty=False):
        problems.append("`code_categories` must be a non-empty list of names")
    else:
        problems += [f"`code_categories` names unknown category `{c}`" for c in code if c not in names]
    docs = payload.get("owner_docs")
    if not isinstance(docs, dict) or not isinstance(docs.get("root"), str) or not docs["root"]:
        problems.append("`owner_docs.root` is required")
    for key in ("owner_rules", "global_rules"):
        for index, rule in enumerate(payload.get(key, []), start=1):
            if not isinstance(rule, dict) or not rule.get("id") or not isinstance(rule.get("when"), dict) \
                    or not (rule.get("warn") or rule.get("recommend")):
                problems.append(f"`{key}[{index}]` needs `id`, `when`, and `warn` or `recommend`")
    return problems


def validate_cited_paths(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    if "citation_pattern" in payload:
        problems += _regex_problem(payload["citation_pattern"], "`citation_pattern`")
    if "default_docs" in payload and not _is_str_list(payload["default_docs"]):
        problems.append("`default_docs` must be a list of strings")
    if "skip_terms" in payload and not _is_str_list(payload["skip_terms"]):
        problems.append("`skip_terms` must be a list of strings")
    return problems


def validate_doc_style(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    _, found = _entries(payload, "families", ["id", "paths"])
    problems += found
    for index, family in enumerate(payload.get("families") or [], start=1):
        if isinstance(family, dict) and not _is_str_list(family.get("paths"), allow_empty=False):
            problems.append(f"`families[{index}].paths` must be a non-empty list of patterns")
    return problems


def validate_template_conformance(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    if "template_filename_regex" in payload:
        problems += _regex_problem(payload["template_filename_regex"], "`template_filename_regex`")
    families, found = _entries(payload, "families", ["id", "template_paths"])
    problems += found
    for index, family in enumerate(families, start=1):
        if not _is_str_list(family.get("template_paths", []), allow_empty=False):
            problems.append(f"`families[{index}].template_paths` must be a non-empty list")
    return problems


def validate_branch_names(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    if not _is_str_list(payload.get("prefixes"), allow_empty=False):
        problems.append("`prefixes` must be a non-empty list of strings")
    return problems


def validate_diff_buckets(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    if not isinstance(payload.get("default"), str) or not payload["default"]:
        problems.append("`default` bucket name is required")
    buckets, found = _entries(payload, "buckets", ["name", "regex"])
    problems += found
    for index, bucket in enumerate(buckets, start=1):
        if bucket.get("regex"):
            problems += _regex_problem(bucket["regex"], f"`buckets[{index}].regex`")
    return problems


def validate_rollup(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    for field in ("title", "output"):
        if not isinstance(payload.get(field), str) or not payload[field]:
            problems.append(f"`{field}` is required")
    _, found = _entries(payload, "sources", ["path"])
    return problems + found


def validate_project_contract(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    if not isinstance(payload.get("schema_version"), int):
        problems.append("`schema_version` must be an integer")
    project = payload.get("project")
    if not isinstance(project, dict) or not project.get("id"):
        problems.append("`project.id` is required")
    if not isinstance(payload.get("sources"), dict):
        problems.append("`sources` must be an object")
    return problems


def validate_session_project(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    if not isinstance(payload.get("schema_version"), int):
        problems.append("`schema_version` must be an integer")
    return problems


def validate_session_monitor(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    if "state_root" in payload and not (isinstance(payload["state_root"], str) and payload["state_root"]):
        problems.append("`state_root` must be a non-empty string")
    if "monitor_scripts" in payload and not _is_str_list(payload["monitor_scripts"]):
        problems.append("`monitor_scripts` must be a list of strings")
    return problems


def validate_review_loop(payload: Any, root: Path) -> Problems:
    """Project defaults an agent or hook passes to review_loop_guard.py as flags."""
    problems = _object(payload)
    if problems:
        return problems
    for key in ("state_path", "owner", "base"):
        if key in payload and not (isinstance(payload[key], str) and payload[key]):
            problems.append(f"`{key}` must be a non-empty string")
    for key in ("scope", "acceptance", "validation"):
        if key in payload and not _is_str_list(payload[key]):
            problems.append(f"`{key}` must be a list of non-empty strings")
    if not payload.get("state_path"):
        problems.append("`state_path` is required")
    return problems


MIRO_SELECTORS = ("title", "heading", "index", "line")


def validate_miro_boards(payload: Any, root: Path) -> Problems:
    """Board and diagram defaults an agent passes to miro_mermaid_helper.py as flags."""
    problems = _object(payload)
    if problems:
        return problems
    default = payload.get("board_url")
    if default is not None and not _miro_url(default):
        problems.append("`board_url` must be an https://miro.com/app/board/ URL")
    diagrams = payload.get("diagrams", [])
    if not isinstance(diagrams, list):
        return problems + ["`diagrams` must be a list"]
    for position, entry in enumerate(diagrams, 1):
        label = f"diagrams[{position}]"
        if not isinstance(entry, dict):
            problems.append(f"{label} must be an object")
            continue
        if not (isinstance(entry.get("file"), str) and entry["file"]):
            problems.append(f"{label}.file must be a non-empty string")
        chosen = [key for key in MIRO_SELECTORS if key in entry]
        if len(chosen) != 1:
            problems.append(f"{label} needs exactly one of {', '.join(MIRO_SELECTORS)}")
        elif chosen[0] in ("title", "heading") and not (isinstance(entry[chosen[0]], str) and entry[chosen[0]]):
            problems.append(f"{label}.{chosen[0]} must be a non-empty string")
        elif chosen[0] in ("index", "line") and not (isinstance(entry[chosen[0]], int) and not isinstance(entry[chosen[0]], bool) and entry[chosen[0]] >= 1):
            problems.append(f"{label}.{chosen[0]} must be a positive integer")
        if "board_url" in entry and not _miro_url(entry["board_url"]):
            problems.append(f"{label}.board_url must be an https://miro.com/app/board/ URL")
        if not default and "board_url" not in entry:
            problems.append(f"{label} has no board_url and the pack has no default `board_url`")
    return problems


def _miro_url(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("https://miro.com/app/board/")


def validate_session_categories(payload: Any, root: Path) -> Problems:
    problems = _object(payload)
    if problems:
        return problems
    _, found = _entries(payload, "categories", ["name"])
    return problems + found


def validate_governance_policy(payload: Any, root: Path, *, path: Path | None = None) -> Problems:
    """Delegate to the policy engine's own check so the rules stay in one place."""
    problems = _object(payload)
    if problems or path is None:
        return problems
    engine = KIT_ROOT / "governance" / "governance_policy.py"
    if not engine.is_file():
        return [f"policy engine not found at {engine}"]
    result = subprocess.run(
        [sys.executable, str(engine), "--check", "--policy", str(path)],
        capture_output=True, text=True, check=False, timeout=60,
    )
    if result.returncode != 0:
        detail = (result.stdout + result.stderr).strip().splitlines()
        return [f"policy check failed: {detail[-1] if detail else 'no output'}"]
    return []


# kind -> (kit-relative tool that reads the file, validator)
KINDS: dict[str, tuple[str, Callable[..., Problems]]] = {
    "doc-drift": ("scripts/doc_drift_check.py", validate_doc_drift),
    "cited-paths": ("scripts/doc_cited_paths_check.py", validate_cited_paths),
    "doc-style": ("scripts/doc_style_check.py", validate_doc_style),
    "template-conformance": ("scripts/template_conformance_check.py", validate_template_conformance),
    "branch-names": ("scripts/branch_name_check.py", validate_branch_names),
    "diff-buckets": ("scripts/diff_scope_summary.py", validate_diff_buckets),
    "rollup": ("scripts/markdown_rollup.py", validate_rollup),
    "project-contract": ("scripts/support_kit/commands.py", validate_project_contract),
    "session-monitor": ("session_support/session_monitor.py", validate_session_monitor),
    "session-project": ("session_support/session_monitor.py", validate_session_project),
    "review-loop": ("scripts/review_loop_guard.py", validate_review_loop),
    "miro-boards": ("scripts/miro_mermaid_helper.py", validate_miro_boards),
    "session-categories": ("session_support/session_monitor.py", validate_session_categories),
    "governance-policy": ("governance/governance_policy.py", validate_governance_policy),
}


def load_json(path: Path) -> tuple[Any, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except OSError as error:
        return None, f"cannot read: {error.strerror or error}"
    except json.JSONDecodeError as error:
        return None, f"invalid JSON: {error}"


def check_manifest_shape(manifest: Any) -> Problems:
    if not isinstance(manifest, dict):
        return [f"{MANIFEST_NAME}: top level must be a JSON object"]
    problems: Problems = []
    if manifest.get("schema_version") != 1:
        problems.append(f"{MANIFEST_NAME}: `schema_version` must be 1")
    if not isinstance(manifest.get("files"), list) or not manifest["files"]:
        problems.append(f"{MANIFEST_NAME}: `files` must be a non-empty list")
    for key in ("retained_in_project", "known_losses"):
        items = manifest.get(key)
        if not isinstance(items, list):
            problems.append(f"{MANIFEST_NAME}: `{key}` must be a list (empty if there is nothing to record)")
            continue
        for index, item in enumerate(items, start=1):
            if not isinstance(item, dict) or not item.get("item") or not item.get("note"):
                problems.append(f"{MANIFEST_NAME}: `{key}[{index}]` needs `item` and `note`")
    return problems


def check_pack(pack: Path, kit_root: Path = KIT_ROOT) -> Problems:
    manifest, error = load_json(pack / MANIFEST_NAME)
    if error:
        return [f"{MANIFEST_NAME}: {error}"]
    problems = check_manifest_shape(manifest)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        return problems
    listed: set[Path] = set()
    for index, entry in enumerate(manifest["files"], start=1):
        label = f"files[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{label}: must be an object")
            continue
        rel = entry.get("path")
        kind = entry.get("kind")
        if not isinstance(rel, str) or not rel:
            problems.append(f"{label}: `path` is required")
            continue
        label = rel
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            problems.append(f"{label}: path must stay inside the pack")
            continue
        if kind not in KINDS:
            problems.append(f"{label}: unknown kind `{kind}` (known: {', '.join(sorted(KINDS))})")
            continue
        for field in ("restores", "parity"):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                problems.append(f"{label}: `{field}` must say what this file restores and how to verify it")
        tool, validator = KINDS[kind]
        if not (kit_root / tool).exists():
            problems.append(f"{label}: kit tool `{tool}` for kind `{kind}` is missing")
        target = pack / rel
        listed.add(target.resolve())
        if not target.is_file():
            problems.append(f"{label}: file is missing")
            continue
        payload, error = load_json(target)
        if error:
            problems.append(f"{label}: {error}")
            continue
        if validator is validate_governance_policy:
            found = validator(payload, pack, path=target)
        else:
            found = validator(payload, pack)
        problems += [f"{label}: {message}" for message in found]
    for extra in sorted(pack.rglob("*.json")):
        if extra.name == MANIFEST_NAME or extra.resolve() in listed:
            continue
        problems.append(f"{extra.relative_to(pack)}: JSON file is not listed in {MANIFEST_NAME}")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pack", type=Path, default=Path(".engineering-support-kit"),
                        help="Folder holding pack.manifest.json (default: .engineering-support-kit).")
    args = parser.parse_args(argv)
    if not args.pack.is_dir():
        print(f"config-pack-check: not a folder: {args.pack}", file=sys.stderr)
        return 2
    problems = check_pack(args.pack)
    if problems:
        print(f"Config pack: {len(problems)} problem(s)")
        for message in problems:
            print(f"- {message}")
        return 1
    print("Config pack: complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
