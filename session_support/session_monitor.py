#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse
from urllib.request import urlopen

TOOLS_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS_ROOT))

from session_workflow_support import (  # noqa: E402
    DEFAULT_CATEGORY_CONFIG,
    DEFAULT_SESSIONS_ROOT,
    TurnSummary,
    SessionMetadata,
    classify_turn,
    detect_helper_scripts,
    extract_tool_commands as extract_source_commands,
    extract_user_text,
    find_rollout_files,
    load_category_config,
    parse_iso_timestamp,
    read_session_metadata,
)

from session_sources import (  # noqa: E402,F401  (re-exported for consumers)
    PARSER_STATE_VERSION,
    helper_detector,
    descriptive_tool_name,
    extract_tool_commands,
    repository_name,
    parse_timestamp,
    TOKEN_FIELDS,
    normalize_token_usage,
    subtract_token_usage,
    ParserState,
    READ_CHUNK_BYTES,
    IncrementalRolloutParser,
    SessionSource,
    CodexSessionSource,
    claude_text,
    ClaudeSessionSource,
    GeminiSessionSource,
    JunieSessionSource,
    child_activity,
)
from session_analytics import (  # noqa: E402,F401  (re-exported for consumers)
    PHASE_LABELS,
    INCIDENTAL_PHASES,
    DEFAULT_THRESHOLDS,
    DECISION_VALUES,
    DECISION_REASONS,
    DEFAULT_SEMANTIC_POLICY,
    decision_payload,
    token_payload,
    usage_by_session_type,
    analytics_payload,
    infer_phase_history,
    apply_phase_edits,
    normalized_thresholds,
    normalized_semantic_policy,
    semantic_workflow_evidence,
    helper_recommendation_payload,
    warning_state,
)
from session_reports import (  # noqa: E402,F401  (re-exported for consumers)
    report_number,
    usage_by_session_type_lines,
    report_percent,
    report_clip,
    report_table,
    report_date,
    report_timestamp,
    format_duration,
    render_status,
)
import session_analytics  # noqa: E402
import session_sources  # noqa: E402,F401  (module handle for tests and tuning)

CONTRACT_VERSION = 4
STATE_ROOT = Path(os.environ.get("SESSION_MONITOR_STATE_ROOT", Path.home() / ".codex" / "session-monitor"))
SERVER_STATE_PATH = STATE_ROOT / "server.json"
SERVER_LOG_PATH = STATE_ROOT / "server.log"
DEFAULT_PROJECT_CONFIG = TOOLS_ROOT / "project.example.json"


def claude_project_dir_name(project_root: Path) -> str:
    """Return the folder name Claude Code uses for a project's transcripts.

    Claude Code replaces every character that is not an ASCII letter or digit
    with "-", so "/a/.b_c d" becomes "-a--b-c-d".
    """
    return re.sub(r"[^A-Za-z0-9]", "-", str(project_root.resolve()))


def claude_project_sessions_root(project_root: Path) -> Path:
    return Path.home() / ".claude" / "projects" / claude_project_dir_name(project_root)


