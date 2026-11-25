from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .commands import (
    owner_lookup,
    project_validate,
    route_resolve,
    routes_validate,
    seam_locate,
    skills_check,
    skills_install,
)
from .model import CLIENTS, envelope, load_contract
from .validation import project_errors


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="support-kit")
    root.add_argument(
        "--project",
        default=".engineering-support-kit/project.contract.json",
        help="Path to the project-owned JSON contract.",
    )
    root.add_argument("--json", action="store_true", help="Emit JSON output.")
    commands = root.add_subparsers(dest="command", required=True)

    commands.add_parser("project.validate")

    route = commands.add_parser("route.resolve")
    route.add_argument("--task", required=True)
    route.add_argument("--path")

    owner = commands.add_parser("owner.lookup")
    owner.add_argument("--value", required=True)

    seam = commands.add_parser("seam.locate")
    seam.add_argument("--query", required=True)
    seam.add_argument("--max-hits", type=int, default=25)

    routes = commands.add_parser("routes.validate")
    routes.add_argument("--base")
    routes.add_argument("--changed-path", action="append", default=[])

    for command in ("skills.check", "skills.install"):
        skill = commands.add_parser(command)
        skill.add_argument("--client", choices=CLIENTS, required=True)
        skill.add_argument("--target")
    return root


def render_text(payload: dict[str, Any]) -> str:
    lines = [
        f"Capability: {payload['capability']}",
        f"Status: {payload['status']}",
    ]
    for warning in payload.get("warnings", []):
        lines.append(f"Warning: {warning}")
    lines.append(json.dumps(payload["result"], indent=2, sort_keys=True))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        contract = load_contract(Path(args.project))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error: could not load project contract: {exc}", file=sys.stderr)
        return 2

    errors = project_errors(contract)
    if args.command == "project.validate":
        payload = project_validate(contract)
    elif errors:
        # Every other command trusts the contract's shape; refuse to run on a
        # contract that failed validation rather than crash or act on it.
        payload = envelope(args.command, "error", {"errors": errors})
    elif args.command == "route.resolve":
        payload = route_resolve(contract, args.task, args.path)
    elif args.command == "owner.lookup":
        payload = owner_lookup(contract, args.value)
    elif args.command == "seam.locate":
        payload = seam_locate(contract, args.query, args.max_hits)
    elif args.command == "routes.validate":
        payload = routes_validate(contract, args.base, args.changed_path)
    elif args.command == "skills.check":
        payload = skills_check(contract, args.client, args.target)
    elif args.command == "skills.install":
        payload = skills_install(contract, args.client, args.target)
    else:
        raise AssertionError(args.command)

    print(json.dumps(payload, indent=2) if args.json else render_text(payload))
    return 0 if payload["status"] in {"ok", "ambiguous", "drift"} else 1

