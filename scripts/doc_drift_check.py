#!/usr/bin/env python3
"""Warn when changed code likely needs a documentation update that is not in the change.

Reads the changed files of a Git change (staged files, staged plus unstaged, or a committed
branch diff), sorts each into a category, finds the owner of changed code from the project
contract's ownership rules, and applies the rules in a drift config: for example "runtime code
changed but the owner's changelog was not touched". It only reports; nothing is edited.

  --project CONTRACT   the project contract (ownership comes from its ownership_rules)
  --config  DRIFT      the drift config: path categories, where owner docs live, and the rules
                       (see docs/tools/doc-drift-check.md)

Only added, copied, modified, and renamed files count: deleting an owner's code does not raise
a warning. Standard library only. Exit 0: no likely drift. Exit 1: warnings. Exit 2: bad usage,
an invalid contract or config, or a Git failure.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support_kit.model import ProjectContract, load_contract  # noqa: E402
from support_kit.routing import owner_matches  # noqa: E402
from support_kit.validation import is_excluded, project_errors  # noqa: E402

OWNER_CONDITIONS = {"code_categories_any", "categories_exactly", "docs_touched", "missing_doc_kind", "untouched_if_exists"}
GLOBAL_CONDITIONS = {"category_changed", "none_touched"}
DEFAULT_UNMAPPED = {
    "warn": "Could not infer an owner for some changed code paths",
    "recommend": ["Unmapped paths: add or correct an ownership rule in the project contract (owner.lookup shows what matches)"],
}
DEFAULT_AMBIGUOUS = {
    "warn": "Some changed code paths match more than one owner",
    "recommend": ["Ambiguous paths: narrow the ownership rules in the project contract so each path has one owner"],
}


class ConfigError(ValueError):
    pass


class GitError(RuntimeError):
    pass


@dataclass(frozen=True)
class Category:
    name: str
    path_prefixes: tuple[str, ...] = ()
    contains: tuple[str, ...] = ()
    suffixes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Rule:
    rule_id: str
    when: dict[str, Any]
    warn: str
    recommend: tuple[str, ...]
    stop: bool = False


@dataclass(frozen=True)
class DriftConfig:
    categories: tuple[Category, ...]
    code_categories: frozenset[str]
    docs_category: str
    owner_docs_root: str
    owner_docs_exclude: frozenset[str]
    case_insensitive_owners: bool
    doc_kinds: dict[str, str]
    list_categories: tuple[str, ...]
    owner_rules: tuple[Rule, ...]
    global_rules: tuple[Rule, ...]
    unmapped: dict[str, Any]
    ambiguous: dict[str, Any]


@dataclass
class Touched:
    name: str
    categories: set[str] = field(default_factory=set)
    code_paths: list[str] = field(default_factory=list)
    doc_paths: list[str] = field(default_factory=list)


def _strings(value: Any, label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"{label} must be a list of non-empty strings")
    return tuple(value)


def _rules(raw: Any, label: str, allowed: set[str], recommendation_only_ok: bool) -> tuple[Rule, ...]:
    rules = []
    for index, item in enumerate(raw or []):
        name = f"{label}[{index}]"
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            raise ConfigError(f"{name} needs a string id")
        when = item.get("when")
        if not isinstance(when, dict) or not when:
            raise ConfigError(f"{name}.when must be a non-empty object")
        unknown = set(when) - allowed
        if unknown:
            raise ConfigError(f"{name}.when has unknown conditions {sorted(unknown)}; known: {sorted(allowed)}")
        for key in ("code_categories_any", "categories_exactly", "none_touched"):
            if key in when:
                _strings(when[key], f"{name}.when.{key}")
        if "docs_touched" in when and not isinstance(when["docs_touched"], bool):
            raise ConfigError(f"{name}.when.docs_touched must be true or false")
        for key in ("missing_doc_kind", "untouched_if_exists", "category_changed"):
            if key in when and (not isinstance(when[key], str) or not when[key]):
                raise ConfigError(f"{name}.when.{key} must be a non-empty string")
        warn = item.get("warn", "")
        if not isinstance(warn, str):
            raise ConfigError(f"{name}.warn must be a string")
        recommend = _strings(item.get("recommend"), f"{name}.recommend")
        if not warn and not recommend:
            raise ConfigError(f"{name} needs a warn message, recommendations, or both")
        rules.append(Rule(item["id"], when, warn, recommend, bool(item.get("stop", False))))
    ids = [rule.rule_id for rule in rules]
    if len(set(ids)) != len(ids):
        raise ConfigError(f"{label} ids must be unique")
    return tuple(rules)


def load_config(path: Path) -> DriftConfig:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ConfigError(f"cannot read config {path}: {error}") from error
    if not isinstance(payload, dict):
        raise ConfigError("config must be a JSON object")
    categories = []
    for index, item in enumerate(payload.get("categories") or []):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
            raise ConfigError(f"categories[{index}] needs a string name")
        categories.append(Category(
            item["name"],
            tuple(p.lower().strip("/") for p in _strings(item.get("path_prefixes"), f"categories[{index}].path_prefixes")),
            tuple(s.lower() for s in _strings(item.get("contains"), f"categories[{index}].contains")),
            tuple(s.lower() for s in _strings(item.get("suffixes"), f"categories[{index}].suffixes")),
        ))
    if not categories:
        raise ConfigError("config needs at least one category")
    code_categories = frozenset(_strings(payload.get("code_categories"), "code_categories"))
    if not code_categories:
        raise ConfigError("code_categories must name at least one category")
    known = {category.name for category in categories}
    for name in (*code_categories, *_strings(payload.get("list_categories"), "list_categories")):
        if name not in known:
            raise ConfigError(f"unknown category {name!r}; declared: {sorted(known)}")
    docs_category = str(payload.get("docs_category") or "docs")
    if docs_category not in known:
        raise ConfigError(f"docs_category {docs_category!r} is not a declared category")
    owner_docs = payload.get("owner_docs")
    if not isinstance(owner_docs, dict) or not isinstance(owner_docs.get("root"), str) or not owner_docs["root"].strip("/"):
        raise ConfigError("owner_docs.root is required (the folder whose subfolders are owners' docs)")
    kinds = payload.get("doc_kinds") or {}
    if not isinstance(kinds, dict) or not all(isinstance(k, str) and isinstance(v, str) and k and v for k, v in kinds.items()):
        raise ConfigError("doc_kinds must map file names to kind names")
    unmapped = payload.get("unmapped") or {}
    ambiguous = payload.get("ambiguous") or {}
    for label, item in (("unmapped", unmapped), ("ambiguous", ambiguous)):
        if not isinstance(item, dict):
            raise ConfigError(f"{label} must be an object")
        _strings(item.get("recommend"), f"{label}.recommend")
    return DriftConfig(
        tuple(categories), code_categories, docs_category, owner_docs["root"].strip("/"),
        frozenset(name.lower() for name in _strings(owner_docs.get("exclude"), "owner_docs.exclude")),
        bool(owner_docs.get("case_insensitive", False)),
        kinds, _strings(payload.get("list_categories"), "list_categories"),
        _rules(payload.get("owner_rules"), "owner_rules", OWNER_CONDITIONS, True),
        _rules(payload.get("global_rules"), "global_rules", GLOBAL_CONDITIONS, True),
        {**DEFAULT_UNMAPPED, **unmapped}, {**DEFAULT_AMBIGUOUS, **ambiguous},
    )


def category_for_path(path: str, config: DriftConfig) -> str:
    lowered = path.replace("\\", "/").lower()
    for category in config.categories:
        if any(lowered == prefix or lowered.startswith(prefix + "/") for prefix in category.path_prefixes):
            return category.name
        if any(token in lowered for token in category.contains):
            return category.name
        if any(lowered.endswith(suffix) for suffix in category.suffixes):
            return category.name
    return "other"


def run_git(root: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    except OSError as error:
        raise GitError(f"cannot run git: {error}") from error
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def changed_files(root: Path, *, worktree: bool, base: str) -> list[str]:
    flags = ["--name-only", "--diff-filter=ACMR"]

    def lines(*args: str) -> set[str]:
        return {line.strip() for line in run_git(root, *args).splitlines() if line.strip()}

    if base:
        if subprocess.run(["git", "rev-parse", "--verify", "--quiet", base], cwd=root, capture_output=True).returncode:
            raise GitError(f"Base ref does not exist: {base}")
        return sorted(lines("diff", *flags, f"{base}...HEAD"))
    paths = lines("diff", "--cached", *flags)
    if worktree:
        paths |= lines("diff", *flags)
    return sorted(paths)


def doc_owner_folder(path: str, config: DriftConfig) -> str | None:
    prefix = config.owner_docs_root + "/"
    if not path.startswith(prefix):
        return None
    remainder = path[len(prefix):]
    if "/" not in remainder:
        return None  # a file directly under the root belongs to no owner
    top = remainder.split("/", 1)[0]
    return None if top.lower() in config.owner_docs_exclude else top


def render(template: str, **values: str) -> str:
    try:
        return template.format(**values)
    except (KeyError, IndexError) as error:
        raise ConfigError(f"unknown placeholder {error} in message {template!r}; use {{owner}}, {{categories}}, {{path}}") from error


def owner_rule_applies(rule: Rule, touched: Touched, root: Path, config: DriftConfig) -> tuple[bool, str]:
    when = rule.when
    kinds = {config.doc_kinds.get(PurePosixPath(path).name, "other") for path in touched.doc_paths}
    untouched_path = ""
    if "code_categories_any" in when and not touched.categories & set(when["code_categories_any"]):
        return False, ""
    if "categories_exactly" in when and touched.categories != set(when["categories_exactly"]):
        return False, ""
    if "docs_touched" in when and bool(touched.doc_paths) != when["docs_touched"]:
        return False, ""
    if "missing_doc_kind" in when and when["missing_doc_kind"] in kinds:
        return False, ""
    if "untouched_if_exists" in when:
        untouched_path = render(when["untouched_if_exists"], owner=touched.name, categories="")
        if not (root / untouched_path).exists() or untouched_path in set(touched.doc_paths):
            return False, ""
    return True, untouched_path


def evaluate(root: Path, paths: Sequence[str], contract: ProjectContract, config: DriftConfig
             ) -> dict[str, Any]:
    systems: dict[str, Touched] = {}
    unmapped: list[str] = []
    ambiguous: dict[str, list[str]] = {}
    listed: dict[str, list[str]] = {name: [] for name in config.list_categories}
    categories_by_path: dict[str, str] = {}
    owners_by_key: dict[str, str] = {}

    def key(name: str) -> str:
        return name.lower() if config.case_insensitive_owners else name

    for path in paths:
        category = category_for_path(path, config)
        categories_by_path[path] = category
        if category in listed:
            listed[category].append(path)
        if category == config.docs_category:
            folder = doc_owner_folder(path, config)
            if folder:
                touched = systems.setdefault(key(folder), Touched(name=folder))
                touched.doc_paths.append(path)
            continue
        if category not in config.code_categories or is_excluded(contract, path):
            continue
        matches = owner_matches(contract, path)
        if not matches:
            unmapped.append(path)
        elif len(matches) > 1:
            ambiguous[path] = sorted(match["owner"] for match in matches)
        else:
            owner = matches[0]["owner"]
            touched = systems.setdefault(key(owner), Touched(name=owner))
            touched.name = owner
            touched.categories.add(category)
            touched.code_paths.append(path)

    warnings: list[str] = []
    recommendations: list[str] = []
    for system_key in sorted(systems):
        touched = systems[system_key]
        if not touched.code_paths:
            continue
        values = {"owner": touched.name, "categories": ", ".join(sorted(touched.categories))}
        for rule in config.owner_rules:
            applies, untouched = owner_rule_applies(rule, touched, root, config)
            if not applies:
                continue
            if rule.warn:
                warnings.append(render(rule.warn, **values, path=untouched))
            recommendations.extend(render(item, **values, path=untouched) for item in rule.recommend)
            if rule.stop:
                break

    touched_set = set(paths)
    for rule in config.global_rules:
        when = rule.when
        if "category_changed" in when and when["category_changed"] not in set(categories_by_path.values()):
            continue
        if "none_touched" in when and any(fnmatch(path, pattern) for path in touched_set for pattern in when["none_touched"]):
            continue
        if rule.warn:
            warnings.append(rule.warn)
        recommendations.extend(rule.recommend)

    for flagged, section in ((unmapped, config.unmapped), (ambiguous, config.ambiguous)):
        if flagged:
            warnings.append(section["warn"])
            recommendations.extend(section.get("recommend") or [])
    return {"systems": systems, "listed": listed, "unmapped": unmapped, "ambiguous": ambiguous,
            "warnings": warnings, "recommendations": list(dict.fromkeys(recommendations))}


def print_report(mode: str, paths: Sequence[str], result: dict[str, Any]) -> None:
    print(f"Doc drift check ({mode})")
    print(f"Changed files: {len(paths)}")
    systems = {key: value for key, value in result["systems"].items() if value.code_paths}
    if systems:
        print("Touched systems:")
        for key in sorted(systems):
            touched = systems[key]
            docs = ", ".join(PurePosixPath(path).name for path in sorted(touched.doc_paths)) if touched.doc_paths else "none"
            print(f"- {touched.name}: code={len(touched.code_paths)} ({', '.join(sorted(touched.categories))}); docs={docs}")
    for category, items in result["listed"].items():
        if items:
            print(f"Touched {category}:")
            for path in sorted(items):
                print(f"- {path}")
    if not result["warnings"]:
        print("No likely doc drift found.")
        return
    print("Warnings:")
    for warning in result["warnings"]:
        print(f"- {warning}")
    if result["recommendations"]:
        print("Recommendations:")
        for item in result["recommendations"]:
            print(f"- {item}")
    if result["unmapped"]:
        print("Unmapped paths:")
        for path in sorted(result["unmapped"]):
            print(f"- {path}")
    if result["ambiguous"]:
        print("Ambiguous paths:")
        for path, owners in sorted(result["ambiguous"].items()):
            print(f"- {path}: {', '.join(owners)}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--project", type=Path, required=True, help="Project contract JSON (supplies ownership).")
    parser.add_argument("--config", type=Path, required=True, help="Drift config JSON (categories, owner docs, rules).")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--staged-only", action="store_true", help="Staged changes (the default).")
    scope.add_argument("--worktree", action="store_true", help="Staged plus unstaged changes.")
    scope.add_argument("--base", default="", metavar="REF", help="Committed changes in REF...HEAD.")
    args = parser.parse_args(argv)
    try:
        contract = load_contract(args.project)
    except (OSError, json.JSONDecodeError) as error:
        print(f"doc-drift-check: could not load project contract: {error}", file=sys.stderr)
        return 2
    errors = project_errors(contract)
    if errors:
        print("doc-drift-check: the project contract is invalid:\n- " + "\n- ".join(errors), file=sys.stderr)
        return 2
    try:
        config = load_config(args.config)
        root = contract.repository_root
        paths = changed_files(root, worktree=args.worktree, base=args.base)
        result = evaluate(root, paths, contract, config) if paths else None
    except (ConfigError, GitError) as error:
        print(f"doc-drift-check: {error}", file=sys.stderr)
        return 2
    mode = f"base compare {args.base}...HEAD" if args.base else "worktree" if args.worktree else "staged"
    if not paths:
        print(f"No changed files found for {args.base}...HEAD." if args.base else
              "No local worktree changes found." if args.worktree else "No staged files found.")
        return 0
    print_report(mode, paths, result)
    return 1 if result["warnings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