def load_project_config(path: Path) -> dict[str, Any]:
    try:
        config = json.loads(path.expanduser().read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SystemExit(f"Session monitor project config not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Session monitor project config is invalid JSON: {path}: {exc}") from exc
    if not isinstance(config, dict):
        raise SystemExit("Session monitor project config must be a JSON object.")
    return config


def configured_path(value: object, base: Path) -> Path:
    raw = os.path.expandvars(str(value or ""))
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (base / path).resolve()










def content_paths(*values: object) -> list[str]:
    text = "\n".join(str(value or "") for value in values)
    matches = re.findall(r"(?:/[^\s`'\"<>]+|(?:\.\.?/|[A-Za-z0-9_.-]+/)[^\s`'\"<>]+)", text)
    return list(dict.fromkeys(match.rstrip(".,:;)") for match in matches))


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")






































































class SessionMonitor:
    def __init__(
        self,
        sessions_root: Path,
        since: datetime | None = None,
        rollout: Path | None = None,
        *,
        agent: str = "codex",
        project_config: dict[str, Any] | None = None,
    ):
        self.sessions_root = sessions_root
        self.since = since
        self.explicit_rollout = rollout
        self.project_config = project_config or {}
        base = Path(str(self.project_config.get("_base") or Path.cwd()))
        category_path = configured_path(self.project_config.get("category_config") or DEFAULT_CATEGORY_CONFIG, base)
        self.category_config = load_category_config(category_path)
        prefixes = [str(value) for value in self.project_config.get("helper_path_prefixes", ["tools/", "scripts/"])]
        detect_helpers = helper_detector(prefixes)
        source_types = {
            "codex": CodexSessionSource,
            "claude": ClaudeSessionSource,
            "gemini": GeminiSessionSource,
            "junie": JunieSessionSource,
        }
        self.source = source_types.get(agent, CodexSessionSource)(sessions_root, detect_helpers)
        self.agent = self.source.name
        self.labels = dict(self.project_config.get("labels") or {})
        configured_project = str(self.labels.get("project") or "").strip()
        self.project_name = repository_name() if not configured_project else configured_project
        self.continuation = dict(self.project_config.get("continuation") or {})
        self.default_thresholds = normalized_thresholds(self.project_config.get("thresholds"))
        self.semantic_policy = normalized_semantic_policy(self.project_config.get("semantic_policy"))
        self.decision_available = self.project_config.get("decision_recording", True) is not False
        state_setting = STATE_ROOT if os.environ.get("SESSION_MONITOR_STATE_ROOT") else self.project_config.get("state_root") or STATE_ROOT
        self.state_root = configured_path(
            state_setting,
            base,
        )
        self.selected_session_id: str | None = None
        self.lock = threading.RLock()
        self.history_cache: dict[str, tuple[int, float, dict[str, Any]]] = {}
        # Shared by every live event stream so N dashboards cost one snapshot.
        self._cached_snapshot: tuple[float, dict[str, Any]] | None = None
        # Last state-file content written per path, to skip unchanged rewrites.
        self._saved_content: dict[Path, str] = {}
        # The transcript the most recent snapshot described.
        self._snapshot_rollout: Path | None = None

    def _target(self) -> Path:
        if self.explicit_rollout:
            return self.explicit_rollout
        if self.selected_session_id:
            for path in reversed(self.source.files(self.since)):
                metadata = self.source.metadata(path)
                if metadata.session_id == self.selected_session_id and metadata.session_type != "subagent":
                    return path
            self.selected_session_id = None
        return self.source.latest(self.since)

    def _state_path(self, session_id: str) -> Path:
        safe_id = "".join(char for char in session_id if char.isalnum() or char in "-_") or "unknown"
        return self.state_root / f"{safe_id}.json"

    def _load_parser_state(self, rollout: Path) -> ParserState:
        metadata = self.source.metadata(rollout)
        path = self._state_path(metadata.session_id or rollout.stem)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if (
                payload.get("rollout_file") != str(rollout)
                or payload.get("parser_version") != PARSER_STATE_VERSION
            ):
                return ParserState()
            return ParserState.from_json(payload.get("parser", {}))
        except (OSError, json.JSONDecodeError, TypeError):
            return ParserState()

    def _load_controls(self, session_id: str) -> dict[str, Any]:
        try:
            payload = json.loads(self._state_path(session_id).read_text(encoding="utf-8"))
            return dict(payload.get("controls") or {})
        except (OSError, json.JSONDecodeError, TypeError):
            return {}

    def _save(
        self,
        rollout: Path,
        state: ParserState,
        controls: dict[str, Any],
        session_id: str | None = None,
    ) -> None:
        self.state_root.mkdir(parents=True, exist_ok=True)
        target = self._state_path(session_id or state.session_id or rollout.stem)
        content = json.dumps({
            "rollout_file": str(rollout),
            "parser_version": PARSER_STATE_VERSION,
            "parser": asdict(state),
            "controls": controls,
        })
        if self._saved_content.get(target) == content and target.exists():
            return
        temporary = target.with_suffix(".tmp")
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(target)
        self._saved_content[target] = content

    def cached_snapshot(self, max_age: float = 1.0) -> dict[str, Any]:
        """Return a snapshot no older than max_age seconds, computing one if needed."""
        with self.lock:
            now = time.monotonic()
            if self._cached_snapshot and now - self._cached_snapshot[0] < max_age:
                return self._cached_snapshot[1]
            return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            payload = self._compute_snapshot()
            self._cached_snapshot = (time.monotonic(), payload)
            return payload

    def _compute_snapshot(self) -> dict[str, Any]:
        with self.lock:
            rollout = self._target()
            state = self.source.parse(rollout, self.category_config, self._load_parser_state(rollout))
            session_id = state.session_id or rollout.stem
            controls = self._load_controls(session_id)
            phases = apply_phase_edits(infer_phase_history(state.turns), controls)
            override = controls.get("phase_override")
            current_phase = override or (phases[-1]["name"] if phases else "Unknown")
            phase_source = "confirmed" if override else ("likely" if phases else "unknown")
            tokens = token_payload(state)
            analytics = analytics_payload(state)
            warning = warning_state(
                state.turns,
                phases,
                controls.get("dismissed_warning"),
                controls.get("thresholds"),
                tokens["context"]["used_ratio"],
                self.default_thresholds,
                self.semantic_policy,
            )
            helper_recommendations = helper_recommendation_payload(
                state.turns,
                self.project_config.get("helper_recommendations"),
                self.semantic_policy,
            )
            children = self.source.children(session_id, self.since)
            session_repository = self.source.repository(rollout) or self.project_name
            started = parse_timestamp(state.session_started_at)
            elapsed = max(0, int((datetime.now(timezone.utc) - started).total_seconds())) if started else None
            counts = Counter(str(turn.get("category") or "other") for turn in state.turns)
            helper_turns = sum(bool(turn.get("helper_invocations")) for turn in state.turns)
            helper_counts = Counter(
                helper
                for turn in state.turns
                for helper in turn.get("helper_invocations", [])
            )
            self._save(rollout, state, controls, session_id)
            self._snapshot_rollout = rollout
            return {
                "contract_version": CONTRACT_VERSION,
                "generated_at": iso_now(),
                "source": {
                    "agent": self.agent,
                    "project": session_repository,
                    "capabilities": dict(state.telemetry_availability),
                },
                "session": {
                    "id": session_id,
                    "started_at": state.session_started_at,
                    "elapsed_seconds": elapsed,
                    "completed_turns": len(state.turns),
                    "turn_in_progress": state.turn_in_progress,
                    "is_latest": self.selected_session_id is None,
                },
                "phase": {
                    "current": current_phase,
                    "source": phase_source,
                    "history": phases,
                },
                "categories": dict(counts),
                "helpers": {
                    "turns": helper_turns,
                    "coverage": round(helper_turns / len(state.turns), 4) if state.turns else 0.0,
                    "invocations": dict(helper_counts),
                },
                "helper_recommendations": helper_recommendations,
                "tokens": tokens,
                "analytics": analytics,
                "subagents": children,
                "warning": warning,
                "decision": decision_payload(controls, self.decision_available),
            }

    def _update_controls(self, update: Callable[[dict[str, Any], dict[str, Any]], None]) -> None:
        """Apply a control change to the session the current snapshot shows.

        The snapshot and the save use the same transcript and session id under
        one lock, so a newer session appearing mid-request cannot receive the
        change, and a session without saved parser state is not mis-filed.
        """
        with self.lock:
            snapshot = self.snapshot()
            rollout = self._snapshot_rollout
            session_id = snapshot["session"]["id"]
            state = self._load_parser_state(rollout)
            controls = self._load_controls(session_id)
            update(controls, snapshot)
            self._save(rollout, state, controls, session_id)

    def set_phase(self, phase: str | None) -> None:
        self._update_controls(lambda controls, _snapshot: controls.__setitem__("phase_override", phase))

    def dismiss_warning(self) -> None:
        self._update_controls(
            lambda controls, snapshot: controls.__setitem__("dismissed_warning", snapshot["warning"]["key"])
        )

    def record_decision(self, value: str, reason: str) -> None:
        if not self.decision_available:
            raise ValueError("Decision recording is unavailable for this monitor configuration.")
        if value not in DECISION_VALUES:
            raise ValueError(f"Decision must be one of: {', '.join(DECISION_VALUES)}")
        if reason not in DECISION_REASONS:
            raise ValueError(f"Decision reason must be one of: {', '.join(DECISION_REASONS)}")

        def update(controls: dict[str, Any], snapshot: dict[str, Any]) -> None:
            controls["decision"] = {
                "session_id": snapshot["session"]["id"],
                "recorded_at": iso_now(),
                "value": value,
                "reason": reason,
            }

        self._update_controls(update)

    def clear_decision(self) -> None:
        if not self.decision_available:
            raise ValueError("Decision recording is unavailable for this monitor configuration.")
        self._update_controls(lambda controls, _snapshot: controls.pop("decision", None))

    def edit_phase(self, action: str, index: int, name: str = "") -> None:
        if action == "rename":
            clean_name = name.strip()[:60]
            if not clean_name:
                raise ValueError("Phase name is required.")
        elif action == "merge":
            if index <= 0:
                raise ValueError("The first phase cannot merge into a previous phase.")
        elif action != "reset":
            raise ValueError(f"Unknown phase edit action: {action}")

        def update(controls: dict[str, Any], _snapshot: dict[str, Any]) -> None:
            if action == "rename":
                controls.setdefault("phase_names", {})[str(index)] = name.strip()[:60]
            elif action == "merge":
                merges = controls.setdefault("phase_merges", [])
                if index not in merges:
                    merges.append(index)
            else:
                controls.pop("phase_names", None)
                controls.pop("phase_merges", None)

        self._update_controls(update)

    def set_thresholds(self, supplied: object) -> None:
        thresholds = normalized_thresholds(supplied)
        self._update_controls(lambda controls, _snapshot: controls.__setitem__("thresholds", thresholds))

    def reset_thresholds(self) -> None:
        self._update_controls(lambda controls, _snapshot: controls.pop("thresholds", None))

    def select_session(self, session_id: str | None) -> None:
        with self.lock:
            self.selected_session_id = session_id or None
            self.snapshot()

    def recent_sessions(self, limit: int = 12) -> dict[str, Any]:
        with self.lock:
            items: list[dict[str, Any]] = []
            selected_id = self.snapshot()["session"]["id"]
            files = [
                path
                for path in self.source.files(self.since)
                if self.source.metadata(path).session_type != "subagent"
            ][-max(1, limit):]
            for path in reversed(files):
                stat = path.stat()
                key = str(path)
                cached = self.history_cache.get(key)
                if cached and cached[0] == stat.st_size and cached[1] == stat.st_mtime:
                    item = dict(cached[2])
                else:
                    state = self.source.parse(path, self.category_config, None)
                    phases = infer_phase_history(state.turns)
                    tokens = token_payload(state)
                    started = parse_timestamp(state.session_started_at)
                    elapsed = max(0, int(stat.st_mtime - started.timestamp())) if started else None
                    categories = Counter(str(turn.get("category") or "other") for turn in state.turns)
                    warning = warning_state(
                        state.turns,
                        phases,
                        None,
                        None,
                        tokens["context"]["used_ratio"],
                        self.default_thresholds,
                        self.semantic_policy,
                    )
                    children = self.source.children(state.session_id, self.since)
                    item = {
                        "id": state.session_id or path.stem,
                        "started_at": state.session_started_at,
                        "elapsed_seconds": elapsed,
                        "completed_turns": len(state.turns),
                        "categories": dict(categories),
                        "total_tokens": tokens["session"]["total_tokens"],
                        "warning": warning["severity"],
                        "subagents": (
                            children["active"] + children["completed"]
                            if children.get("available") else None
                        ),
                        "repository": self.source.repository(path) or self.project_name,
                    }
                    self.history_cache[key] = (stat.st_size, stat.st_mtime, dict(item))
                item["selected"] = item["id"] == selected_id
                items.append(item)
            return {"sessions": items}

    def continuation_prompt(self, payload: object) -> dict[str, str]:
        supplied = payload if isinstance(payload, dict) else {}
        snapshot = self.snapshot()

        def clean(field: str, limit: int = 2000) -> str:
            return str(supplied.get(field) or "").strip()[:limit]

        files = [
            line.strip()
            for line in clean("files", 4000).splitlines()
            if (
                line.strip()
                and not line.strip().startswith(("/", "~"))
                and ".." not in Path(line.strip()).parts
            )
        ][:20]
        project = self.project_name
        goal = clean("goal") or str(self.continuation.get("goal") or f"Continue the current {project} work.")
        completed = clean("completed") or f"Completed {snapshot['session']['completed_turns']} turns; current phase is {snapshot['phase']['current']}."
        remaining = clean("remaining") or snapshot["warning"]["recommended_action"]
        constraints = clean("constraints") or str(self.continuation.get("constraints") or "Preserve current behavior and verify the narrow owning seam.")
        lines = [
            str(self.continuation.get("mode") or "Mode: Builder"),
            str(self.continuation.get("system") or f"Project: {project}"),
            f"Goal: {goal}",
            "",
            "Completed:",
            completed,
            "",
            "Remaining:",
            remaining,
            "",
            "Constraints:",
            constraints,
        ]
        if files:
            lines.extend(["", "Relevant files:", *[f"- {path}" for path in files]])
        lines.extend([
            "",
            f"Session context: {snapshot['session']['completed_turns']} completed turns; phase {snapshot['phase']['current']}; warning {snapshot['warning']['severity']}.",
            "Stopping point: finish the remaining slice above, verify it, and hand back any distinct follow-up separately.",
        ])
        return {"prompt": "\n".join(lines)}

    def _report_paths(self, scope: str) -> list[Path]:
        if scope == "current":
            with self.lock:
                return [self._target()]
        paths = [path for path in self.source.files(self.since) if self.source.metadata(path).session_type != "subagent"]
        return paths[-30:] if scope == "last-30" else paths

    def usage_by_session_type(self, scope: str) -> dict[str, Any]:
        """Token usage for a report scope, split into primary, delegated, and unknown sessions.

        The scope's primary sessions (current: the target; last-30: the latest 30; all: every
        one) are always included. A delegated session is included when its parent is a selected
        session or an already-included delegated session, so nested sub-agents count. Scope "all"
        includes every session, including legacy forks of sessions that have since gone. Sessions
        of unknown type are included only in scope "all", because nothing ties them to a selection.
        """
        selected = set(self._report_paths(scope))
        files = self.source.files(self.since)
        metadata = {path: self.source.metadata(path) for path in files}
        included = set(files) if scope == "all" else set(selected)
        known_ids = {metadata[path].session_id for path in included if path in metadata}
        grew = scope != "all"
        while grew:
            grew = False
            for path in files:
                item = metadata[path]
                if path not in included and item.session_type == "subagent" and item.parent_session_id in known_ids:
                    included.add(path)
                    known_ids.add(item.session_id)
                    grew = True
        sessions = []
        for path in files:
            if path not in included:
                continue
            state = self.source.parse(path, self.category_config, None)
            sessions.append((
                metadata[path].session_type,
                state.turns,
                bool(state.telemetry_availability.get("tokens", True)),
                state.in_progress_token_usage,
            ))
        result = usage_by_session_type(sessions)
        result["scope"] = scope
        return result

    def content_snapshot(self) -> dict[str, Any]:
        with self.lock:
            path = self._target()
        state = self.source.parse(path, self.category_config, None)
        return {
            "warning": "Sensitive prompts, responses, tool-call arguments, commands, and paths are included by explicit request.",
            "session_id": state.session_id or path.stem,
            "repository": self.source.repository(path) or self.project_name,
            "turns": [{
                "turn": turn.get("turn_index"),
                "prompt": turn.get("user_message") or "",
                "response": turn.get("last_agent_message") or "",
                "commands": turn.get("commands") or [],
                "tool_calls": turn.get("tool_calls") or [{"name": "command", "arguments": command} for command in turn.get("commands", [])],
                "paths": content_paths(turn.get("user_message"), turn.get("last_agent_message"), *(turn.get("commands") or [])),
            } for turn in state.turns],
        }

    def report_filename(self, scope: str, include_content: bool = False, report_paths: list[Path] | None = None) -> str:
        """The default file name for a report, without building the report."""
        if scope not in {"current", "last-30", "all"}:
            raise ValueError("Report scope must be current, last-30, or all.")
        report_paths = self._report_paths(scope) if report_paths is None else report_paths
        now_stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        if scope == "current" and report_paths:
            state = self.source.parse(report_paths[0], self.category_config, None)
            started = re.sub(r"[^0-9]", "", str(state.session_started_at or ""))[:14] or now_stamp
            identity = re.sub(r"[^A-Za-z0-9_-]", "_", state.session_id or report_paths[0].stem)[:80]
            filename = f"session-report-{identity}-{started}.md"
        else:
            filename = f"session-report-{scope}-{now_stamp}.md"
        if include_content:
            filename = filename.removesuffix(".md") + "-sensitive.md"
        return filename

    def generated_report(self, scope: str, include_content: bool = False) -> dict[str, str]:
        if scope not in {"current", "last-30", "all"}:
            raise ValueError("Report scope must be current, last-30, or all.")
        report_paths = self._report_paths(scope)
        if scope == "current":
            snapshot = self.snapshot()
            sessions = [{
                "repository": snapshot["source"]["project"],
                "started_at": snapshot["session"]["started_at"],
                "completed_turns": snapshot["session"]["completed_turns"],
                "total_tokens": snapshot["tokens"]["session"]["total_tokens"],
                "warning": snapshot["warning"]["severity"],
                "categories": snapshot["categories"],
            }]
        else:
            sessions = self.recent_sessions(30 if scope == "last-30" else 100000)["sessions"]
        categories = Counter()
        for item in sessions:
            categories.update(item["categories"])
        lines = [
            "# Session Support Report", "",
            f"- Agent: `{self.agent}`", f"- Scope: `{scope}`", f"- Sessions: {len(sessions)}", "",
            "## Categories", "", "| Category | Turns |", "| --- | ---: |",
            *[f"| {name} | {count} |" for name, count in categories.most_common()], "",
            "## Sessions", "", "| Repository | Started | Turns | Tokens | Warning |", "| --- | --- | ---: | ---: | --- |",
        ]
        for item in sessions:
            lines.append(f"| {item.get('repository') or self.project_name} | {item.get('started_at') or 'unknown'} | {item['completed_turns']} | {item['total_tokens'] if item['total_tokens'] is not None else 'unavailable'} | {item['warning']} |")
        lines.append("")
        lines.extend(usage_by_session_type_lines(self.usage_by_session_type(scope)))
        if include_content:
            lines.extend(["", "> WARNING: This report includes prompts, responses, tool-call arguments, commands, and paths by explicit request."])
            for path in report_paths:
                state = self.source.parse(path, self.category_config, None)
                lines.extend(["", f"## Session Content: {state.session_id or path.stem}", ""])
                for turn in state.turns:
                    commands = turn.get("commands") or []
                    tool_calls = turn.get("tool_calls") or []
                    paths = content_paths(turn.get("user_message"), turn.get("last_agent_message"), *commands)
                    lines.extend([
                        f"### Turn {turn.get('turn_index')}", "",
                        "**Prompt**", "", str(turn.get("user_message") or "<none>"), "",
                        "**Response**", "", str(turn.get("last_agent_message") or "<none>"), "",
                        "**Commands**", "", *(f"- `{command}`" for command in commands),
                        "", "**Tool calls**", "", *(f"- `{item.get('name') or 'tool'}`: `{item.get('arguments') or '<none>'}`" for item in tool_calls if isinstance(item, dict)),
                        "", "**Paths**", "", *(f"- `{value}`" for value in paths), "",
                    ])
        filename = self.report_filename(scope, include_content, report_paths)
        return {"scope": scope, "include_content": include_content, "filename": filename, "content": "\n".join(lines) + "\n"}

    def generated_session_reports(
        self,
        scope: str,
        include_content: bool = False,
    ) -> list[dict[str, str]]:
        if scope not in {"current", "last-30", "all"}:
            raise ValueError("Report scope must be current, last-30, or all.")

        reports: list[dict[str, str]] = []
        for path in self._report_paths(scope):
            reports.append(self._generated_detailed_session_report(path, include_content))
        return reports

    def _generated_detailed_session_report(
        self,
        path: Path,
        include_content: bool,
    ) -> dict[str, str]:
        state = self.source.parse(path, self.category_config, None)
        session_id = state.session_id or path.stem
        label = session_id[:12]
        turns = state.turns
        tokens = token_payload(state)
        total = tokens["session"]
        analytics = analytics_payload(state)
        categories = analytics["category_costs"]
        diagnostics = analytics["turn_diagnostics"]
        helper_counts = Counter(
            helper
            for turn in turns
            for helper in turn.get("helper_invocations", [])
        )
        helper_turns = sum(bool(turn.get("helper_invocations")) for turn in turns)
        helper_invocations = sum(helper_counts.values())
        cache_ratios = [
            point["cached_input_tokens"] / point["input_tokens"]
            for point in tokens["trend"]
            if point.get("cached_input_tokens") is not None and point.get("input_tokens")
        ]
        average_cache_ratio = sum(cache_ratios) / len(cache_ratios) if cache_ratios else None
        phases = infer_phase_history(turns)
        warning = warning_state(
            turns,
            phases,
            None,
            context_ratio=tokens["context"]["used_ratio"],
            baseline_thresholds=self.default_thresholds,
            semantic_policy=self.semantic_policy,
        )
        started = state.session_started_at
        generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines = [
            f"# Token Usage Session Report: {label}",
            "",
            "[Back To Aggregate Report](../README.md)",
            "",
            (
                f"_Generated {generated} from sensitive `{self.agent}` session telemetry._"
                if include_content
                else f"_Generated {generated} from sanitized `{self.agent}` session telemetry._"
            ),
            "",
            "## Summary",
            *report_table(["Metric", "Value"], [
                ["Session", label],
                ["Started", report_timestamp(started)],
                ["Session Id", session_id],
                ["Turns", report_number(len(turns))],
                ["Categories", report_number(len(categories))],
                ["Total Tokens", report_number(total.get("total_tokens"))],
                ["Input Tokens", report_number(total.get("input_tokens"))],
                ["Cached Input Tokens", report_number(total.get("cached_input_tokens"))],
                ["Uncached Input Tokens", report_number(total.get("uncached_input_tokens"))],
                ["Output Tokens", report_number(total.get("output_tokens"))],
                ["Reasoning Output Tokens", report_number(total.get("reasoning_output_tokens"))],
                ["Average Cache Ratio", report_percent(average_cache_ratio)],
                ["Helper Script Invocations", report_number(helper_invocations)],
                ["Turns With Helper Usage", report_number(helper_turns)],
                ["Helper Turn Coverage", report_percent(helper_turns / len(turns) if turns else 0)],
                ["Unique Helpers Used", report_number(len(helper_counts))],
            ]),
            "",
            "## Tool-First Compliance",
            *report_table(["Metric", "Value"], [
                ["Helper script invocations", report_number(helper_invocations)],
                ["Turns with helper usage", report_number(helper_turns)],
                ["Helper turn coverage", report_percent(helper_turns / len(turns) if turns else 0)],
                ["Unique helpers used", report_number(len(helper_counts))],
            ]),
            "",
            "### Split-Warning Heuristics",
            *report_table(["Metric", "Value"], [
                ["Flags", ", ".join(warning["triggered_rules"]) or "none"],
                ["Recommendation", warning["recommended_action"]],
            ]),
            "",
        ]
        if helper_counts:
            lines.extend(report_table(
                ["Helper Script", "Invocations"],
                [[name, report_number(count)] for name, count in helper_counts.most_common()],
            ))
            lines.append("")

        uncached = total.get("uncached_input_tokens")
        cached = total.get("cached_input_tokens")
        output = total.get("output_tokens")
        reasoning = total.get("reasoning_output_tokens")
        if all(value is not None for value in (uncached, cached, output, reasoning)):
            lines.extend([
                "## Composition",
                "```mermaid",
                "pie showData",
                f'  title "{label} Token Composition"',
                f'  "Uncached Input" : {uncached}',
                f'  "Cached Input" : {cached}',
                f'  "Output" : {output}',
                f'  "Reasoning Output" : {reasoning}',
                "```",
                "",
            ])

        lines.extend([
            "## Category Breakdown",
            *report_table(
                ["Category", "Turns", "Total Tokens", "Uncached Input", "Output", "Cache Ratio"],
                [
                    [
                        name,
                        report_number(values["turns"]),
                        report_number(values["total_tokens"]),
                        report_number(values["uncached_input_tokens"]),
                        report_number(values["output_tokens"]),
                        report_percent(values["cache_ratio"]),
                    ]
                    for name, values in sorted(
                        categories.items(),
                        key=lambda item: (-item[1]["total_tokens"], item[0]),
                    )
                ],
            ),
            "",
        ])

        trend = tokens["trend"]
        if trend:
            maximum = max(int(point.get("total_tokens") or 0) for point in trend)
            lines.extend([
                "## Turn Trend",
                "```mermaid",
                "xychart-beta",
                f'  title "{label} Total Tokens By Turn"',
                "  x-axis [" + ", ".join(f'"T{point["turn"]}"' for point in trend) + "]",
                f'  y-axis "Tokens" 0 --> {max(1, maximum)}',
                "  bar [" + ", ".join(str(point.get("total_tokens") or 0) for point in trend) + "]",
                "```",
                "",
            ])

        top = sorted(diagnostics, key=lambda item: item["total_tokens"], reverse=True)[:10]
        if top:
            maximum = max(item["total_tokens"] for item in top)
            lines.extend(["### Highest-Cost Turns (ASCII)", "```text"])
            for item in top:
                width = max(1, round((item["total_tokens"] / maximum) * 28)) if maximum else 0
                lines.append(f'T{item["turn"]:>3} {"█" * width} {item["total_tokens"]:,}')
            lines.extend(["```", ""])

        turn_by_index = {int(turn.get("turn_index") or 0): turn for turn in turns}
        high_headers = [
            "Turn", "Date", "Total Tokens", "Uncached In", "Output", "Reasoning",
            "Duration ms", "TTFT ms", "Category", "Tool Calls",
        ]
        if include_content:
            high_headers.extend(["User Prompt", "Last Agent Message"])
        high_rows: list[list[str]] = []
        for item in top:
            turn = turn_by_index.get(item["turn"], {})
            usage = normalize_token_usage(turn.get("token_usage"))
            row = [
                f'T{item["turn"]}',
                report_date(turn.get("completed_at"), started),
                report_number(usage["total_tokens"]),
                report_number(max(0, usage["input_tokens"] - usage["cached_input_tokens"])),
                report_number(usage["output_tokens"]),
                report_number(usage["reasoning_output_tokens"]),
                report_number(item.get("duration_ms")),
                report_number(item.get("ttft_ms")),
                item["category"],
                report_number(item["tool_calls"]),
            ]
            if include_content:
                row.extend([
                    report_clip(turn.get("user_message")),
                    report_clip(turn.get("last_agent_message")),
                ])
            high_rows.append(row)
        lines.extend(["## Highest-Cost Turns", *report_table(high_headers, high_rows), ""])

        def diagnostic_rows(items: list[dict[str, Any]], metric: str) -> list[list[str]]:
            rows: list[list[str]] = []
            for item in items:
                turn = turn_by_index.get(item["turn"], {})
                rows.append([
                    f'T{item["turn"]}',
                    report_date(turn.get("completed_at"), started),
                    report_number(item.get(metric)),
                    report_number(item["total_tokens"]),
                    report_number(item["tool_calls"]),
                    report_clip(turn.get("last_agent_message")) if include_content else "redacted",
                ])
            return rows

        timed_ttft = sorted(
            [item for item in diagnostics if item.get("ttft_ms") is not None],
            key=lambda item: item["ttft_ms"],
            reverse=True,
        )[:5]
        timed_duration = sorted(
            [item for item in diagnostics if item.get("duration_ms") is not None],
            key=lambda item: item["duration_ms"],
            reverse=True,
        )[:5]
        low_cache = sorted(
            [item for item in diagnostics if item.get("cache_ratio") is not None],
            key=lambda item: item["cache_ratio"],
        )[:5]
        lines.extend(["## Problem Areas", "### Slowest Time-To-First-Token"])
        if timed_ttft:
            lines.extend(report_table(
                ["Turn", "Date", "TTFT ms", "Total Tokens", "Tool Calls", "Last Agent Message"],
                diagnostic_rows(timed_ttft, "ttft_ms"),
            ))
        else:
            lines.append("Turn timing telemetry is unavailable.")
        lines.extend(["", "### Longest Turn Duration"])
        if timed_duration:
            lines.extend(report_table(
                ["Turn", "Date", "Duration ms", "Total Tokens", "Tool Calls", "Last Agent Message"],
                diagnostic_rows(timed_duration, "duration_ms"),
            ))
        else:
            lines.append("Turn timing telemetry is unavailable.")
        lines.extend(["", "### Lowest Cache Ratio Turns"])
        if low_cache:
            cache_rows: list[list[str]] = []
            for item in low_cache:
                turn = turn_by_index.get(item["turn"], {})
                cache_rows.append([
                    f'T{item["turn"]}',
                    report_date(turn.get("completed_at"), started),
                    report_percent(item["cache_ratio"]),
                    report_number(item["uncached_input_tokens"]),
                    report_number(item["total_tokens"]),
                    report_number(item["tool_calls"]),
                    report_clip(turn.get("last_agent_message")) if include_content else "redacted",
                ])
            lines.extend(report_table(
                ["Turn", "Date", "Cache Ratio", "Uncached Input", "Total Tokens", "Tool Calls", "Last Agent Message"],
                cache_rows,
            ))
        else:
            lines.append("Cache telemetry is unavailable.")

        if not include_content:
            lines.extend([
                "",
                "> NOTE: Prompts, responses, commands, and paths are omitted from this sanitized report. Use `--include-content` only when explicitly required.",
            ])
        else:
            lines.extend([
                "",
                "> WARNING: This report includes prompts, responses, tool-call arguments, commands, and paths by explicit request.",
                "",
                "## Sensitive Turn Content",
            ])
            for turn in turns:
                commands = turn.get("commands") or []
                tool_calls = turn.get("tool_calls") or []
                paths = content_paths(
                    turn.get("user_message"),
                    turn.get("last_agent_message"),
                    *commands,
                )
                lines.extend([
                    "",
                    f"### Turn {turn.get('turn_index')}",
                    "",
                    "**Prompt**",
                    "",
                    str(turn.get("user_message") or "<none>"),
                    "",
                    "**Response**",
                    "",
                    str(turn.get("last_agent_message") or "<none>"),
                    "",
                    "**Commands**",
                    "",
                    *(f"- `{command}`" for command in commands),
                    "",
                    "**Tool calls**",
                    "",
                    *(
                        f"- `{item.get('name') or 'tool'}`: `{item.get('arguments') or '<none>'}`"
                        for item in tool_calls
                        if isinstance(item, dict)
                    ),
                    "",
                    "**Paths**",
                    "",
                    *(f"- `{value}`" for value in paths),
                ])
        started_stamp = re.sub(r"[^0-9]", "", str(started or ""))[:8] or "unknown-date"
        identity = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:80]
        filename = f"token-usage-{started_stamp}-{identity}.md"
        if include_content:
            filename = filename.removesuffix(".md") + "-sensitive.md"
        return {
            "scope": "current",
            "include_content": include_content,
            "filename": filename,
            "content": "\n".join(lines) + "\n",
        }














