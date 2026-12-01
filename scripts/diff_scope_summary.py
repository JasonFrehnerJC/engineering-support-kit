#!/usr/bin/env python3
"""Summarize a branch's diff size by file bucket.

Compares BASE...HEAD (merge-base diff). Buckets come from an optional JSON file
of ordered rules, first match wins:
  {"default": "source", "buckets": [{"name": "tests", "regex": "(^|/)tests?/"}]}
Without one, a neutral built-in set applies. Standard library plus git.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Sequence

DEFAULT_RULES = {
    "default": "source",
    "buckets": [
        {"name": "tests", "regex": r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.[^/]+$"},
        {"name": "docs", "regex": r"(^|/)docs?/|\.(md|rst|txt)$"},
        {"name": "generated", "regex": r"(^|/)(generated|dist|build)/|\.lock$"},
        {"name": "config", "regex": r"\.(json|ya?ml|toml|ini|cfg)$"},
    ],
}


def load_rules(path: Path | None) -> dict:
    if path is None:
        return DEFAULT_RULES
    payload = json.loads(path.read_text(encoding="utf-8"))
    buckets = payload.get("buckets") if isinstance(payload, dict) else None
    if not isinstance(buckets, list) or not all(
        isinstance(item, dict) and item.get("name") and item.get("regex") for item in buckets
    ):
        raise ValueError(f"{path}: 'buckets' must list objects with 'name' and 'regex'")
    return {"default": str(payload.get("default") or "source"), "buckets": buckets}


def bucket_for(path: str, compiled: Sequence[tuple[str, re.Pattern[str]]], default: str) -> str:
    for name, pattern in compiled:
        if pattern.search(path):
            return name
    return default


def parse_numstat(text: str) -> list[tuple[int, int, str]]:
    rows = []
    for line in text.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        added = int(parts[0]) if parts[0].isdigit() else 0  # "-" for binary files
        deleted = int(parts[1]) if parts[1].isdigit() else 0
        rows.append((added, deleted, parts[2]))
    return rows


def summarize(rows: Sequence[tuple[int, int, str]], rules: dict) -> dict[str, dict[str, int]]:
    compiled = [(item["name"], re.compile(item["regex"])) for item in rules["buckets"]]
    totals: dict[str, dict[str, int]] = {}
    for added, deleted, path in rows:
        entry = totals.setdefault(bucket_for(path, compiled, rules["default"]), {"files": 0, "added": 0, "removed": 0})
        entry["files"] += 1
        entry["added"] += added
        entry["removed"] += deleted
    return totals


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("base", help="Base ref to compare against, for example origin/main.")
    parser.add_argument("--config", type=Path, help="JSON bucket rules.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        rules = load_rules(args.config)
        git("rev-parse", "--verify", "--quiet", args.base)
        numstat = git("diff", "--numstat", f"{args.base}...HEAD")
        shortstat = git("diff", "--shortstat", f"{args.base}...HEAD").strip()
    except (OSError, ValueError, RuntimeError, re.error) as error:
        print(f"diff-scope-summary: {error}", file=sys.stderr)
        return 1
    rows = parse_numstat(numstat)
    totals = summarize(rows, rules)
    if args.json:
        print(json.dumps({"base": args.base, "shortstat": shortstat, "buckets": totals}, indent=2))
        return 0
    print(f"Base ref: {args.base}\n\n== Shortstat ==\n{shortstat or 'no changes'}\n\n== By file ==")
    for added, deleted, path in rows:
        print(f"{added}\t{deleted}\t{path}")
    print("\n== Bucket summary ==")
    for name, item in sorted(totals.items()):
        print(
            f"{name:<10} files={item['files']:<4} added={item['added']:<6} "
            f"removed={item['removed']:<6} combined={item['added'] + item['removed']:<6}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
