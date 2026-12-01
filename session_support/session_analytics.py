"""Derive phases, token use, warnings, and decisions from parser state."""
from __future__ import annotations

import sys
import re
from collections import Counter
from typing import Any
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from session_sources import (  # noqa: E402
    ParserState,
    normalize_token_usage,
)


PHASE_LABELS = {
    "planning": "Planning",
    "review": "Review",
    "doc-review": "Review",
    "implementation": "Implementation",
    "debugging": "Debugging",
    "tooling": "Tooling",
    "doc-maintenance": "Documentation",
    "other": "Other",
}


INCIDENTAL_PHASES = {"Documentation", "Other"}


DEFAULT_THRESHOLDS = {
    "turns": 20,
    "categories": 3,
    "helper_coverage": 0.25,
    "helper_min_turns": 8,
    "phases": 3,
    "context_ratio": 0.75,
}


DECISION_VALUES = ("continue", "split")


DECISION_REASONS = (
    "same_acceptance",
    "owner_change",
    "new_deliverable",
    "branch_change",
    "mode_handoff",
)


DEFAULT_SEMANTIC_POLICY = {
    "owner_patterns": [r"(?im)^\s*(?:owner|system)\s*:\s*([^\n]+)$"],
    "deliverable_patterns": [
        r"(?im)^\s*(?:goal|deliverable|task|ticket)\s*:\s*([^\n]+)$",
        r"\b[A-Z][A-Z0-9]+-\d+\b",
    ],
    "branch_patterns": [
        r"\bgit\s+(?:switch|checkout)\s+(?:-c\s+)?([^\s;&|]+)",
        r"\bgit\s+worktree\s+(?:add|move|remove)\s+([^\s;&|]+)",
    ],
}


def decision_payload(controls: dict[str, Any], available: bool = True) -> dict[str, Any]:
    stored = controls.get("decision")
    if not isinstance(stored, dict):
        stored = {}
    value = stored.get("value")
    reason = stored.get("reason")
    recorded_at = stored.get("recorded_at")
    return {
        "available": available,
        "value": value if available and value in DECISION_VALUES else None,
        "reason": reason if available and reason in DECISION_REASONS else None,
        "recorded_at": str(recorded_at) if available and recorded_at else None,
    }


def token_payload(state: ParserState) -> dict[str, Any]:
    availability = dict(state.telemetry_availability)
    totals = normalize_token_usage(state.current_total_token_usage)
    latest = normalize_token_usage(state.last_token_usage)
    totals["uncached_input_tokens"] = max(0, totals["input_tokens"] - totals["cached_input_tokens"])
    latest["uncached_input_tokens"] = max(0, latest["input_tokens"] - latest["cached_input_tokens"])
    context_window = state.model_context_window
    context_used = latest["input_tokens"]
    trend: list[dict[str, Any]] = []
    for turn in state.turns:
        usage = normalize_token_usage(turn.get("token_usage"))
        usage["uncached_input_tokens"] = max(
            0,
            usage["input_tokens"] - usage["cached_input_tokens"],
        )
        window = turn.get("context_window_tokens")
        used = int(turn.get("context_used_tokens") or 0)
        trend.append({
            "turn": int(turn.get("turn_index") or len(trend) + 1),
            "category": str(turn.get("category") or "other"),
            **usage,
            "context_used_tokens": used,
            "context_window_tokens": int(window) if window else None,
            "context_used_ratio": round(used / int(window), 4) if window else None,
        })
    payload = {
        "availability": availability,
        "session": totals,
        "latest_model_call": latest,
        "context": {
            "used_tokens": context_used,
            "window_tokens": context_window,
            "used_ratio": round(context_used / context_window, 4) if context_window else None,
        },
        "trend": trend,
    }
    if not availability.get("tokens", True):
        payload["session"] = {key: None for key in totals}
        payload["latest_model_call"] = {key: None for key in latest}
        payload["trend"] = []
    else:
        if not availability.get("cached_input_tokens", True):
            for bucket in (payload["session"], payload["latest_model_call"]):
                bucket["cached_input_tokens"] = None
                bucket["uncached_input_tokens"] = None
            for point in payload["trend"]:
                point["cached_input_tokens"] = None
                point["uncached_input_tokens"] = None
        if not availability.get("reasoning_output_tokens", True):
            payload["session"]["reasoning_output_tokens"] = None
            payload["latest_model_call"]["reasoning_output_tokens"] = None
            for point in payload["trend"]:
                point["reasoning_output_tokens"] = None
    if not availability.get("context_window", True):
        payload["context"] = {"used_tokens": None, "window_tokens": None, "used_ratio": None}
        for point in payload["trend"]:
            point["context_used_tokens"] = None
            point["context_window_tokens"] = None
            point["context_used_ratio"] = None
    return payload