MAX_POST_BYTES = 1_000_000
HTML_PATH = Path(os.environ.get("SESSION_MONITOR_DASHBOARD", TOOLS_ROOT / "web" / "index.html"))


def state_event(monitor: SessionMonitor) -> str:
    """Return the next server-sent event for a live state stream."""
    try:
        data = json.dumps(monitor.cached_snapshot(), separators=(",", ":"))
    except Exception as exc:  # e.g. a transcript caught mid-write
        # An SSE comment keeps the stream open; clients ignore it and keep
        # their last good state until the next tick.
        reason = " ".join(str(exc).split())[:200]
        return f": snapshot unavailable: {reason}\n\n"
    return f"event: state\ndata: {data}\n\n"


def make_handler(monitor: SessionMonitor):
    instance_token = os.environ.get("SESSION_MONITOR_INSTANCE_TOKEN", "")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _json(self, payload: object, status: HTTPStatus = HTTPStatus.OK) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _allowed_hosts(self) -> set[str]:
            port = self.server.server_port
            return {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}

        def _discard_body(self) -> None:
            # Read a rejected request's body so closing the socket does not
            # reset the connection before the client sees the error reply.
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return
            if 0 < length <= MAX_POST_BYTES:
                self.rfile.read(length)

        def _reject_foreign_request(self, *, post: bool) -> bool:
            """Reject DNS-rebinding and cross-site requests; return True when rejected.

            The server binds to loopback, but a browser will still deliver
            requests from any page. Requiring a loopback Host defeats DNS
            rebinding; requiring a same-origin Origin and a JSON content type on
            POST forces cross-site writes through a CORS preflight this server
            never approves.
            """
            allowed = self._allowed_hosts()
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in allowed:
                if post:
                    self._discard_body()
                self._json({"error": "forbidden host"}, HTTPStatus.FORBIDDEN)
                return True
            origin = (self.headers.get("Origin") or "").strip().lower()
            if origin and origin not in {f"http://{value}" for value in allowed}:
                if post:
                    self._discard_body()
                self._json({"error": "forbidden origin"}, HTTPStatus.FORBIDDEN)
                return True
            if post:
                content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if content_type != "application/json":
                    self._discard_body()
                    self._json(
                        {"error": "Content-Type must be application/json"},
                        HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    )
                    return True
            return False

        def do_GET(self) -> None:  # noqa: N802
            if self._reject_foreign_request(post=False):
                return
            route = urlparse(self.path).path
            if route == "/api/health":
                self._json({
                    "service": "engineering-session-monitor",
                    "instance_token": instance_token,
                    # False when the checkout moved after this process started:
                    # the APIs still answer from memory but `/` cannot be served.
                    "dashboard": HTML_PATH.is_file(),
                })
                return
            if route == "/api/state":
                try:
                    self._json(monitor.snapshot())
                except Exception as exc:  # dashboard must surface parser errors
                    self._json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            if route == "/api/history":
                try:
                    self._json(monitor.recent_sessions())
                except Exception as exc:
                    self._json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            if route == "/api/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                try:
                    while True:
                        self.wfile.write(state_event(monitor).encode("utf-8"))
                        self.wfile.flush()
                        time.sleep(1.0)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return
            if route in {"/", "/index.html"}:
                try:
                    data = HTML_PATH.read_bytes()
                except OSError:
                    message = (
                        f"Session monitor dashboard not found at {HTML_PATH}.\n"
                        "The tools folder moved after this server started. Run "
                        "the monitor restart command from the current checkout.\n"
                    ).encode("utf-8")
                    self.send_response(HTTPStatus.SERVICE_UNAVAILABLE)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(message)))
                    self.end_headers()
                    self.wfile.write(message)
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            if self._reject_foreign_request(post=True):
                return
            route = urlparse(self.path).path
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > MAX_POST_BYTES:
                    raise ValueError("request body too large")
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    raise ValueError("request body must be a JSON object")
                if route == "/api/phase":
                    value = str(payload.get("phase") or "").strip()
                    monitor.set_phase(None if value.lower() == "auto" else value)
                elif route == "/api/dismiss-warning":
                    monitor.dismiss_warning()
                elif route == "/api/decision":
                    value = str(payload.get("value") or "")
                    if value == "clear":
                        monitor.clear_decision()
                    else:
                        monitor.record_decision(value, str(payload.get("reason") or ""))
                elif route == "/api/phase-history":
                    monitor.edit_phase(
                        str(payload.get("action") or ""),
                        int(payload.get("index") or 0),
                        str(payload.get("name") or ""),
                    )
                elif route == "/api/thresholds":
                    if payload.get("reset"):
                        monitor.reset_thresholds()
                    else:
                        monitor.set_thresholds(payload)
                elif route == "/api/session":
                    monitor.select_session(str(payload.get("id") or "") or None)
                elif route == "/api/continuation":
                    self._json(monitor.continuation_prompt(payload))
                    return
                elif route == "/api/report":
                    self._json(monitor.generated_report(
                        str(payload.get("scope") or "last-30"),
                        bool(payload.get("include_content")),
                    ))
                    return
                elif route == "/api/content":
                    self._json(monitor.content_snapshot())
                    return
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self._json(monitor.snapshot())
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:  # e.g. no session files yet; reply instead of dropping
                self._json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    return Handler


