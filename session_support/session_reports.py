"""Format numbers, tables, and status text for session reports."""
from __future__ import annotations

import sys
from typing import Any
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from session_sources import (  # noqa: E402
    parse_timestamp,
)


def report_number(value: object) -> str:
    return f"{int(value):,}" if value is not None else "unavailable"


def report_percent(value: object) -> str:
    return f"{float(value) * 100:.1f}%" if value is not None else "unavailable"


def report_clip(value: object, limit: int = 96) -> str:
    text = " ".join(str(value or "").strip().split()).replace("|", "\\|")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def report_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    return [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
        *["| " + " | ".join(row) + " |" for row in rows],
    ]


def report_date(value: object, fallback: object = None) -> str:
    parsed = parse_timestamp(value) or parse_timestamp(fallback)
    return parsed.strftime("%Y-%m-%d") if parsed else "unknown"


def report_timestamp(value: object) -> str:
    parsed = parse_timestamp(value)
    return parsed.strftime("%Y-%m-%d %H:%M UTC") if parsed else "unknown"


def format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "unknown"
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def render_status(snapshot: dict[str, Any]) -> str:
    session = snapshot["session"]
    helpers = snapshot["helpers"]
    helper_recommendations = snapshot.get("helper_recommendations") or {"items": []}
    phase = snapshot["phase"]
    warning = snapshot["warning"]
    decision = snapshot.get("decision") or {}
    timeline = " → ".join(item["name"] for item in phase["history"]) or "none"
    categories = ", ".join(f"{key}={value}" for key, value in snapshot["categories"].items()) or "none"
    status = {"healthy": "Healthy", "advisory": "ℹ Scope advisory", "split": "⚠ Split recommended"}[warning["severity"]]
    if warning["acknowledged"]:
        status += " (acknowledged)"
    progress = " + active turn" if session["turn_in_progress"] else ""
    tokens = snapshot["tokens"]
    token_totals = tokens["session"]
    context = tokens["context"]
    context_text = (
        f"{context['used_tokens']:,} / {context['window_tokens']:,} ({context['used_ratio'] * 100:.1f}%)"
        if context["window_tokens"]
        else "unknown"
    )
    evidence = [
        *[f"Actionable: {item}" for item in warning["split_evidence"]],
        *[f"Advisory: {item}" for item in warning["advisory_signals"]],
        *[f"Information: {item}" for item in warning["informational_signals"]],
    ] or ["none"]
    recommendation_lines = [
        f"Suggested helper:  {item['helper']} — {item['reason']}"
        for item in helper_recommendations.get("items", [])
    ]
    return "\n".join([
        str(snapshot.get("source", {}).get("project") or "Project") + " Session",
        "────────────────────────────────────────",
        f"Turns:             {session['completed_turns']}{progress}",
        f"Elapsed:           {format_duration(session['elapsed_seconds'])}",
        f"Current phase:     {phase['current']} ({phase['source']})",
        f"Phase history:     {timeline}",
        f"Categories:        {len(snapshot['categories'])} ({categories})",
        f"Helper coverage:   {helpers['turns']} / {session['completed_turns']} turns",
        *recommendation_lines,
        f"Session tokens:    {token_totals['total_tokens']:,} total · {token_totals['cached_input_tokens']:,} cached"
        if token_totals["total_tokens"] is not None and token_totals["cached_input_tokens"] is not None
        else "Session tokens:    unavailable",
        f"Latest context:    {context_text}",
        "Compaction loss:   unavailable (not exposed by source telemetry)",
        f"Sub-agents:        {snapshot['subagents']['active']} active, {snapshot['subagents']['completed']} completed"
        if snapshot["subagents"].get("available") else "Sub-agents:        unavailable",
        f"Status:            {status}",
        f"Decision:          {decision.get('value')} ({decision.get('reason')})"
        if decision.get("value") else "Decision:          not recorded",
        "",
        "Reason:",
        warning["reason"],
        "",
        "Evidence:",
        *evidence,
        "Compaction-loss evidence: unavailable",
        "",
        "Next action:",
        warning["recommended_action"],
    ]) + "\n"


USAGE_TYPE_LABELS = (
    ("primary", "Primary sessions"),
    ("subagent", "Delegated/sub-agent sessions"),
    ("unknown", "Unknown/legacy sessions"),
)


def usage_by_session_type_lines(summary: dict[str, Any]) -> list[str]:
    """Markdown for a usage_by_session_type summary (see session_analytics)."""
    rows = [
        [label, report_number(summary["by_type"][kind]["sessions"]), report_number(summary["by_type"][kind]["turns"]),
         report_number(summary["by_type"][kind]["total_tokens"]), report_number(summary["by_type"][kind]["input_tokens"]),
         report_number(summary["by_type"][kind]["cached_input_tokens"]), report_number(summary["by_type"][kind]["output_tokens"]),
         report_number(summary["by_type"][kind]["reasoning_output_tokens"])]
        for kind, label in USAGE_TYPE_LABELS
    ]
    combined = summary["combined"]
    rows.append(["Combined", report_number(combined["sessions"]), report_number(combined["turns"]),
                 report_number(combined["total_tokens"]), report_number(combined["input_tokens"]),
                 report_number(combined["cached_input_tokens"]), report_number(combined["output_tokens"]),
                 report_number(combined["reasoning_output_tokens"])])
    return [
        "## Usage By Session Type", "",
        *report_table(["Session type", "Sessions", "Turns", "Total tokens", "Input", "Cached input", "Output", "Reasoning output"], rows),
        "",
        f"- Inherited duplicate turns excluded: {summary['duplicate_turns_excluded']}",
        *([f"- Includes {report_number(summary['in_progress_total_tokens'])} tokens from turns that never closed, "
           "such as Claude sub-agent files, which end without an end-of-turn marker."]
          if summary.get("in_progress_total_tokens") else []),
        "- Forked delegated sessions repeat their parent's turns; each repeated turn is counted once.",
        "- Delegated sessions are included when their parent is in the report scope; unknown/legacy sessions only in scope `all`.",
        "- Token totals are usage telemetry, not cost.",
        "",
    ]
