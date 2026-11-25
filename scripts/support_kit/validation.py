from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .model import (
    BOUNDARY_KEYS,
    CLIENTS,
    SEARCH_KEYS,
    SKILL_NAME_PATTERN,
    SOURCE_KEYS,
    ProjectContract,
)

STOP_WORDS = {
    "a",
    "an",
    "and",
    "for",
    "in",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
}


def _is_relative_safe_path(value: str) -> bool:
    path = Path(value)
    return bool(value) and not path.is_absolute() and ".." not in path.parts


def is_safe_skill_name(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(SKILL_NAME_PATTERN, value) is not None


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _strings(value: Any) -> list[str]:
    """Return the string items of a list, ignoring anything malformed.

    Type errors are reported by the per-field checks; later cross-field checks
    use this so a malformed contract yields errors instead of a crash.
    """
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _prefix_match(path: str, prefix: str) -> bool:
    path = path.replace("\\", "/").strip("/")
    prefix = prefix.replace("\\", "/").strip("/")
    return path == prefix or path.startswith(f"{prefix}/")


def project_errors(contract: ProjectContract) -> list[str]:
    data = contract.data
    errors: list[str] = []
    required = {
        "schema_version",
        "project",
        "sources",
        "ownership_rules",
        "search",
        "actions",
        "boundaries",
        "adapters",
    }
    missing = sorted(required - data.keys())
    errors.extend(f"missing top-level field: {name}" for name in missing)
    if missing:
        return errors

    if data["schema_version"] != 1:
        errors.append(f"unsupported schema_version: {data['schema_version']!r}")

    project = data["project"]
    if not isinstance(project, dict):
        errors.append("project must be an object")
    else:
        for key in ("id", "name", "repository_root"):
            if not isinstance(project.get(key), str) or not project[key].strip():
                errors.append(f"project.{key} must be a non-empty string")
        root_value = project.get("repository_root")
        if isinstance(root_value, str) and Path(root_value).is_absolute():
            errors.append("project.repository_root must be repository-relative")

    sources = data["sources"]
    if not isinstance(sources, dict):
        errors.append("sources must be an object")
    else:
        for key in SOURCE_KEYS:
            if key not in sources:
                errors.append(f"missing sources.{key}")
            elif not _is_string_list(sources[key]):
                errors.append(f"sources.{key} must be a string array")

    search = data["search"]
    if not isinstance(search, dict):
        errors.append("search must be an object")
    else:
        for key in SEARCH_KEYS:
            if key not in search:
                errors.append(f"missing search.{key}")
            elif not _is_string_list(search[key]):
                errors.append(f"search.{key} must be a string array")

    boundaries = data["boundaries"]
    if not isinstance(boundaries, dict):
        errors.append("boundaries must be an object")
    else:
        for key in BOUNDARY_KEYS:
            if key not in boundaries:
                errors.append(f"missing boundaries.{key}")
            elif not _is_string_list(boundaries[key]):
                errors.append(f"boundaries.{key} must be a string array")

    rules = data["ownership_rules"]
    if not isinstance(rules, list):
        errors.append("ownership_rules must be an array")
    else:
        owners: set[str] = set()
        prefixes: dict[str, str] = {}
        for index, rule in enumerate(rules):
            location = f"ownership_rules[{index}]"
            if not isinstance(rule, dict):
                errors.append(f"{location} must be an object")
                continue
            owner = rule.get("owner")
            if not isinstance(owner, str) or not owner.strip():
                errors.append(f"{location}.owner must be a non-empty string")
            elif owner in owners:
                errors.append(f"duplicate owner rule: {owner}")
            else:
                owners.add(owner)
            for key in ("path_prefixes", "contains", "sources"):
                if not _is_string_list(rule.get(key)):
                    errors.append(f"{location}.{key} must be a string array")
            for prefix in _strings(rule.get("path_prefixes")):
                normalized = prefix.replace("\\", "/").strip("/").lower()
                prior = prefixes.get(normalized)
                if prior and prior != owner:
                    errors.append(
                        f"ownership prefix {prefix!r} is assigned to both {prior!r} and {owner!r}"
                    )
                prefixes[normalized] = owner

    if not isinstance(data["actions"], dict):
        errors.append("actions must be an object")
    else:
        for group, actions in data["actions"].items():
            if not isinstance(actions, list):
                errors.append(f"actions.{group} must be an array")
                continue
            seen: set[str] = set()
            for index, action in enumerate(actions):
                location = f"actions.{group}[{index}]"
                if not isinstance(action, dict):
                    errors.append(f"{location} must be an object")
                    continue
                for key in ("id", "description", "command"):
                    if not isinstance(action.get(key), str):
                        errors.append(f"{location}.{key} must be a string")
                action_id = action.get("id")
                if not isinstance(action_id, str):
                    continue
                if action_id in seen:
                    errors.append(f"duplicate action id in {group}: {action_id}")
                seen.add(action_id)

    if not isinstance(data["adapters"], dict):
        errors.append("adapters must be an object")
    else:
        for name, adapter in data["adapters"].items():
            if name not in CLIENTS:
                errors.append(f"unsupported adapter: {name}")
            if not isinstance(adapter, dict):
                errors.append(f"adapters.{name} must be an object")
                continue
            if "enabled" in adapter and not isinstance(adapter["enabled"], bool):
                errors.append(f"adapters.{name}.enabled must be boolean")
            if "skills" in adapter and not _is_string_list(adapter["skills"]):
                errors.append(f"adapters.{name}.skills must be a string array")
            elif "skills" in adapter:
                for skill in adapter["skills"]:
                    if not is_safe_skill_name(skill):
                        errors.append(f"adapters.{name}.skills contains unsafe skill name: {skill!r}")

    path_values: list[tuple[str, str]] = []
    if isinstance(sources, dict):
        for key in SOURCE_KEYS:
            for value in _strings(sources.get(key)):
                path_values.append((f"sources.{key}", value))
    if isinstance(search, dict):
        for key in ("code_roots", "documentation_roots"):
            for value in _strings(search.get(key)):
                path_values.append((f"search.{key}", value))
    if isinstance(boundaries, dict):
        for key in BOUNDARY_KEYS:
            for value in _strings(boundaries.get(key)):
                path_values.append((f"boundaries.{key}", value))
    if isinstance(rules, list):
        for index, rule in enumerate(rules):
            if not isinstance(rule, dict):
                continue
            for key in ("path_prefixes", "sources"):
                for value in _strings(rule.get(key)):
                    path_values.append((f"ownership_rules[{index}].{key}", value))

    for location, value in path_values:
        if not _is_relative_safe_path(value):
            errors.append(f"{location} contains unsafe or absolute path: {value!r}")

    prohibited = _strings(boundaries.get("prohibited_paths")) if isinstance(boundaries, dict) else []
    for location, value in path_values:
        if location.startswith("boundaries."):
            continue
        for blocked in prohibited:
            if _prefix_match(value, blocked):
                errors.append(f"{location} routes into prohibited path: {value!r}")

    if contract.repository_root.exists():
        declared_sources: list[str] = []
        if isinstance(sources, dict):
            for key in SOURCE_KEYS:
                declared_sources.extend(_strings(sources.get(key)))
        if isinstance(rules, list):
            for rule in rules:
                if isinstance(rule, dict):
                    declared_sources.extend(_strings(rule.get("sources")))
        for value in sorted(set(declared_sources)):
            if not (contract.repository_root / value).exists():
                errors.append(f"declared source does not exist: {value}")
    else:
        errors.append(f"repository root does not exist: {contract.repository_root}")

    return errors


def is_excluded(contract: ProjectContract, relative_path: str) -> bool:
    normalized = relative_path.replace("\\", "/").strip("/")
    for value in contract.search.get("exclude", []):
        parts = normalized.split("/")
        if value in parts or _prefix_match(normalized, value):
            return True
    for key in BOUNDARY_KEYS:
        for value in contract.boundaries.get(key, []):
            if _prefix_match(normalized, value):
                return True
    return False


def source_paths(contract: ProjectContract) -> list[tuple[str, str]]:
    values: list[tuple[str, str]] = []
    for role in SOURCE_KEYS:
        values.extend((role, path) for path in contract.sources.get(role, []))
    return values


def tokenize(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", value.lower())
        if token not in STOP_WORDS
    }
