from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from .model import ProjectContract, envelope
from .routing import locate_seam, owner_matches, resolve_routes
from .skills import check_skills, install_skills
from .validation import is_excluded, project_errors, source_paths


def project_validate(contract: ProjectContract) -> dict[str, Any]:
    errors = project_errors(contract)
    return envelope(
        "project.validate",
        "error" if errors else "ok",
        {"errors": errors, "repository_root": str(contract.repository_root)},
    )


def route_resolve(
    contract: ProjectContract, task: str, path_context: str | None
) -> dict[str, Any]:
    errors = project_errors(contract)
    if errors:
        return envelope("route.resolve", "error", {"errors": errors})
    owners = owner_matches(contract, path_context or task)
    routes = resolve_routes(contract, task, path_context)
    warnings = []
    if not owners:
        warnings.append("no ownership rule matched")
    if not routes:
        warnings.append("no eligible project routes were declared")
    return envelope(
        "route.resolve",
        "ok",
        {"owners": owners, "routes": routes},
        evidence=[{"task": task, "path": path_context}],
        warnings=warnings,
    )


def owner_lookup(contract: ProjectContract, value: str) -> dict[str, Any]:
    matches = owner_matches(contract, value)
    status = "ambiguous" if len(matches) > 1 else "ok"
    warnings = ["no ownership rule matched"] if not matches else []
    return envelope(
        "owner.lookup",
        status,
        {"query": value, "matches": matches},
        warnings=warnings,
    )


def seam_locate(
    contract: ProjectContract, query: str, max_hits: int
) -> dict[str, Any]:
    hits = locate_seam(contract, query, max_hits)
    return envelope(
        "seam.locate",
        "ok",
        {"query": query, "hits": hits},
        warnings=[] if hits else ["no seam evidence found"],
    )


def _changed_paths(contract: ProjectContract, base: str | None) -> tuple[list[str], list[str]]:
    if not base:
        return [], []
    result = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"],
        cwd=contract.repository_root,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return [], [result.stderr.strip() or f"git diff failed for base {base}"]
    return [line for line in result.stdout.splitlines() if line], []


def routes_validate(
    contract: ProjectContract,
    base: str | None,
    explicit_changed: list[str],
) -> dict[str, Any]:
    errors = project_errors(contract)
    warnings: list[str] = []
    changed, git_errors = _changed_paths(contract, base)
    errors.extend(git_errors)
    changed.extend(explicit_changed)
    changed = sorted(set(changed))
    uncovered: list[str] = []
    ambiguous: list[dict[str, Any]] = []
    for relative in changed:
        if is_excluded(contract, relative):
            continue
        matches = owner_matches(contract, relative)
        if not matches:
            uncovered.append(relative)
        elif len(matches) > 1:
            ambiguous.append({"path": relative, "owners": [m["owner"] for m in matches]})
    if uncovered:
        errors.extend(f"changed path has no owner route: {path}" for path in uncovered)
    if ambiguous:
        errors.extend(
            f"changed path has ambiguous owners: {item['path']}"
            for item in ambiguous
        )
    return envelope(
        "routes.validate",
        "error" if errors else "ok",
        {
            "errors": errors,
            "changed_paths": changed,
            "uncovered": uncovered,
            "ambiguous": ambiguous,
        },
        warnings=warnings,
    )


def skills_check(
    contract: ProjectContract, client: str, target: str | None
) -> dict[str, Any]:
    results = check_skills(contract, client, target)
    bad = [item for item in results if item["status"] != "ok"]
    return envelope(
        "skills.check",
        "drift" if bad else "ok",
        {"client": client, "skills": results},
    )


def skills_install(
    contract: ProjectContract, client: str, target: str | None
) -> dict[str, Any]:
    results = install_skills(contract, client, target)
    bad = [item for item in results if item["status"] != "installed"]
    return envelope(
        "skills.install",
        "error" if bad else "ok",
        {"client": client, "skills": results},
    )