def create_server(monitor: SessionMonitor, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(monitor))


def warning_exit(snapshot: dict[str, Any]) -> int:
    return 1 if snapshot["warning"]["severity"] in {"advisory", "split"} else 0


def load_server_state() -> dict[str, Any] | None:
    try:
        payload = json.loads(SERVER_STATE_PATH.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def read_health(port: int, timeout: float = 0.5) -> dict[str, Any] | None:
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
            return payload if isinstance(payload, dict) else None
    except (OSError, ValueError):
        return None


def matching_server(state: dict[str, Any] | None) -> bool:
    if not state:
        return False
    try:
        health = read_health(int(state["port"]))
    except (KeyError, TypeError, ValueError):
        return False
    return bool(
        health
        and health.get("service") == "engineering-session-monitor"
        and health.get("instance_token") == state.get("instance_token")
    )


def serves_dashboard(state: dict[str, Any] | None) -> bool:
    """True when the server's own checkout still has the dashboard page."""
    if not state:
        return False
    try:
        health = read_health(int(state["port"]))
    except (KeyError, TypeError, ValueError):
        return False
    return bool(health and health.get("dashboard") is True)


def choose_port(requested_port: int) -> int:
    if requested_port:
        return requested_port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def save_server_state(payload: dict[str, Any]) -> None:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    temporary = SERVER_STATE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    temporary.replace(SERVER_STATE_PATH)


def start_background_server(args: argparse.Namespace, *, open_browser: bool = True) -> int:
    existing = load_server_state()
    if matching_server(existing) and not serves_dashboard(existing):
        # A server started from a since-moved checkout answers health but not `/`.
        print("Session monitor is running from a moved checkout; restarting it.")
        stopped = stop_background_server()
        if stopped:
            return stopped
        existing = load_server_state()
    if matching_server(existing):
        url = f"http://127.0.0.1:{existing['port']}/"
        print(f"Session monitor already running: {url}")
        if open_browser:
            webbrowser.open(url)
        return 0

    if existing:
        SERVER_STATE_PATH.unlink(missing_ok=True)
    port = choose_port(args.port)
    token = secrets.token_urlsafe(24)
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--agent",
        args.agent,
        "--project-config",
        str(args.project_config.expanduser().resolve()),
        "--sessions-root",
        str(args.sessions_root.expanduser()),
    ]
    if args.since:
        command.extend(["--since", args.since])
    if args.rollout:
        command.extend(["--rollout", str(args.rollout.expanduser().resolve())])
    command.extend(["serve", "--port", str(port)])
    environment = os.environ.copy()
    environment["SESSION_MONITOR_INSTANCE_TOKEN"] = token
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    log_handle = SERVER_LOG_PATH.open("a", encoding="utf-8")
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            env=environment,
            start_new_session=True,
        )
    finally:
        log_handle.close()
    state = {
        "pid": process.pid,
        "port": port,
        "instance_token": token,
        "started_at": iso_now(),
        "log_file": str(SERVER_LOG_PATH),
    }
    save_server_state(state)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if process.poll() is not None:
            SERVER_STATE_PATH.unlink(missing_ok=True)
            print(f"Session monitor failed to start. See {SERVER_LOG_PATH}", file=sys.stderr)
            return 2
        if matching_server(state):
            url = f"http://127.0.0.1:{port}/"
            print(f"Session monitor started: {url}")
            if open_browser:
                webbrowser.open(url)
            return 0
        time.sleep(0.1)
    process.terminate()
    SERVER_STATE_PATH.unlink(missing_ok=True)
    print(f"Session monitor did not become ready. See {SERVER_LOG_PATH}", file=sys.stderr)
    return 2


