from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .model import ProjectContract
from .validation import is_excluded, source_paths, tokenize


_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


def words(value: str) -> list[str]:
    """Split text, paths, snake_case, and CamelCase into lowercase words."""
    return [word.lower() for word in _WORD_RE.findall(value)]


def _word_matches(term: str, word: str) -> bool:
    return word in (term, f"{term}s", f"{term}es")


def contains_term(value_words: list[str], term: str) -> bool:
    """Return whether the term's words appear as a run of whole words.

    "widget" matches "widget_service.py", "WidgetService", and "widgets/", but
    "ui" does not match "build". A simple plural suffix is accepted.
    """
    term_words = words(term)
    if not term_words:
        return False
    width = len(term_words)
    return any(
        all(_word_matches(term_word, value_words[start + offset]) for offset, term_word in enumerate(term_words))
        for start in range(len(value_words) - width + 1)
    )


def owner_matches(contract: ProjectContract, value: str) -> list[dict[str, Any]]:
    normalized = value.replace("\\", "/").strip("/").lower()
    value_words = words(value)
    matches: list[dict[str, Any]] = []
    for rule in contract.ownership_rules:
        reasons: list[str] = []
        for prefix in rule["path_prefixes"]:
            candidate = prefix.replace("\\", "/").strip("/").lower()
            if normalized == candidate or normalized.startswith(f"{candidate}/"):
                reasons.append(f"path prefix: {prefix}")
        for token in rule["contains"]:
            if contains_term(value_words, token):
                reasons.append(f"contains: {token}")
        if reasons:
            matches.append(
                {
                    "owner": rule["owner"],
                    "sources": rule["sources"],
                    "reasons": reasons,
                }
            )
    return matches


def resolve_routes(
    contract: ProjectContract, task: str, path_context: str | None = None
) -> list[dict[str, Any]]:
    task_tokens = tokenize(task)
    owner_evidence = owner_matches(contract, path_context or task)
    owner_sources = {
        source
        for match in owner_evidence
        for source in match.get("sources", [])
    }
    results: list[dict[str, Any]] = []
    for role, relative_path in source_paths(contract):
        if is_excluded(contract, relative_path):
            continue
        absolute = contract.repository_root / relative_path
        score = 10
        reasons = [f"declared {role} source"]
        path_tokens = tokenize(relative_path)
        overlap = sorted(task_tokens & path_tokens)
        if overlap:
            score += 20 * len(overlap)
            reasons.append(f"task tokens: {', '.join(overlap)}")
        if relative_path in owner_sources:
            score += 100
            reasons.append("matched owner source")
        if path_context:
            context = path_context.lower()
            if relative_path.lower() in context or context in relative_path.lower():
                score += 50
                reasons.append("path context")
        results.append(
            {
                "role": role,
                "path": relative_path,
                "exists": absolute.exists(),
                "score": score,
                "reasons": reasons,
            }
        )
    results.sort(key=lambda item: (-item["score"], item["role"], item["path"]))
    return results


def locate_seam(
    contract: ProjectContract, query: str, max_hits: int = 25
) -> list[dict[str, Any]]:
    query_lower = query.lower()
    hits: list[dict[str, Any]] = []
    roots = contract.search.get("code_roots", []) + contract.search.get(
        "documentation_roots", []
    )
    seen: set[str] = set()
    for root_value in roots:
        root = contract.repository_root / root_value
        if not root.exists():
            continue
        candidates = [root] if root.is_file() else root.rglob("*")
        for path in candidates:
            if len(hits) >= max_hits:
                return hits
            if not path.is_file():
                continue
            relative = path.relative_to(contract.repository_root).as_posix()
            if relative in seen or is_excluded(contract, relative):
                continue
            seen.add(relative)
            owners = [match["owner"] for match in owner_matches(contract, relative)]
            if query_lower in relative.lower():
                hits.append(
                    {
                        "path": relative,
                        "line": None,
                        "source": "path",
                        "owners": owners,
                    }
                )
                if len(hits) >= max_hits:
                    return hits
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for line_number, line in enumerate(text.splitlines(), 1):
                if query_lower in line.lower():
                    hits.append(
                        {
                            "path": relative,
                            "line": line_number,
                            "text": line.strip()[:240],
                            "source": "content",
                            "owners": owners,
                        }
                    )
                    if len(hits) >= max_hits:
                        return hits
    return hits

