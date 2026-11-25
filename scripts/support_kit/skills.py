from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

from .model import ProjectContract
from .validation import is_safe_skill_name


PROVENANCE = ".support-kit-provenance.json"
CLIENT_DEFAULTS = {
    "codex": Path.home() / ".codex" / "skills",
    "claude": Path.home() / ".claude" / "skills",
    "gemini": Path.home() / ".gemini" / "skills",
    "jetbrains": Path.home() / ".jetbrains" / "engineering-support-kit" / "skills",
    "shell": Path.home() / ".local" / "share" / "engineering-support-kit" / "skills",
}


def kit_root() -> Path:
    return Path(__file__).resolve().parents[2]


def version() -> str:
    return (kit_root() / "VERSION").read_text(encoding="utf-8").strip()


def digest_tree(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == PROVENANCE or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def configured_skills(contract: ProjectContract, client: str) -> list[str]:
    adapter = contract.adapters.get(client, {})
    return list(adapter.get("skills", [])) if adapter.get("enabled", False) else []


def _skill_paths(root: Path, name: str) -> tuple[Path, Path] | None:
    """Return (canonical, installed) paths, or None when the name could escape."""
    if not is_safe_skill_name(name):
        return None
    skills_root = (kit_root() / "skills").resolve()
    canonical = (skills_root / name).resolve()
    installed = (root / name).resolve()
    if not canonical.is_relative_to(skills_root) or not installed.is_relative_to(root.resolve()):
        return None
    return canonical, installed


def install_root(
    contract: ProjectContract, client: str, explicit_target: str | None
) -> Path:
    if explicit_target:
        return Path(explicit_target).expanduser().resolve()
    configured = contract.adapters.get(client, {}).get("install_path")
    if configured:
        return Path(configured).expanduser().resolve()
    return CLIENT_DEFAULTS[client]


def check_skills(
    contract: ProjectContract, client: str, explicit_target: str | None = None
) -> list[dict[str, Any]]:
    root = install_root(contract, client, explicit_target)
    results: list[dict[str, Any]] = []
    for name in configured_skills(contract, client):
        paths = _skill_paths(root, name)
        if paths is None:
            results.append({"skill": name, "status": "invalid-name"})
            continue
        canonical, installed = paths
        canonical_hash = digest_tree(canonical) if canonical.is_dir() else None
        installed_hash = digest_tree(installed) if installed.is_dir() else None
        if canonical_hash is None:
            status = "missing-canonical"
        elif installed_hash is None:
            status = "missing-installed"
        elif canonical_hash != installed_hash:
            status = "drifted"
        else:
            status = "ok"
        results.append(
            {
                "skill": name,
                "status": status,
                "canonical_hash": canonical_hash,
                "installed_hash": installed_hash,
                "target": str(installed),
            }
        )
    return results


def install_skills(
    contract: ProjectContract, client: str, explicit_target: str | None = None
) -> list[dict[str, Any]]:
    root = install_root(contract, client, explicit_target)
    root.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for name in configured_skills(contract, client):
        paths = _skill_paths(root, name)
        if paths is None:
            results.append({"skill": name, "status": "invalid-name"})
            continue
        canonical, target = paths
        if not canonical.is_dir():
            results.append({"skill": name, "status": "missing-canonical"})
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.parent / f".{target.name}.support-kit-staging"
        if staging.exists():
            shutil.rmtree(staging)
        shutil.copytree(canonical, staging)
        canonical_hash = digest_tree(canonical)
        provenance = {
            "schema_version": 1,
            "source": str(canonical),
            "kit_version": version(),
            "content_hash": canonical_hash,
            "client": client,
        }
        (staging / PROVENANCE).write_text(
            json.dumps(provenance, indent=2) + "\n", encoding="utf-8"
        )
        backup = target.parent / f".{target.name}.support-kit-previous"
        if backup.exists():
            shutil.rmtree(backup)
        if target.exists():
            target.rename(backup)
        staging.rename(target)
        if backup.exists():
            shutil.rmtree(backup)
        results.append(
            {
                "skill": name,
                "status": "installed",
                "content_hash": canonical_hash,
                "target": str(target),
            }
        )
    return results