def analytics_payload(state: ParserState) -> dict[str, Any]:
    categories: dict[str, dict[str, Any]] = {}
    diagnostics: list[dict[str, Any]] = []
    for turn in state.turns:
        category = str(turn.get("category") or "other")
        usage = normalize_token_usage(turn.get("token_usage"))
        uncached = max(0, usage["input_tokens"] - usage["cached_input_tokens"])
        bucket = categories.setdefault(category, {
            "turns": 0,
            "total_tokens": 0,
            "uncached_input_tokens": 0,
            "output_tokens": 0,
            "cached_input_tokens": 0,
            "input_tokens": 0,
        })
        bucket["turns"] += 1
        bucket["total_tokens"] += usage["total_tokens"]
        bucket["uncached_input_tokens"] += uncached
        bucket["output_tokens"] += usage["output_tokens"]
        bucket["cached_input_tokens"] += usage["cached_input_tokens"]
        bucket["input_tokens"] += usage["input_tokens"]
        tool_count = int(turn.get("tool_call_count") or 0)
        tool_names = [str(item.get("name") or "tool") for item in turn.get("tool_calls", []) if isinstance(item, dict)]
        if len(tool_names) < tool_count:
            command_count = min(len(turn.get("commands") or []), tool_count - len(tool_names))
            tool_names.extend(["command"] * command_count)
            tool_names.extend(["unidentified tool"] * (tool_count - len(tool_names)))
        diagnostics.append({
            "turn": int(turn.get("turn_index") or len(diagnostics) + 1),
            "category": category,
            "total_tokens": usage["total_tokens"],
            "uncached_input_tokens": uncached,
            "cache_ratio": round(usage["cached_input_tokens"] / usage["input_tokens"], 4) if usage["input_tokens"] else None,
            "tool_calls": tool_count,
            "tool_names": tool_names,
            "duration_ms": turn.get("duration_ms"),
            "ttft_ms": turn.get("ttft_ms"),
        })
    for bucket in categories.values():
        bucket["cache_ratio"] = round(bucket["cached_input_tokens"] / bucket["input_tokens"], 4) if bucket["input_tokens"] else None
        del bucket["cached_input_tokens"]
        del bucket["input_tokens"]
    totals = normalize_token_usage(state.current_total_token_usage)
    return {
        "average_cache_ratio": round(totals["cached_input_tokens"] / totals["input_tokens"], 4) if totals["input_tokens"] else None,
        "unique_helpers": len({helper for turn in state.turns for helper in turn.get("helper_invocations", [])}),
        "category_costs": categories,
        "turn_diagnostics": diagnostics,
        "timing_available": bool(state.telemetry_availability.get("turn_timing")),
    }


