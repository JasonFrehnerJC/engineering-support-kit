#!/usr/bin/env python3
"""Compare two consecutive sanitized session windows (sessions, turns, tokens, helpers, splits).

Reads the same project config and local session sources as the session monitor.
Output excludes prompts, responses, commands, and paths. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TOOLS_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS_ROOT))

from session_monitor import (  # noqa: E402
    SessionMonitor,
    decision_payload,
    infer_phase_history,
    parse_iso_timestamp,
    token_payload,
    warning_state,
)


def load_config(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["_base"] = str(path.resolve().parent)
    return payload


def current_week_cutoff(value: datetime | None = None) -> datetime:
    local_now = value or datetime.now().astimezone()
    if local_now.tzinfo is None:
        local_now = local_now.astimezone()
    return (local_now - timedelta(days=local_now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def calendar_day_bounds(days: int, value: datetime | None = None) -> tuple[datetime, datetime, datetime]:
    if value is None:
        local_now = datetime.now().astimezone()
        boundary = lambda day: datetime.combine(day, time.min).astimezone()
    else:
        local_now = value if value.tzinfo is not None else value.astimezone()
        if isinstance(local_now.tzinfo, ZoneInfo):
            boundary = lambda day: datetime.combine(day, time.min, tzinfo=local_now.tzinfo)
        else:
            local_now = local_now.astimezone()
            boundary = lambda day: datetime.combine(day, time.min).astimezone()
    latest_date = local_now.date() - timedelta(days=days - 1)
    previous_date = latest_date - timedelta(days=days)
    latest_start = boundary(latest_date)
    previous_start = boundary(previous_date)
    return previous_start, latest_start, local_now


def iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def summarize_window(monitor: SessionMonitor, paths: list[Path]) -> dict[str, Any]:
    categories: Counter[str] = Counter()
    warning_counts: Counter[str] = Counter()
    helper_counts: Counter[str] = Counter()
    applicable_by_category: Counter[str] = Counter()
    recommended_by_category: Counter[str] = Counter()
    turns_per_session: list[int] = []
    session_token_totals: list[int] = []
    timestamps: list[datetime] = []
    long_session_decisions: list[dict[str, Any]] = []
    helper_turns = applicable_turns = applicable_helper_turns = recommended_helper_turns = 0
    total_turns = total_tokens = uncached_input = token_sessions = token_turns = 0
    sessions_20_plus = sessions_40_plus = mixed_sessions = 0
    recommendation_config = monitor.project_config.get("helper_recommendations")
    category_rules = recommendation_config.get("categories", {}) if isinstance(recommendation_config, dict) else {}

    for index, path in enumerate(paths, start=1):
        metadata = monitor.source.metadata(path)
        if metadata.timestamp is not None:
            timestamps.append(metadata.timestamp.astimezone(timezone.utc))
        state = monitor.source.parse(path, monitor.category_config, None)
        turns = state.turns
        session_categories = {str(turn.get("category") or "other") for turn in turns}
        turns_per_session.append(len(turns))
        sessions_20_plus += int(len(turns) >= 20)
        sessions_40_plus += int(len(turns) >= 40)
        mixed_sessions += int(len(session_categories) >= 5)
        total_turns += len(turns)
        categories.update(str(turn.get("category") or "other") for turn in turns)
        for turn in turns:
            category = str(turn.get("category") or "other")
            helpers = {str(helper) for helper in turn.get("helper_invocations", [])}
            helper_turns += int(bool(helpers))
            helper_counts.update(helpers)
            configured = category_rules.get(category)
            recommendations = {
                str(item.get("helper") or "").strip()
                for item in configured
                if isinstance(item, dict) and str(item.get("helper") or "").strip()
            } if isinstance(configured, list) else set()
            if not recommendations:
                continue
            applicable_turns += 1
            applicable_by_category[category] += 1
            applicable_helper_turns += int(bool(helpers))
            matched = bool(helpers & recommendations)
            recommended_helper_turns += int(matched)
            recommended_by_category[category] += int(matched)
        tokens = token_payload(state)["session"]
        if tokens.get("total_tokens") is not None:
            token_sessions += 1
            session_tokens = int(tokens["total_tokens"])
            total_tokens += session_tokens
            token_turns += len(turns)
            session_token_totals.append(session_tokens)
        if tokens.get("uncached_input_tokens") is not None:
            uncached_input += int(tokens["uncached_input_tokens"])
        warning = warning_state(
            turns,
            infer_phase_history(turns),
            None,
            baseline_thresholds=monitor.default_thresholds,
            semantic_policy=monitor.semantic_policy,
        )
        warning_counts[warning["severity"]] += 1
        if len(turns) >= 40:
            controls = monitor._load_controls(metadata.session_id or path.stem)
            decision = decision_payload(controls, monitor.decision_available)
            status = "recorded" if decision["value"] else "missing"
            if not decision["available"]:
                status = "unavailable"
            long_session_decisions.append({
                "session": f"S{index}",
                "turns": len(turns),
                "status": status,
                "decision": decision["value"],
                "reason": decision["reason"],
            })

    decision_counts = Counter(item["status"] for item in long_session_decisions)
    decision_eligible = len(long_session_decisions)
    top_five_tokens = sum(sorted(session_token_totals, reverse=True)[:5])

    return {
        "sessions": len(paths),
        "start_at": iso_utc(min(timestamps)) if timestamps else None,
        "end_at": iso_utc(max(timestamps)) if timestamps else None,
        "turns": total_turns,
        "median_turns": statistics.median(turns_per_session) if turns_per_session else 0,
        "sessions_20_plus": sessions_20_plus,
        "sessions_40_plus": sessions_40_plus,
        "sessions_5_plus_categories": mixed_sessions,
        "categories": dict(categories),
        "warnings": {key: warning_counts.get(key, 0) for key in ("healthy", "advisory", "split")},
        "helper_turns": helper_turns,
        "helper_coverage_all_turns": round(helper_turns / total_turns, 4) if total_turns else 0.0,
        "applicable_turns": applicable_turns,
        "helper_coverage_applicable_turns": round(applicable_helper_turns / applicable_turns, 4) if applicable_turns else None,
        "recommended_helper_turns": recommended_helper_turns,
        "recommended_helper_coverage_applicable_turns": round(recommended_helper_turns / applicable_turns, 4) if applicable_turns else None,
        "recommended_helper_coverage_by_category": {
            category: {
                "applicable_turns": count,
                "matched_turns": recommended_by_category[category],
                "missing_turns": count - recommended_by_category[category],
                "coverage": round(recommended_by_category[category] / count, 4),
            }
            for category, count in sorted(applicable_by_category.items())
        },
        "helper_invocations": dict(helper_counts.most_common()),
        "skill_mediated_usage": None,
        "token_sessions": token_sessions,
        "total_tokens": total_tokens if token_sessions else None,
        "tokens_per_turn": round(total_tokens / token_turns, 2) if token_turns else None,
        "top_five_session_token_concentration": round(top_five_tokens / total_tokens, 4) if total_tokens else None,
        "uncached_input_tokens": uncached_input if token_sessions else None,
        "decision_coverage": {
            "eligible_sessions": decision_eligible,
            "recorded": decision_counts.get("recorded", 0),
            "missing": decision_counts.get("missing", 0),
            "unavailable": decision_counts.get("unavailable", 0),
            "coverage": round(decision_counts.get("recorded", 0) / decision_eligible, 4) if decision_eligible else None,
        },
        "long_session_decisions": long_session_decisions,
    }


def numeric_delta(latest: object, previous: object) -> object:
    if isinstance(latest, (int, float)) and isinstance(previous, (int, float)):
        return round(latest - previous, 4)
    return None


def percent_change(latest: object, previous: object) -> object:
    if not isinstance(latest, (int, float)) or not isinstance(previous, (int, float)) or previous == 0:
        return None
    return round((latest - previous) / previous, 4)


def compare(latest: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    return {
        "turns": numeric_delta(latest["turns"], previous["turns"]),
        "median_turns": numeric_delta(latest["median_turns"], previous["median_turns"]),
        "sessions_20_plus": numeric_delta(latest["sessions_20_plus"], previous["sessions_20_plus"]),
        "sessions_40_plus": numeric_delta(latest["sessions_40_plus"], previous["sessions_40_plus"]),
        "sessions_5_plus_categories": numeric_delta(latest["sessions_5_plus_categories"], previous["sessions_5_plus_categories"]),
        "split_sessions": numeric_delta(latest["warnings"]["split"], previous["warnings"]["split"]),
        "helper_coverage_all_turns": numeric_delta(latest["helper_coverage_all_turns"], previous["helper_coverage_all_turns"]),
        "helper_coverage_applicable_turns": numeric_delta(latest["helper_coverage_applicable_turns"], previous["helper_coverage_applicable_turns"]),
        "recommended_helper_coverage_applicable_turns": numeric_delta(
            latest["recommended_helper_coverage_applicable_turns"],
            previous["recommended_helper_coverage_applicable_turns"],
        ),
        "total_tokens": numeric_delta(latest["total_tokens"], previous["total_tokens"]),
        "tokens_per_turn": numeric_delta(latest["tokens_per_turn"], previous["tokens_per_turn"]),
        "tokens_per_turn_percent": percent_change(latest["tokens_per_turn"], previous["tokens_per_turn"]),
        "top_five_session_token_concentration": numeric_delta(latest["top_five_session_token_concentration"], previous["top_five_session_token_concentration"]),
        "uncached_input_tokens": numeric_delta(latest["uncached_input_tokens"], previous["uncached_input_tokens"]),
    }


def fmt_int(value: object, signed: bool = False) -> str:
    if value is None:
        return "unavailable"
    return f"{int(value):+,}" if signed else f"{int(value):,}"


def fmt_pct(value: object, signed: bool = False) -> str:
    if value is None:
        return "unavailable"
    return f"{float(value) * 100:+.1f}%" if signed else f"{float(value) * 100:.1f}%"


def render_markdown(report: dict[str, Any]) -> str:
    latest, previous, change = report["latest_window"], report["previous_window"], report["change"]
    comparison_available = report["coverage"]["comparison_complete"] is not False

    def previous_int(value: object) -> str:
        return fmt_int(value) if comparison_available else "unavailable"

    def previous_float(value: object) -> str:
        return f"{float(value):.1f}" if comparison_available and value is not None else "unavailable"

    def previous_pct(value: object) -> str:
        return fmt_pct(value) if comparison_available else "unavailable"

    def signed_float(value: object) -> str:
        return f"{float(value):+.1f}" if value is not None else "unavailable"

    lines = [
        "# Sanitized Session Retrospective",
        "",
        f"- Agent: `{report['agent']}`",
        (
            f"- Window: latest {report['window_days']} calendar days"
            if report["scope"] == "calendar-days"
            else f"- Window size: {report['window_size']} primary sessions"
        ),
        f"- Requested comparison range: {report['coverage']['requested_comparison_start_at'] or 'rolling session window'} through {report['coverage']['requested_end_at'] or 'latest selected session'}",
        f"- Requested latest-window start: {report['coverage']['requested_latest_start_at'] or 'rolling session window'}",
        f"- Available primary-session source: {report['coverage']['source_first_session_at'] or 'unavailable'} through {report['coverage']['source_last_session_at'] or 'unavailable'}",
        f"- Latest window: {latest['start_at'] or 'unavailable'} through {latest['end_at'] or 'unavailable'}",
        f"- Previous window: {previous['start_at'] or 'unavailable'} through {previous['end_at'] or 'unavailable'}",
        "- Content: sanitized; prompts, responses, commands, and paths are excluded",
        "- Skill-mediated usage: unavailable from the current source telemetry",
    ]
    if report["coverage"]["source_leading_gap"]:
        lines.append(
            "- Coverage note: available primary-session history begins after the requested comparison start, so the comparison is incomplete"
        )
    if report["coverage"]["latest_window_activity_gap"]:
        lines.append(
            "- Activity note: no primary sessions were observed between the latest-window start and its first session; this alone does not indicate missing source history"
        )
    lines.extend([
        "",
        "## Window Comparison",
        "",
        "| Metric | Latest | Previous | Change |",
        "| --- | ---: | ---: | ---: |",
        f"| Sessions | {latest['sessions']} | {previous_int(previous['sessions'])} | - |",
        f"| Turns | {latest['turns']} | {previous_int(previous['turns'])} | {fmt_int(change['turns'], True)} |",
        f"| Median turns/session | {latest['median_turns']:.1f} | {previous_float(previous['median_turns'])} | {signed_float(change['median_turns'])} |",
        f"| Sessions with 20+ turns | {latest['sessions_20_plus']} | {previous_int(previous['sessions_20_plus'])} | {fmt_int(change['sessions_20_plus'], True)} |",
        f"| Sessions with 40+ turns | {latest['sessions_40_plus']} | {previous_int(previous['sessions_40_plus'])} | {fmt_int(change['sessions_40_plus'], True)} |",
        f"| Sessions with 5+ categories | {latest['sessions_5_plus_categories']} | {previous_int(previous['sessions_5_plus_categories'])} | {fmt_int(change['sessions_5_plus_categories'], True)} |",
        f"| Split sessions | {latest['warnings']['split']} | {previous_int(previous['warnings']['split'])} | {fmt_int(change['split_sessions'], True)} |",
        f"| Helper coverage, all turns | {fmt_pct(latest['helper_coverage_all_turns'])} | {previous_pct(previous['helper_coverage_all_turns'])} | {fmt_pct(change['helper_coverage_all_turns'], True)} |",
        f"| Any-helper coverage, applicable turns | {fmt_pct(latest['helper_coverage_applicable_turns'])} | {previous_pct(previous['helper_coverage_applicable_turns'])} | {fmt_pct(change['helper_coverage_applicable_turns'], True)} |",
        f"| Recommended-helper match, applicable turns | {fmt_pct(latest['recommended_helper_coverage_applicable_turns'])} | {previous_pct(previous['recommended_helper_coverage_applicable_turns'])} | {fmt_pct(change['recommended_helper_coverage_applicable_turns'], True)} |",
        f"| Total tokens | {fmt_int(latest['total_tokens'])} | {previous_int(previous['total_tokens'])} | {fmt_int(change['total_tokens'], True)} |",
        f"| Tokens per turn | {fmt_int(latest['tokens_per_turn'])} | {previous_int(previous['tokens_per_turn'])} | {fmt_pct(change['tokens_per_turn_percent'], True)} |",
        f"| Top-five session token concentration | {fmt_pct(latest['top_five_session_token_concentration'])} | {previous_pct(previous['top_five_session_token_concentration'])} | {fmt_pct(change['top_five_session_token_concentration'], True)} |",
        f"| Uncached input | {fmt_int(latest['uncached_input_tokens'])} | {previous_int(previous['uncached_input_tokens'])} | {fmt_int(change['uncached_input_tokens'], True)} |",
        "",
        "## Category Composition",
        "",
        "| Category | Latest turns | Previous turns |",
        "| --- | ---: | ---: |",
    ])
    for category in sorted(set(latest["categories"]) | set(previous["categories"])):
        previous_category = previous_int(previous["categories"].get(category, 0))
        lines.append(f"| {category} | {latest['categories'].get(category, 0)} | {previous_category} |")
    lines.extend(["", "## Latest Helper Invocations", ""])
    lines.extend(
        [f"- `{name}`: {count}" for name, count in latest["helper_invocations"].items()]
        or ["- None detected."]
    )
    lines.extend([
        "",
        "## Recommended Helper Coverage By Category",
        "",
        "| Category | Applicable turns | Matched | Missing | Coverage |",
        "| --- | ---: | ---: | ---: | ---: |",
    ])
    lines.extend(
        [
            f"| {category} | {item['applicable_turns']} | {item['matched_turns']} | {item['missing_turns']} | {fmt_pct(item['coverage'])} |"
            for category, item in latest["recommended_helper_coverage_by_category"].items()
        ]
        or ["| - | 0 | 0 | 0 | unavailable |"]
    )
    coverage = latest["decision_coverage"]
    lines.extend([
        "",
        "## Latest 40+ Turn Session Decisions",
        "",
        f"Decision coverage: {coverage['recorded']}/{coverage['eligible_sessions']} ({fmt_pct(coverage['coverage'])})",
        "",
        "| Session | Turns | Status | Decision | Reason |",
        "| --- | ---: | --- | --- | --- |",
    ])
    lines.extend(
        [f"| {item['session']} | {item['turns']} | {item['status']} | {item['decision'] or '-'} | {item['reason'] or '-'} |" for item in latest["long_session_decisions"]]
        or ["| - | - | No 40+ turn sessions | - | - |"]
    )
    lines.extend([
        "",
        "## Interpretation Guardrails",
        "",
        "- Recommended-helper coverage matches detected helper names against the current category's configured recommendations.",
        "- Raw helper coverage remains a lower bound because only detected helper invocations count.",
        "- Skill-mediated usage remains unavailable rather than being inferred.",
        "- Session length and category count are maintenance signals; semantic owner/deliverable/branch evidence determines split severity.",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare two consecutive sanitized session windows.")
    parser.add_argument("--window", type=int, default=30)
    parser.add_argument("--agent", choices=("codex", "claude", "gemini", "junie"), help="Defaults to the config's default_agent, else codex.")
    parser.add_argument("--project-config", type=Path, default=TOOLS_ROOT / "project.example.json")
    parser.add_argument("--sessions-root", type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--since", help="ISO date/timestamp cutoff for the selected window.")
    scope.add_argument("--current-week", action="store_true", help="Use sessions since local Monday at 00:00.")
    scope.add_argument("--days", type=int, help="Compare the latest N calendar days with the preceding N days.")
    parser.add_argument("--end-at", help="Fixed ISO end timestamp for --days; defaults to the current local time.")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.window < 1:
        parser.error("--window must be positive")
    if args.days is not None and args.days < 1:
        parser.error("--days must be positive")
    if args.end_at and args.days is None:
        parser.error("--end-at requires --days")

    config_path = args.project_config.expanduser().resolve()
    config = load_config(config_path)
    args.agent = args.agent or str(config.get("default_agent") or "codex")
    agent_config = (config.get("agents") or {}).get(args.agent) or {}
    root_value = args.sessions_root or agent_config.get("sessions_root")
    if not root_value:
        parser.error("--sessions-root is required when the project config does not provide one")
    sessions_root = Path(str(root_value).replace("${HOME}", str(Path.home()))).expanduser()
    monitor = SessionMonitor(sessions_root, agent=args.agent, project_config=config)
    primary_paths = [path for path in monitor.source.files(None) if monitor.source.metadata(path).session_type != "subagent"]
    effective_since = current_week_cutoff().isoformat() if args.current_week else args.since
    requested_start: datetime | None = None
    requested_comparison_start: datetime | None = None
    requested_end: datetime | None = None
    if args.days is not None:
        anchor = parse_iso_timestamp(args.end_at).astimezone() if args.end_at else None
        requested_comparison_start, requested_start, requested_end = calendar_day_bounds(args.days, anchor)
        latest_paths = [
            path for path in primary_paths
            if requested_start <= (monitor.source.metadata(path).timestamp or datetime.min.replace(tzinfo=timezone.utc)) <= requested_end
        ]
        if not latest_paths:
            parser.error(f"no primary sessions found in the latest {args.days} days")
        previous_paths = [
            path for path in primary_paths
            if requested_comparison_start <= (monitor.source.metadata(path).timestamp or datetime.min.replace(tzinfo=timezone.utc)) < requested_start
        ]
    elif effective_since:
        cutoff = parse_iso_timestamp(effective_since)
        requested_start = cutoff
        eligible = [path for path in primary_paths if (monitor.source.metadata(path).timestamp or datetime.min.replace(tzinfo=timezone.utc)) >= cutoff]
        if not eligible:
            parser.error(f"no primary sessions found on or after {effective_since}")
        latest_paths = eligible[-args.window:]
        first_index = primary_paths.index(latest_paths[0])
        previous_paths = primary_paths[max(0, first_index - len(latest_paths)):first_index]
    else:
        selected = primary_paths[-args.window * 2:]
        previous_paths = selected[:-args.window] if len(selected) > args.window else []
        latest_paths = selected[-args.window:]

    latest = summarize_window(monitor, latest_paths)
    previous = summarize_window(monitor, previous_paths)
    observed_start = parse_iso_timestamp(latest["start_at"]) if latest["start_at"] else None
    source_timestamps = [
        timestamp
        for path in primary_paths
        if (timestamp := monitor.source.metadata(path).timestamp) is not None
    ]
    source_first = min(source_timestamps) if source_timestamps else None
    source_last = max(source_timestamps) if source_timestamps else None
    source_leading_gap = bool(
        requested_comparison_start and source_first and source_first > requested_comparison_start
    )
    latest_window_activity_gap = bool(
        requested_start and observed_start and observed_start > requested_start
    )
    comparison_complete = None if args.days is None else not source_leading_gap
    change = compare(latest, previous)
    if comparison_complete is False:
        change = {key: None for key in change}
    report = {
        "contract_version": 3,
        "sanitized": True,
        "agent": args.agent,
        "window_size": args.window,
        "window_days": args.days,
        "since": iso_utc(requested_start),
        "scope": "calendar-days" if args.days is not None else ("current-week" if args.current_week else ("since" if args.since else "rolling-window")),
        "coverage": {
            "requested_comparison_start_at": iso_utc(requested_comparison_start),
            "requested_latest_start_at": iso_utc(requested_start),
            "requested_end_at": iso_utc(requested_end),
            "source_first_session_at": iso_utc(source_first),
            "source_last_session_at": iso_utc(source_last),
            "observed_start_at": latest["start_at"],
            "source_leading_gap": source_leading_gap,
            "latest_window_activity_gap": latest_window_activity_gap,
            "comparison_complete": comparison_complete,
        },
        "latest_window": latest,
        "previous_window": previous,
        "change": change,
    }
    content = json.dumps(report, indent=2) + "\n" if args.format == "json" else render_markdown(report)
    if args.output:
        target = args.output.expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(target)
    else:
        print(content, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
