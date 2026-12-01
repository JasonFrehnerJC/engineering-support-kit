#!/usr/bin/env python3
"""Check a Git branch name against character and prefix rules you supply.

With no `--prefix`, only the character rule applies (lowercase letters,
digits, underscores, periods, slashes). Rules can come from a JSON file such
as {"prefixes": ["user/", "release/"]}. Exit 0 valid, 1 invalid.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Sequence

VALID_CHARACTERS = re.compile(r"^[a-z0-9_/.]+$")


def validation_errors(branch: str, prefixes: Sequence[str] = ()) -> list[str]:
    errors = []
    if not VALID_CHARACTERS.fullmatch(branch):
        errors.append(
            "Branch names may contain only lowercase letters, numbers, underscores, periods, and slashes."
        )
    if prefixes and not branch.startswith(tuple(prefixes)):
        errors.append(f"Branch name must start with one of: {', '.join(prefixes)}")
    return errors


def load_prefixes(path: Path) -> list[str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    prefixes = payload.get("prefixes") if isinstance(payload, dict) else None
    if not isinstance(prefixes, list) or not all(isinstance(item, str) and item for item in prefixes):
        raise ValueError(f"{path}: 'prefixes' must be a list of non-empty strings")
    return prefixes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("branch")
    parser.add_argument("--prefix", action="append", default=[], help="Allowed prefix; repeatable.")
    parser.add_argument("--config", type=Path, help="JSON file with a 'prefixes' list.")
    args = parser.parse_args(argv)
    prefixes = list(args.prefix)
    if args.config:
        try:
            prefixes += load_prefixes(args.config)
        except (OSError, ValueError) as error:
            print(f"branch-name-check: {error}", file=sys.stderr)
            return 2
    errors = validation_errors(args.branch, prefixes)
    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