def stop_background_server() -> int:
    state = load_server_state()
    if not state:
        print("Session monitor is not running.")
        return 0
    if not matching_server(state):
        SERVER_STATE_PATH.unlink(missing_ok=True)
        print("Removed stale session-monitor state; no matching server was running.")
        return 0
    try:
        pid = int(state["pid"])
        os.kill(pid, 15)
    except (KeyError, TypeError, ValueError, ProcessLookupError):
        SERVER_STATE_PATH.unlink(missing_ok=True)
        print("Session monitor was already stopped.")
        return 0
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if not matching_server(state):
            SERVER_STATE_PATH.unlink(missing_ok=True)
            print("Session monitor stopped.")
            return 0
        time.sleep(0.1)
    print(f"Session monitor did not stop within 5 seconds (PID {pid}).", file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Live local agent session monitor.")
    parser.add_argument("--agent", choices=("codex", "claude", "gemini", "junie"), help="Session source adapter.")
    parser.add_argument("--project-config", type=Path, default=DEFAULT_PROJECT_CONFIG)
    parser.add_argument("--sessions-root", type=Path)
    parser.add_argument("--since", help="ISO date/timestamp discovery cutoff.")
    parser.add_argument("--rollout", type=Path, help="Monitor one explicit rollout fixture/file.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("status")
    subparsers.add_parser("json")
    watch = subparsers.add_parser("watch")
    watch.add_argument("--interval", type=float, default=1.0)
    phase = subparsers.add_parser("phase")
    phase.add_argument("name", help="Phase name, or 'auto'.")
    subparsers.add_parser("dismiss-warning")
    decision = subparsers.add_parser("decision")
    decision.add_argument("value", choices=(*DECISION_VALUES, "clear"))
    decision.add_argument("--reason", choices=DECISION_REASONS)
    start = subparsers.add_parser("start")
    start.add_argument("--port", type=int, default=0)
    start.add_argument("--no-open", action="store_true", help=argparse.SUPPRESS)
    stop = subparsers.add_parser("stop")
    restart = subparsers.add_parser("restart")
    restart.add_argument("--port", type=int, default=0)
    restart.add_argument("--no-open", action="store_true", help=argparse.SUPPRESS)
    for name in ("serve", "open"):
        command = subparsers.add_parser(name)
        command.add_argument("--port", type=int, default=0)
    return parser


def main(argv: list[str] | None = None) -> int:
    global STATE_ROOT, SERVER_STATE_PATH, SERVER_LOG_PATH, DEFAULT_THRESHOLDS
    args = build_parser().parse_args(argv)
    project_config_path = args.project_config.expanduser().resolve()
    project_config = load_project_config(project_config_path)
    project_config["_base"] = str(project_config_path.parent)
    args.agent = args.agent or str(project_config.get("default_agent") or "codex")
    agent_config = dict((project_config.get("agents") or {}).get(args.agent) or {})
    if args.sessions_root is None:
        configured_root = agent_config.get("sessions_root")
        if configured_root:
            args.sessions_root = configured_path(configured_root, Path(project_config["_base"]))
        elif args.agent == "claude":
            args.sessions_root = claude_project_sessions_root(Path.cwd())
        elif args.agent == "gemini":
            candidates = []
            for directory in (Path.home() / ".gemini" / "tmp").glob("*"):
                marker = directory / ".project_root"
                try:
                    if marker.read_text(encoding="utf-8").strip() == str(Path.cwd().resolve()):
                        candidates.append(directory)
                except OSError:
                    continue
            args.sessions_root = candidates[0] if candidates else Path.home() / ".gemini" / "tmp" / Path.cwd().name.lower()
        elif args.agent == "junie":
            args.sessions_root = Path.home() / ".junie" / "sessions"
        else:
            args.sessions_root = DEFAULT_SESSIONS_ROOT
    configured_thresholds = project_config.get("thresholds")
    if isinstance(configured_thresholds, dict):
        DEFAULT_THRESHOLDS = normalized_thresholds(configured_thresholds)
        # normalized_thresholds lives in session_analytics and reads its default there.
        session_analytics.DEFAULT_THRESHOLDS = DEFAULT_THRESHOLDS
    state_setting = STATE_ROOT if os.environ.get("SESSION_MONITOR_STATE_ROOT") else project_config.get("state_root") or STATE_ROOT
    STATE_ROOT = configured_path(state_setting, Path(project_config["_base"]))
    SERVER_STATE_PATH = STATE_ROOT / f"server-{args.agent}.json"
    SERVER_LOG_PATH = STATE_ROOT / f"server-{args.agent}.log"
    monitor = SessionMonitor(
        args.sessions_root.expanduser(),
        parse_iso_timestamp(args.since) if args.since else None,
        args.rollout.expanduser().resolve() if args.rollout else None,
        agent=args.agent,
        project_config=project_config,
    )
    if args.command == "phase":
        monitor.set_phase(None if args.name.lower() == "auto" else args.name)
        print(render_status(monitor.snapshot()), end="")
        return 0
    if args.command == "dismiss-warning":
        monitor.dismiss_warning()
        print(render_status(monitor.snapshot()), end="")
        return 0
    if args.command == "decision":
        if args.value == "clear":
            monitor.clear_decision()
        elif args.reason:
            monitor.record_decision(args.value, args.reason)
        else:
            raise SystemExit("--reason is required when recording a continue or split decision")
        print(render_status(monitor.snapshot()), end="")
        return 0
    if args.command == "start":
        return start_background_server(args, open_browser=not args.no_open)
    if args.command == "stop":
        return stop_background_server()
    if args.command == "restart":
        stopped = stop_background_server()
        return stopped if stopped else start_background_server(args, open_browser=not args.no_open)
    if args.command == "json":
        snapshot = monitor.snapshot()
        print(json.dumps(snapshot, indent=2))
        return warning_exit(snapshot)
    if args.command == "status":
        snapshot = monitor.snapshot()
        print(render_status(snapshot), end="")
        return warning_exit(snapshot)
    if args.command == "watch":
        try:
            while True:
                snapshot = monitor.snapshot()
                print("\033[2J\033[H" + render_status(snapshot), end="", flush=True)
                time.sleep(max(0.1, args.interval))
        except KeyboardInterrupt:
            return 0
    server = create_server(monitor, args.port)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Session monitor: {url}", flush=True)
    if args.command == "open":
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    try:
        exit_code = main()
    except SystemExit as exc:
        if not isinstance(exc.code, str):
            raise
        print(exc.code, file=sys.stderr)
        exit_code = 2
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Session monitor source/parser error: {exc}", file=sys.stderr)
        exit_code = 2
    raise SystemExit(exit_code)
