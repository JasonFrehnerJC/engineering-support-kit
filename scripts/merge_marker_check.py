#!/usr/bin/env python3
"""Find unresolved merge-conflict markers in tracked and untracked text files.

Scope: the whole repository (default), staged files, staged plus unstaged
changes, or files changed against a base ref; optional paths narrow it further.
Exit 0: none found. Exit 1: markers found. Exit 2: invalid usage or git error.
Standard library plus git.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Sequence


def run_git(*args: str) -> list[str]:
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return [line for line in result.stdout.splitlines() if line.strip()]


def matches_filters(path: Path, filters: Sequence[Path]) -> bool:
    if not filters:
        return True
    return any(path == item or item in path.parents for item in filters)


def candidate_files(staged_only: bool, worktree: bool, base: str, filters: Sequence[Path]) -> list[Path]:
    if base:
        names = run_git("diff", "--name-only", f"{base}...HEAD")
    elif worktree:
        names = run_git("diff", "--name-only", "HEAD")
    elif staged_only:
        names = run_git("diff", "--cached", "--name-only")
    else:
        names = run_git("ls-files", "--cached", "--others", "--exclude-standard")
    paths = {Path(name) for name in names}
    return sorted(path for path in paths if path.is_file() and matches_filters(path, filters))


def scan_file(path: Path) -> list[tuple[int, str]]:
    """Return (line number, text) for each marker line; binary files yield none."""
    findings: list[tuple[int, str]] = []
    inside_conflict = False
    try:
        with path.open("r", encoding="utf-8") as handle:
            for number, raw in enumerate(handle, start=1):
                line = raw.rstrip("\n")
                if raw.startswith("<<<<<<<"):
                    inside_conflict = True
                    findings.append((number, line))
                elif raw.startswith("=======") and inside_conflict:
                    findings.append((number, line))
                elif raw.startswith(">>>>>>>"):
                    findings.append((number, line))
                    inside_conflict = False
                elif inside_conflict and raw.startswith("|||||||"):
                    findings.append((number, line))
    except (UnicodeDecodeError, OSError):
        return []
    return findings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--staged-only", action="store_true", help="Scan staged files only.")
    scope.add_argument("--worktree", action="store_true", help="Scan staged plus unstaged changes.")
    scope.add_argument("--base", default="", metavar="REF", help="Scan files changed in REF...HEAD.")
    parser.add_argument("paths", nargs="*", help="Limit the scan to these files or folders.")
    args = parser.parse_args(argv)
    filters = [Path(item) for item in args.paths]
    try:
        paths = candidate_files(args.staged_only, args.worktree, args.base, filters)
    except RuntimeError as error:
        print(f"merge-marker-check: {error}", file=sys.stderr)
        return 2
    mode = f"base compare {args.base}...HEAD" if args.base else "worktree" if args.worktree else "staged" if args.staged_only else "repo"
    if not paths:
        print("No files to scan.")
        return 0
    results = [(path, found) for path in paths if (found := scan_file(path))]
    print(f"Merge marker check ({mode})")
    print(f"Scanned files: {len(paths)}")
    if not results:
        print("No merge markers found.")
        return 0
    print(f"Files with merge markers: {len(results)}")
    for path, found in results:
        print(f"- {path.as_posix()}")
        for number, line in found:
            print(f"  - line {number}: {line}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