def infer_phase_history(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    history: list[dict[str, Any]] = []
    categories = [str(turn.get("category") or "other") for turn in turns]
    for index, category in enumerate(categories):
        phase = PHASE_LABELS.get(category, "Other")
        previous = history[-1]["name"] if history else None
        next_phase = PHASE_LABELS.get(categories[index + 1], "Other") if index + 1 < len(categories) else None
        if phase in INCIDENTAL_PHASES and previous and next_phase == previous:
            history[-1]["end_turn"] = index + 1
            history[-1]["evidence"].append(category)
            continue
        if previous == phase:
            history[-1]["end_turn"] = index + 1
            history[-1]["evidence"].append(category)
            continue
        history.append({
            "name": phase,
            "start_turn": index + 1,
            "end_turn": index + 1,
            "confidence": "likely",
            "evidence": [category],
        })
    return history


def apply_phase_edits(phases: list[dict[str, Any]], controls: dict[str, Any]) -> list[dict[str, Any]]:
    edited = [dict(phase, evidence=list(phase["evidence"])) for phase in phases]
    names = controls.get("phase_names")
    if isinstance(names, dict):
        for index_raw, name in names.items():
            try:
                index = int(index_raw)
            except (TypeError, ValueError):
                continue
            clean_name = str(name).strip()[:60]
            if clean_name and 0 <= index < len(edited):
                edited[index]["name"] = clean_name
                edited[index]["confidence"] = "confirmed"
    merges = controls.get("phase_merges")
    merge_indexes = sorted(
        {
            int(value)
            for value in (merges if isinstance(merges, list) else [])
            if str(value).isdigit() and int(value) > 0
        },
        reverse=True,
    )
    for index in merge_indexes:
        if index >= len(edited):
            continue
        previous = edited[index - 1]
        current = edited[index]
        previous["end_turn"] = current["end_turn"]
        previous["evidence"].extend(current["evidence"])
        previous["confidence"] = "confirmed"
        edited.pop(index)
    return edited


def normalized_thresholds(value: object) -> dict[str, float | int]:
    supplied = value if isinstance(value, dict) else {}
    result: dict[str, float | int] = dict(DEFAULT_THRESHOLDS)
    integer_fields = ("turns", "categories", "helper_min_turns", "phases")
    ratio_fields = ("helper_coverage", "context_ratio")
    for field in integer_fields:
        try:
            result[field] = max(1, min(1000, int(supplied.get(field, result[field]))))
        except (TypeError, ValueError):
            pass
    for field in ratio_fields:
        try:
            result[field] = max(0.0, min(1.0, float(supplied.get(field, result[field]))))
        except (TypeError, ValueError):
            pass
    return result


def normalized_semantic_policy(value: object) -> dict[str, list[str]]:
    supplied = value if isinstance(value, dict) else {}
    result: dict[str, list[str]] = {}
    for field, defaults in DEFAULT_SEMANTIC_POLICY.items():
        patterns = supplied.get(field, defaults)
        if not isinstance(patterns, list):
            patterns = defaults
        result[field] = [str(pattern) for pattern in patterns if str(pattern).strip()]
    return result


def semantic_workflow_evidence(
    turns: list[dict[str, Any]],
    policy: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    rules = normalized_semantic_policy(policy)
    text = "\n".join(
        str(value)
        for turn in turns
        for value in [turn.get("user_message") or "", *(turn.get("commands") or [])]
        if value
    )

    def matches(patterns: list[str]) -> list[str]:
        found: list[str] = []
        for pattern in patterns:
            try:
                for match in re.finditer(pattern, text):
                    value = (match.group(1) if match.lastindex else match.group(0)).strip(" `\t\r\n.,;:")
                    if value:
                        found.append(value)
            except re.error:
                continue
        return list(dict.fromkeys(found))

    return {
        "owner_seams": matches(rules["owner_patterns"]),
        "deliverable_clusters": matches(rules["deliverable_patterns"]),
        "branch_worktree_seams": matches(rules["branch_patterns"]),
        "unambiguous_next_action": None,
        "unresolved_decision_seams": None,
        "compaction_loss_evidence": None,
    }


def helper_recommendation_payload(
    turns: list[dict[str, Any]],
    configured: object,
    semantic_policy: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    config = configured if isinstance(configured, dict) else {}
    category_rules = config.get("categories") if isinstance(config.get("categories"), dict) else {}
    owner_rules = config.get("owners") if isinstance(config.get("owners"), dict) else {}
    try:
        max_results = max(1, min(5, int(config.get("max_results") or 2)))
    except (TypeError, ValueError):
        max_results = 2

    used = {
        str(helper)
        for turn in turns
        for helper in turn.get("helper_invocations", [])
    }
    candidates: list[dict[str, str]] = []

    def add(entries: object, source: str) -> None:
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            helper = str(entry.get("helper") or "").strip()
            reason = str(entry.get("reason") or "").strip()
            if not helper or helper in used or any(item["helper"] == helper for item in candidates):
                continue
            candidates.append({"helper": helper, "reason": reason, "source": source})

    latest_category = str(turns[-1].get("category") or "other") if turns else "other"
    add(category_rules.get(latest_category), f"category:{latest_category}")
    semantic = semantic_workflow_evidence(turns, semantic_policy)
    for owner in semantic["owner_seams"]:
        add(owner_rules.get(owner), f"owner:{owner}")

    return {
        "applicable": bool(candidates),
        "items": candidates[:max_results],
        "current_category": latest_category,
        "detected_owners": semantic["owner_seams"],
    }


def warning_state(
    turns: list[dict[str, Any]],
    phases: list[dict[str, Any]],
    dismissed_key: str | None,
    thresholds: dict[str, float | int] | None = None,
    context_ratio: float | None = None,
    baseline_thresholds: dict[str, float | int] | None = None,
    semantic_policy: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    baseline = normalized_thresholds(baseline_thresholds)
    limits = normalized_thresholds(thresholds or baseline)
    count = len(turns)
    categories = Counter(str(turn.get("category") or "other") for turn in turns)
    helper_turns = sum(bool(turn.get("helper_invocations")) for turn in turns)
    coverage = helper_turns / count if count else 0.0
    informational: list[str] = []
    advisories: list[str] = []
    split_evidence: list[str] = []
    turns_rule = f"{limits['turns']}+ completed turns"
    categories_rule = f"{limits['categories']}+ workflow categories"
    if count >= limits["turns"]:
        informational.append(turns_rule)
    if len(categories) >= limits["categories"]:
        advisories.append(categories_rule)
    if count >= limits["helper_min_turns"] and coverage <= limits["helper_coverage"]:
        informational.append("low helper-turn coverage")
    if len(phases) >= limits["phases"]:
        advisories.append(f"{limits['phases']}+ work phases")
    if context_ratio is not None and context_ratio >= limits["context_ratio"]:
        informational.append(f"context at or above {limits['context_ratio'] * 100:.0f}%")
    phase_names = [item["name"] for item in phases]
    if any(a == "Review" and b == "Implementation" for a, b in zip(phase_names, phase_names[1:])):
        advisories.append("review transitioned into implementation")

    semantic = semantic_workflow_evidence(turns, semantic_policy)
    if len(semantic["owner_seams"]) > 1:
        split_evidence.append(f"{len(semantic['owner_seams'])} distinct owner seams detected")
    if len(semantic["deliverable_clusters"]) > 1:
        split_evidence.append(f"{len(semantic['deliverable_clusters'])} distinct deliverable/task clusters detected")
    if len(semantic["branch_worktree_seams"]) > 1:
        split_evidence.append(f"{len(semantic['branch_worktree_seams'])} distinct branch/worktree seams detected")
    semantic_telemetry = {
        "owner_seam_count": len(semantic["owner_seams"]),
        "deliverable_cluster_count": len(semantic["deliverable_clusters"]),
        "branch_worktree_seam_count": len(semantic["branch_worktree_seams"]),
        "unambiguous_next_action": semantic["unambiguous_next_action"],
        "unresolved_decision_seams": semantic["unresolved_decision_seams"],
        "compaction_loss_evidence": semantic["compaction_loss_evidence"],
    }

    severity = "healthy"
    if advisories:
        severity = "advisory"
    if split_evidence:
        severity = "split"
    triggered = [*split_evidence, *advisories, *informational]
    key = "|".join([severity, *triggered])
    acknowledged = bool(key and dismissed_key == key)
    if severity == "split":
        reason = "Semantic workflow evidence shows more than one independent seam or deliverable."
        action = "Finish or record the current deliverable, then continue the other seam in a new session."
    elif severity == "advisory":
        reason = "Activity is accumulating across workflow categories or phases, but no independent semantic seam was detected."
        action = "Confirm one owner, one deliverable, and one unambiguous next action; continue if they remain coherent."
    else:
        reason = "No semantic scope drift requiring a split was detected. Session length and context are informational only."
        action = "Continue on the current seam and record durable status when appropriate."
    return {
        "severity": severity,
        "triggered_rules": triggered,
        "informational_signals": informational,
        "advisory_signals": advisories,
        "split_evidence": split_evidence,
        "semantic_telemetry": semantic_telemetry,
        "reason": reason,
        "recommended_action": action,
        "key": key,
        "acknowledged": acknowledged,
        "thresholds": limits,
        "thresholds_overridden": limits != baseline,
    }


SESSION_TYPES = ("primary", "subagent", "unknown")
USAGE_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "total_tokens")


def usage_by_session_type(sessions: list[tuple]) -> dict[str, Any]:
    """Token usage split into primary, delegated (sub-agent), and unknown/legacy sessions.

    ``sessions`` holds (session type, completed turns, tokens available[, in-progress usage]) in
    discovery order. The optional usage is a turn that never closed (a Claude sub-agent file ends
    without ``end_turn``); its tokens are counted but it is not a completed turn.
    A turn that carries a turn id and repeats an earlier (id, prompt, response) is counted once:
    forked sub-agent rollouts inherit their parent's turns, and each fork keeps only its own
    tail-turn usage. Turns without an id are never treated as duplicates. Sessions whose source
    exposes no token telemetry add no tokens and are not counted in ``token_sessions``.
    """
    def empty() -> dict[str, Any]:
        return {"sessions": 0, "token_sessions": 0, "turns": 0, **{field: 0 for field in USAGE_FIELDS}}

    by_type = {kind: empty() for kind in SESSION_TYPES}
    seen: set[tuple[str, str, str]] = set()
    duplicates = 0
    in_progress_tokens = 0
    for kind, turns, tokens_available, *extra in sessions:
        bucket = by_type.setdefault(kind, empty())
        bucket["sessions"] += 1
        bucket["token_sessions"] += int(bool(tokens_available))
        for turn in turns:
            turn_id = str(turn.get("turn_id") or "")
            if turn_id:
                identity = (turn_id, str(turn.get("user_message") or ""), str(turn.get("last_agent_message") or ""))
                if identity in seen:
                    duplicates += 1
                    continue
                seen.add(identity)
            bucket["turns"] += 1
            if tokens_available:
                usage = normalize_token_usage(turn.get("token_usage"))
                for field in USAGE_FIELDS:
                    bucket[field] += usage[field]
        if tokens_available and extra and extra[0]:
            pending = normalize_token_usage(extra[0])
            for field in USAGE_FIELDS:
                bucket[field] += pending[field]
            in_progress_tokens += pending["total_tokens"]
    combined = empty()
    for bucket in by_type.values():
        for key in combined:
            combined[key] += bucket[key]
    for bucket in (*by_type.values(), combined):
        bucket["uncached_input_tokens"] = max(0, bucket["input_tokens"] - bucket["cached_input_tokens"])
        if bucket["sessions"] and not bucket["token_sessions"]:
            for field in (*USAGE_FIELDS, "uncached_input_tokens"):
                bucket[field] = None
    return {"by_type": by_type, "combined": combined, "duplicate_turns_excluded": duplicates,
            "in_progress_total_tokens": in_progress_tokens}
