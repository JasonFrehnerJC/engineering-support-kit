#!/usr/bin/env python3
"""Check that files cited in Markdown documents still exist.

You give a regular expression that matches a cited path (for example
`src/[A-Za-z0-9_./-]+\\.(?:py|json)\\b`); every match in a document is resolved against the
repository root and reported when the file is missing. A citation is skipped, not reported,
when its line or the nearest heading above it contains a skip term (default: `branch`,
`deleted`, `removed`, matched as lowercase substrings), or when the whole document carries the
skip marker `<!-- cited-paths-check: skip -->`. A line that starts with `#` counts as a heading
even inside a code fence. Standard library only; it never edits a document.

Exit 0: no missing citations. Exit 1: missing citations found. Exit 2: bad usage or config.
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Sequence

DEFAULT_SKIP_TERMS = ("branch", "deleted", "removed")
DEFAULT_SKIP_MARKER = "<!-- cited-paths-check: skip -->"


class UsageError(Exception):
    pass


def git_root() -> Path:
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.cwd()


def load_config(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise UsageError(f"cannot read config {path}: {error}") from error
    if not isinstance(payload, dict):
        raise UsageError("config must be a JSON object")
    for key in ("default_docs", "skip_terms"):
        value = payload.get(key)
        if value is not None and (not isinstance(value, list) or not all(isinstance(i, str) and i for i in value)):
            raise UsageError(f"{key} must be a list of non-empty strings")
    for key in ("citation_pattern", "skip_marker"):
        value = payload.get(key)
        if value is not None and (not isinstance(value, str) or not value):
            raise UsageError(f"{key} must be a non-empty string")
    return payload


def expand_docs(inputs: Sequence[str]) -> list[Path]:
    docs: list[Path] = []
    for raw in inputs:
        if any(char in raw for char in "*?[]"):
            matches = [Path(item) for item in sorted(glob.glob(raw))]
        else:
            matches = [Path(raw)]
        if not matches:
            raise UsageError(f"Doc not found: {raw}")
        for match in matches:
            if match.is_dir():
                docs.extend(sorted(path for path in match.rglob("*.md") if path.is_file()))
            elif match.is_file():
                docs.append(match)
            else:
                raise UsageError(f"Doc not found: {raw}")
    unique: dict[str, Path] = {}
    for doc in docs:
        unique.setdefault(str(doc), doc)
    return list(unique.values())


def check_documents(docs: Sequence[Path], pattern: re.Pattern[str], root: Path, skip_terms: Sequence[str],
                    skip_marker: str) -> tuple[int, int, list[str]]:
    """Return (citations checked, citations skipped, missing entries as `doc:line: path`)."""
    missing: list[str] = []
    skipped = checked = 0
    for doc in docs:
        text = doc.read_text(encoding="utf-8")
        skip_doc = skip_marker in text
        heading = ""
        for line_number, line in enumerate(text.splitlines(), start=1):
            if line.startswith("#"):
                heading = line.lower()
            cited_paths = dict.fromkeys(match.group(0) for match in pattern.finditer(line))
            for cited in cited_paths:
                checked += 1
                if (root / cited).exists():
                    continue
                context = f"{line.lower()} {heading}"
                if skip_doc or any(term in context for term in skip_terms):
                    skipped += 1
                    continue
                missing.append(f"{doc.as_posix()}:{line_number}: {cited}")
    return checked, skipped, missing


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("docs", nargs="*", help="Documents, folders (every *.md below), or globs to check.")
    parser.add_argument("--config", type=Path, help="JSON config: citation_pattern, default_docs, skip_terms, skip_marker.")
    parser.add_argument("--pattern", help="Regular expression that matches a cited path (required, here or in the config).")
    parser.add_argument("--root", type=Path, help="Directory citations are resolved against (default: the Git top level).")
    parser.add_argument("--skip-term", action="append", default=None, metavar="TERM",
                        help="Skip citations whose line or heading contains TERM; repeatable. "
                             f"Default: {', '.join(DEFAULT_SKIP_TERMS)}.")
    parser.add_argument("--skip-marker", help=f"Skip a whole document that contains this text (default: {DEFAULT_SKIP_MARKER}).")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config) if args.config else {}
        pattern_text = args.pattern or config.get("citation_pattern")
        if not pattern_text:
            raise UsageError("no citation pattern; pass --pattern or set citation_pattern in the config")
        try:
            pattern = re.compile(pattern_text)
        except re.error as error:
            raise UsageError(f"bad citation pattern: {error}") from error
        skip_terms = [term.lower() for term in (args.skip_term if args.skip_term is not None
                                                else config.get("skip_terms", DEFAULT_SKIP_TERMS))]
        skip_marker = args.skip_marker or config.get("skip_marker") or DEFAULT_SKIP_MARKER
        inputs = list(args.docs) or list(config.get("default_docs") or [])
        if not inputs:
            raise UsageError("no documents given and the config lists no default_docs")
        root = (args.root or git_root()).resolve()
        if not root.is_dir():
            raise UsageError(f"root is not a directory: {root}")
        docs = expand_docs(inputs)
        checked, skipped, missing = check_documents(docs, pattern, root, skip_terms, skip_marker)
    except UsageError as error:
        print(f"doc-cited-paths-check: {error}", file=sys.stderr)
        return 2
    except (OSError, UnicodeDecodeError) as error:
        print(f"doc-cited-paths-check: cannot read a document: {error}", file=sys.stderr)
        return 2
    print(f"Cited path check: {len(docs)} doc(s), {checked} citation(s), {skipped} skipped as branch-only or removed")
    if not missing:
        print("No missing cited paths found.")
        return 0
    print("Missing cited paths:")
    for entry in missing:
        print(f"- {entry}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
