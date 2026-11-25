from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SOURCE_KEYS = (
    "orientation",
    "architecture",
    "ownership",
    "current_state",
    "active_work",
    "open_questions",
    "build_and_test",
    "constraints",
)

BOUNDARY_KEYS = ("private_paths", "generated_paths", "prohibited_paths")
SEARCH_KEYS = ("code_roots", "documentation_roots", "exclude")
CLIENTS = ("codex", "claude", "gemini", "jetbrains", "shell")

# A skill name is one or more slash-separated segments that each start with a
# letter or digit, so it can never be empty, absolute, or contain "..".
SKILL_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$"


@dataclass(frozen=True)
class ProjectContract:
    manifest_path: Path
    repository_root: Path
    data: dict[str, Any]

    @property
    def sources(self) -> dict[str, list[str]]:
        return self.data["sources"]

    @property
    def ownership_rules(self) -> list[dict[str, Any]]:
        return self.data["ownership_rules"]

    @property
    def search(self) -> dict[str, list[str]]:
        return self.data["search"]

    @property
    def boundaries(self) -> dict[str, list[str]]:
        return self.data["boundaries"]

    @property
    def adapters(self) -> dict[str, dict[str, Any]]:
        return self.data["adapters"]


def load_contract(path: Path) -> ProjectContract:
    manifest_path = path.resolve()
    with manifest_path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        data = {}
    project = data.get("project")
    root_value = project.get("repository_root") if isinstance(project, dict) else None
    # A malformed root is reported by project_errors; fall back so loading never crashes.
    root_candidate = Path(root_value if isinstance(root_value, str) and root_value else ".")
    if root_candidate.is_absolute():
        repository_root = root_candidate.resolve()
    else:
        repository_root = (manifest_path.parent / root_candidate).resolve()
    return ProjectContract(manifest_path, repository_root, data)


def envelope(
    capability: str,
    status: str,
    result: Any,
    *,
    evidence: list[Any] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "contract_version": 1,
        "capability": capability,
        "status": status,
        "evidence": evidence or [],
        "warnings": warnings or [],
        "result": result,
    }

