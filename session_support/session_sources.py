"""Read agent transcripts (Codex, Claude, Gemini, Junie) into parser state."""
from __future__ import annotations

import sys
import json
import re
import shlex
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from session_workflow_support import (  # noqa: E402
    SessionMetadata,
    TurnSummary,
    classify_turn,
    detect_helper_scripts,
    extract_tool_commands as extract_source_commands,
    extract_user_text,
    find_rollout_files,
    parse_iso_timestamp,
    read_session_metadata,
)


PARSER_STATE_VERSION = 10


def helper_detector(prefixes: list[str]):
    def detect(command: str) -> list[str]:
        try:
            tokens = shlex.split(command)
        except ValueError:
            tokens = command.split()
        hits: list[str] = []
        for token in tokens:
            clean = token.strip().strip("()[]{};,")
            lowered = clean.lower()
            name = Path(clean).name.lower()
            is_test_path = "/tests/" in lowered or name.startswith("test_")
            if (
                not is_test_path
                and lowered.endswith((".sh", ".py"))
                and any(prefix.lower() in lowered for prefix in prefixes)
            ):
                hits.append(Path(clean).name)
        return list(dict.fromkeys(hits))
    return detect


def descriptive_tool_name(name: object, arguments: object) -> str:
    outer = str(name or "tool")
    raw = str(arguments or "")
    if outer != "exec":
        return outer
    nested = re.findall(r"\btools\.([A-Za-z0-9_]+)\s*\(", raw)
    if not nested:
        return "exec"
    counts = Counter(nested)
    summary = ", ".join(f"{tool} ×{count}" if count > 1 else tool for tool, count in counts.items())
    return f"exec → {summary}"


def extract_tool_commands(arguments_raw: str) -> list[str]:
    commands = extract_source_commands(arguments_raw)
    # Codex custom `exec` calls contain JavaScript rather than a JSON argument
    # object. Decode quoted `cmd` values without retaining unrelated arguments.
    for match in re.finditer(r"\bcmd\s*:\s*(\"(?:\\.|[^\"\\])*\")", arguments_raw):
        try:
            commands.append(str(json.loads(match.group(1))))
        except json.JSONDecodeError:
            continue
    return list(dict.fromkeys(commands))


def repository_name(path: object = None) -> str:
    candidate = Path(str(path or Path.cwd())).expanduser()
    if candidate.is_file():
        candidate = candidate.parent
    try:
        result = subprocess.run(
            ["git", "-C", str(candidate), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if result.returncode == 0 and result.stdout.strip():
            return Path(result.stdout.strip()).name
    except (OSError, subprocess.SubprocessError):
        pass
    return candidate.resolve().name or "Project"


def parse_timestamp(value: object) -> datetime | None:
    if not value:
        return None
    try:
        return parse_iso_timestamp(str(value))
    except SystemExit:
        return None


@dataclass
class ParserState:
    session_id: str = ""
    session_started_at: str | None = None
    offset: int = 0
    file_device: int | None = None
    file_inode: int | None = None
    partial_line: str = ""
    turn_in_progress: bool = False
    current_user_messages: list[str] = field(default_factory=list)
    current_tool_calls: int = 0
    current_helpers: list[str] = field(default_factory=list)
    current_commands: list[str] = field(default_factory=list)
    current_tool_details: list[dict[str, str]] = field(default_factory=list)
    current_total_token_usage: dict[str, int] = field(default_factory=dict)
    last_token_usage: dict[str, int] = field(default_factory=dict)
    # Usage of a turn that never closed (Claude sub-agent files end without end_turn); not in `turns`.
    in_progress_token_usage: dict[str, int] = field(default_factory=dict)
    previous_completed_token_usage: dict[str, int] = field(default_factory=dict)
    model_context_window: int | None = None
    current_turn_started_at: str | None = None
    current_first_response_at: str | None = None
    telemetry_availability: dict[str, bool] = field(default_factory=lambda: {
        "tokens": True,
        "cached_input_tokens": True,
        "reasoning_output_tokens": True,
        "context_window": True,
        "child_agents": True,
        "turn_timing": True,
    })
    turns: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_json(cls, payload: dict[str, Any]) -> "ParserState":
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{key: value for key, value in payload.items() if key in allowed})


READ_CHUNK_BYTES = 4 * 1024 * 1024


class IncrementalRolloutParser:
    def __init__(self, rollout: Path, category_config: dict[str, Any], state: ParserState | None = None, detect_helpers=None):
        self.rollout = rollout
        self.category_config = category_config
        self.state = state or ParserState()
        self.detect_helpers = detect_helpers or detect_helper_scripts

    def update(self) -> ParserState:
        stat = self.rollout.stat()
        identity_changed = (
            self.state.file_device is not None
            and (self.state.file_device != stat.st_dev or self.state.file_inode != stat.st_ino)
        )
        if identity_changed or stat.st_size < self.state.offset:
            self.state = ParserState()

        self.state.file_device = stat.st_dev
        self.state.file_inode = stat.st_ino
        # Read in bounded chunks so a large first parse never holds the whole
        # transcript in memory; decode only through each chunk's last newline
        # so a multi-byte character is never split.
        pending = b""
        with self.rollout.open("rb") as handle:
            handle.seek(self.state.offset)
            while True:
                chunk = handle.read(READ_CHUNK_BYTES)
                if not chunk:
                    break
                pending += chunk
                cut = pending.rfind(b"\n")
                if cut >= 0:
                    self._consume_text(pending[: cut + 1].decode("utf-8", errors="replace"))
                    pending = pending[cut + 1 :]
            self.state.offset = handle.tell()
        if pending:
            self._consume_text(pending.decode("utf-8", errors="replace"))
        return self.state

    def _consume_text(self, chunk: str) -> None:
        text = self.state.partial_line + chunk
        lines = text.splitlines(keepends=True)
        self.state.partial_line = ""
        if lines and not lines[-1].endswith(("\n", "\r")):
            self.state.partial_line = lines.pop()
        for line in lines:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            self._consume(event)

    def _consume(self, event: dict[str, Any]) -> None:
        payload = event.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        event_kind = event.get("type")
        event_timestamp = str(event.get("timestamp") or "") or None
        if event_kind == "session_meta":
            self.state.session_id = str(payload.get("id") or self.rollout.stem)
            self.state.session_started_at = str(payload.get("timestamp") or "") or None
            return
        if event_kind == "response_item":
            is_user_message = payload.get("type") == "message" and payload.get("role") == "user"
            if self.state.turn_in_progress and self.state.current_first_response_at is None and not is_user_message:
                self.state.current_first_response_at = event_timestamp
            if payload.get("type") == "message" and payload.get("role") == "user":
                user_text = extract_user_text(payload)
                if user_text:
                    self.state.current_user_messages.append(user_text)
            elif payload.get("type") in {"function_call", "custom_tool_call"}:
                self.state.current_tool_calls += 1
                raw_arguments = str(payload.get("arguments") or payload.get("input") or "")
                self.state.current_tool_details.append({
                    "name": descriptive_tool_name(payload.get("name") or payload.get("type"), raw_arguments),
                    "arguments": raw_arguments,
                })
                for command in extract_tool_commands(raw_arguments):
                    self.state.current_commands.append(command)
                    self.state.current_helpers.extend(self.detect_helpers(command))
            return
        if event_kind != "event_msg":
            return
        if payload.get("type") == "token_count":
            info = payload.get("info")
            if isinstance(info, dict):
                self.state.current_total_token_usage = normalize_token_usage(info.get("total_token_usage"))
                self.state.last_token_usage = normalize_token_usage(info.get("last_token_usage"))
                try:
                    self.state.model_context_window = int(info.get("model_context_window") or 0) or None
                except (TypeError, ValueError):
                    self.state.model_context_window = None
        elif payload.get("type") == "task_started":
            self.state.turn_in_progress = True
            self.state.current_user_messages = []
            self.state.current_tool_calls = 0
            self.state.current_helpers = []
            self.state.current_commands = []
            self.state.current_tool_details = []
            self.state.current_turn_started_at = event_timestamp
            self.state.current_first_response_at = None
        elif payload.get("type") == "task_complete":
            user_message = "\n".join(self.state.current_user_messages).strip()
            agent_message = str(payload.get("last_agent_message") or "")
            summary = TurnSummary(
                turn_index=len(self.state.turns) + 1,
                user_message=user_message,
                last_agent_message=agent_message,
                category=classify_turn(
                    user_message,
                    agent_message,
                    self.state.current_tool_calls,
                    self.category_config,
                    str(self.state.turns[-1].get("category")) if self.state.turns else None,
                ),
                tool_call_count=self.state.current_tool_calls,
                helper_invocations=tuple(self.state.current_helpers),
            )
            turn_payload = summary.as_json()
            turn_payload["helper_invocations"] = list(summary.helper_invocations)
            turn_payload["commands"] = list(dict.fromkeys(self.state.current_commands))
            turn_payload["tool_calls"] = list(self.state.current_tool_details)
            turn_payload["token_usage"] = subtract_token_usage(
                self.state.current_total_token_usage,
                self.state.previous_completed_token_usage,
            )
            turn_payload["context_used_tokens"] = int(self.state.last_token_usage.get("input_tokens") or 0)
            turn_payload["context_window_tokens"] = self.state.model_context_window
            started = parse_timestamp(self.state.current_turn_started_at)
            first = parse_timestamp(self.state.current_first_response_at)
            completed = parse_timestamp(event_timestamp)
            turn_payload["duration_ms"] = max(0, int((completed - started).total_seconds() * 1000)) if started and completed else None
            turn_payload["ttft_ms"] = max(0, int((first - started).total_seconds() * 1000)) if started and first else None
            turn_payload["completed_at"] = event_timestamp
            # Forked sub-agent rollouts repeat the parent's turns; the id lets reports count each once.
            turn_payload["turn_id"] = str(payload.get("turn_id") or "") or None
            self.state.turns.append(turn_payload)
            self.state.previous_completed_token_usage = dict(self.state.current_total_token_usage)
            self.state.turn_in_progress = False
            self.state.current_user_messages = []
            self.state.current_tool_calls = 0
            self.state.current_helpers = []
            self.state.current_commands = []
            self.state.current_tool_details = []
            self.state.current_turn_started_at = None
            self.state.current_first_response_at = None


class SessionSource:
    name = "unknown"

    def __init__(self, root: Path, detect_helpers):
        self.root = root
        self.detect_helpers = detect_helpers
        self._metadata_cache: dict[str, SessionMetadata] = {}

    def files(self, since: datetime | None) -> list[Path]:
        raise NotImplementedError

    def read_metadata(self, path: Path) -> SessionMetadata:
        raise NotImplementedError

    def metadata(self, path: Path) -> SessionMetadata:
        """Return a file's session metadata, reading it once it is complete.

        Metadata comes from the start of a transcript and never changes, so a
        complete result is cached; an incomplete one (a file still being
        written) is read again next time.
        """
        key = str(path)
        cached = self._metadata_cache.get(key)
        if cached is not None:
            return cached
        metadata = self.read_metadata(path)
        if metadata.session_type != "unknown" and metadata.timestamp is not None:
            self._metadata_cache[key] = metadata
        return metadata

    def latest(self, since: datetime | None) -> Path:
        candidates = [path for path in self.files(since) if self.metadata(path).session_type != "subagent"]
        if not candidates:
            raise OSError(f"No {self.name} session files found under {self.root}")
        return candidates[-1]

    def parse(self, path: Path, category_config: dict[str, Any], state: ParserState | None) -> ParserState:
        raise NotImplementedError

    def children(self, parent_id: str, since: datetime | None) -> dict[str, Any]:
        return {"available": False, "active": None, "completed": None, "items": []}

    def repository(self, path: Path) -> str | None:
        return None


class CodexSessionSource(SessionSource):
    name = "codex"

    def files(self, since: datetime | None) -> list[Path]:
        return find_rollout_files(self.root, since)

    def read_metadata(self, path: Path) -> SessionMetadata:
        return read_session_metadata(path)

    def parse(self, path: Path, category_config: dict[str, Any], state: ParserState | None) -> ParserState:
        return IncrementalRolloutParser(path, category_config, state, self.detect_helpers).update()

    def repository(self, path: Path) -> str | None:
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    event = json.loads(line)
                    if event.get("type") == "session_meta" and isinstance(event.get("payload"), dict):
                        cwd = event["payload"].get("cwd")
                        return repository_name(cwd) if cwd else None
        except (OSError, json.JSONDecodeError):
            pass
        return None

    def children(self, parent_id: str, since: datetime | None) -> dict[str, Any]:
        result = child_activity(self.root, parent_id, since)
        result["available"] = True
        return result


def claude_text(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    return "\n".join(
        str(block.get("text") or "").strip()
        for block in content
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text")
    ).strip()


class ClaudeSessionSource(SessionSource):
    name = "claude"

    def files(self, since: datetime | None) -> list[Path]:
        paths = sorted(self.root.expanduser().rglob("*.jsonl"), key=lambda path: (path.stat().st_mtime, str(path)))
        if since is not None:
            paths = [path for path in paths if datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) >= since]
        return paths

    def read_metadata(self, path: Path) -> SessionMetadata:
        first: dict[str, Any] = {}
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    event = json.loads(line)
                    if event.get("type") in {"user", "assistant"}:
                        first = event
                        break
        except (OSError, json.JSONDecodeError):
            pass
        is_child = "subagents" in path.parts or bool(first.get("agentId") or first.get("isSidechain"))
        parent_id = str(first.get("sessionId") or "") or (path.parent.parent.name if is_child else None)
        session_id = str(first.get("agentId") or (path.stem if is_child else first.get("sessionId")) or path.stem)
        timestamp = parse_timestamp(first.get("timestamp"))
        return SessionMetadata(
            session_id=session_id,
            timestamp=timestamp,
            session_type="subagent" if is_child else "primary",
            source="claude",
            parent_session_id=parent_id if is_child else None,
            agent_path=str(first.get("agentName") or first.get("agentId") or "") or None,
            agent_depth=1 if is_child else None,
        )

    def parse(self, path: Path, category_config: dict[str, Any], state: ParserState | None) -> ParserState:
        # Claude records do not expose Codex byte-offset semantics consistently; rebuild from the
        # source file so prompt/tool-result records can be normalized deterministically.
        parsed = ParserState(telemetry_availability={
            "tokens": True,
            "cached_input_tokens": True,
            "reasoning_output_tokens": False,
            "context_window": False,
            "child_agents": True,
            "turn_timing": False,
        })
        metadata = self.metadata(path)
        parsed.session_id = metadata.session_id
        parsed.session_started_at = metadata.timestamp.isoformat().replace("+00:00", "Z") if metadata.timestamp else None
        current_prompt = ""
        assistant_text = ""
        tool_calls = 0
        helpers: list[str] = []
        commands: list[str] = []
        tool_details: list[dict[str, str]] = []
        turn_usage = {field: 0 for field in TOKEN_FIELDS}

        def finish() -> None:
            nonlocal current_prompt, assistant_text, tool_calls, helpers, commands, tool_details, turn_usage
            if not current_prompt:
                return
            summary = TurnSummary(
                turn_index=len(parsed.turns) + 1,
                user_message=current_prompt,
                last_agent_message=assistant_text,
                category=classify_turn(
                    current_prompt,
                    assistant_text,
                    tool_calls,
                    category_config,
                    str(parsed.turns[-1].get("category")) if parsed.turns else None,
                ),
                tool_call_count=tool_calls,
                helper_invocations=tuple(dict.fromkeys(helpers)),
            )
            item = summary.as_json()
            item["helper_invocations"] = list(summary.helper_invocations)
            item["commands"] = list(dict.fromkeys(commands))
            item["tool_calls"] = list(tool_details)
            item["token_usage"] = dict(turn_usage)
            item["context_used_tokens"] = None
            item["context_window_tokens"] = None
            parsed.turns.append(item)
            current_prompt, assistant_text, tool_calls, helpers, commands, tool_details = "", "", 0, [], [], []
            turn_usage = {field: 0 for field in TOKEN_FIELDS}

        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                message = event.get("message") if isinstance(event.get("message"), dict) else {}
                content = message.get("content", [])
                if event.get("type") == "user":
                    text_value = claude_text(content)
                    if text_value and event.get("promptId"):
                        if current_prompt:
                            finish()
                        current_prompt = text_value
                        parsed.turn_in_progress = True
                    continue
                if event.get("type") != "assistant" or not current_prompt:
                    continue
                text_value = claude_text(content)
                if text_value:
                    assistant_text = text_value
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict) or block.get("type") != "tool_use":
                            continue
                        tool_calls += 1
                        raw = json.dumps(block.get("input") or {})
                        tool_details.append({"name": str(block.get("name") or "tool"), "arguments": raw})
                        for command in extract_tool_commands(raw):
                            commands.append(command)
                            helpers.extend(self.detect_helpers(command))
                usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
                input_tokens = int(usage.get("input_tokens") or 0)
                cached = int(usage.get("cache_read_input_tokens") or 0)
                cache_creation = int(usage.get("cache_creation_input_tokens") or 0)
                output = int(usage.get("output_tokens") or 0)
                turn_usage["input_tokens"] += input_tokens + cached + cache_creation
                turn_usage["cached_input_tokens"] += cached
                turn_usage["output_tokens"] += output
                turn_usage["total_tokens"] += input_tokens + cached + cache_creation + output
                if message.get("stop_reason") in {"end_turn", "stop_sequence"}:
                    finish()
                    parsed.turn_in_progress = False
        parsed.current_total_token_usage = {
            field: sum(int(turn.get("token_usage", {}).get(field) or 0) for turn in parsed.turns)
            for field in TOKEN_FIELDS
        }
        if any(turn_usage.values()):
            parsed.in_progress_token_usage = dict(turn_usage)
        parsed.offset = path.stat().st_size
        return parsed

    def repository(self, path: Path) -> str | None:
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    event = json.loads(line)
                    cwd = event.get("cwd")
                    if cwd:
                        return repository_name(cwd)
        except (OSError, json.JSONDecodeError):
            pass
        return None

    def children(self, parent_id: str, since: datetime | None) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for path in self.files(since):
            metadata = self.metadata(path)
            if metadata.session_type != "subagent" or metadata.parent_session_id != parent_id:
                continue
            state = self.parse(path, {"categories": [], "fallback_category": "other"}, None)
            items.append({
                "id": metadata.session_id,
                "path": metadata.agent_path,
                "depth": metadata.agent_depth,
                "status": "active" if state.turn_in_progress else "completed",
                "completed_turns": len(state.turns),
            })
        return {
            "available": True,
            "active": sum(item["status"] == "active" for item in items),
            "completed": sum(item["status"] == "completed" for item in items),
            "items": items,
        }


class GeminiSessionSource(SessionSource):
    name = "gemini"

    def files(self, since: datetime | None) -> list[Path]:
        paths = sorted(self.root.expanduser().rglob("session-*.json"), key=lambda path: (path.stat().st_mtime, str(path)))
        if since is not None:
            paths = [path for path in paths if datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) >= since]
        return paths

    def _document(self, path: Path) -> dict[str, Any]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}

    def read_metadata(self, path: Path) -> SessionMetadata:
        try:
            document = self._document(path)
        except (OSError, json.JSONDecodeError):
            document = {}
        return SessionMetadata(
            session_id=str(document.get("sessionId") or path.stem),
            timestamp=parse_timestamp(document.get("startTime")),
            session_type="primary",
            source="gemini",
        )

    def repository(self, path: Path) -> str | None:
        marker = path.parent.parent / ".project_root"
        try:
            return repository_name(marker.read_text(encoding="utf-8").strip())
        except OSError:
            return None

    def parse(self, path: Path, category_config: dict[str, Any], state: ParserState | None) -> ParserState:
        document = self._document(path)
        metadata = self.metadata(path)
        parsed = ParserState(telemetry_availability={
            "tokens": True,
            "cached_input_tokens": True,
            "reasoning_output_tokens": True,
            "context_window": False,
            "child_agents": False,
            "turn_timing": False,
        })
        parsed.session_id = metadata.session_id
        parsed.session_started_at = str(document.get("startTime") or "") or None
        prompt = ""
        responses: list[str] = []
        tool_calls = 0
        helpers: list[str] = []
        commands: list[str] = []
        tool_details: list[dict[str, str]] = []
        usage = {field: 0 for field in TOKEN_FIELDS}

        def finish() -> None:
            nonlocal prompt, responses, tool_calls, helpers, commands, tool_details, usage
            if not prompt:
                return
            answer = "\n".join(responses)
            summary = TurnSummary(
                turn_index=len(parsed.turns) + 1,
                user_message=prompt,
                last_agent_message=answer,
                category=classify_turn(
                    prompt,
                    answer,
                    tool_calls,
                    category_config,
                    str(parsed.turns[-1].get("category")) if parsed.turns else None,
                ),
                tool_call_count=tool_calls,
                helper_invocations=tuple(dict.fromkeys(helpers)),
            )
            item = summary.as_json()
            item["helper_invocations"] = list(summary.helper_invocations)
            item["commands"] = list(dict.fromkeys(commands))
            item["tool_calls"] = list(tool_details)
            item["token_usage"] = dict(usage)
            item["context_used_tokens"] = None
            item["context_window_tokens"] = None
            parsed.turns.append(item)
            prompt, responses, tool_calls, helpers, commands, tool_details = "", [], 0, [], [], []
            usage = {field: 0 for field in TOKEN_FIELDS}

        messages = document.get("messages") if isinstance(document.get("messages"), list) else []
        for message in messages:
            if not isinstance(message, dict):
                continue
            if message.get("type") == "user":
                if prompt:
                    finish()
                prompt = str(message.get("content") or "").strip()
                parsed.turn_in_progress = bool(prompt)
                continue
            if message.get("type") != "gemini" or not prompt:
                continue
            content = str(message.get("content") or "").strip()
            if content:
                responses.append(content)
            for tool in message.get("toolCalls") or []:
                if not isinstance(tool, dict):
                    continue
                tool_calls += 1
                tool_details.append({"name": str(tool.get("name") or "tool"), "arguments": json.dumps(tool.get("args") or {})})
                for command in extract_tool_commands(json.dumps(tool.get("args") or {})):
                    commands.append(command)
                    helpers.extend(self.detect_helpers(command))
            tokens = message.get("tokens") if isinstance(message.get("tokens"), dict) else {}
            usage["input_tokens"] += int(tokens.get("input") or 0)
            usage["cached_input_tokens"] += int(tokens.get("cached") or 0)
            usage["output_tokens"] += int(tokens.get("output") or 0)
            usage["reasoning_output_tokens"] += int(tokens.get("thoughts") or 0)
            usage["total_tokens"] += int(tokens.get("total") or 0)
        if prompt and (responses or tool_calls):
            finish()
            parsed.turn_in_progress = False
        parsed.current_total_token_usage = {
            field: sum(int(turn.get("token_usage", {}).get(field) or 0) for turn in parsed.turns)
            for field in TOKEN_FIELDS
        }
        parsed.offset = path.stat().st_size
        return parsed


class JunieSessionSource(SessionSource):
    name = "junie"

    def files(self, since: datetime | None) -> list[Path]:
        paths = sorted(self.root.expanduser().glob("session-*/events.jsonl"), key=lambda path: (path.stat().st_mtime, str(path)))
        index_path = self.root.expanduser() / "index.jsonl"
        matching_ids: set[str] = set()
        try:
            for line in index_path.read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                if str(record.get("projectDir") or "") == str(Path.cwd().resolve()):
                    matching_ids.add(str(record.get("sessionId") or ""))
        except (OSError, json.JSONDecodeError):
            pass
        if matching_ids:
            paths = [path for path in paths if path.parent.name in matching_ids]
        if since is not None:
            paths = [path for path in paths if datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) >= since]
        return paths

    def read_metadata(self, path: Path) -> SessionMetadata:
        return SessionMetadata(
            session_id=path.parent.name,
            timestamp=datetime.fromtimestamp(path.stat().st_ctime, timezone.utc),
            session_type="primary",
            source="junie",
        )

    def repository(self, path: Path) -> str | None:
        try:
            for line in (self.root / "index.jsonl").read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                if str(record.get("sessionId") or "") == path.parent.name:
                    project_dir = record.get("projectDir")
                    return repository_name(project_dir) if project_dir else None
        except (OSError, json.JSONDecodeError):
            pass
        return None

    def parse(self, path: Path, category_config: dict[str, Any], state: ParserState | None) -> ParserState:
        metadata = self.metadata(path)
        parsed = ParserState(telemetry_availability={
            "tokens": True,
            "cached_input_tokens": True,
            "reasoning_output_tokens": False,
            "context_window": False,
            "child_agents": False,
            "turn_timing": False,
        })
        parsed.session_id = metadata.session_id
        parsed.session_started_at = metadata.timestamp.isoformat().replace("+00:00", "Z") if metadata.timestamp else None
        prompt = ""
        answer = ""
        tool_ids: set[str] = set()
        helpers: list[str] = []
        commands: list[str] = []
        tool_details: list[dict[str, str]] = []
        usage = {field: 0 for field in TOKEN_FIELDS}

        def finish() -> None:
            nonlocal prompt, answer, tool_ids, helpers, commands, tool_details, usage
            if not prompt:
                return
            summary = TurnSummary(
                turn_index=len(parsed.turns) + 1,
                user_message=prompt,
                last_agent_message=answer,
                category=classify_turn(
                    prompt,
                    answer,
                    len(tool_ids),
                    category_config,
                    str(parsed.turns[-1].get("category")) if parsed.turns else None,
                ),
                tool_call_count=len(tool_ids),
                helper_invocations=tuple(dict.fromkeys(helpers)),
            )
            item = summary.as_json()
            item["helper_invocations"] = list(summary.helper_invocations)
            item["commands"] = list(dict.fromkeys(commands))
            item["tool_calls"] = list(tool_details)
            item["token_usage"] = dict(usage)
            item["context_used_tokens"] = None
            item["context_window_tokens"] = None
            parsed.turns.append(item)
            prompt, answer, tool_ids, helpers, commands, tool_details = "", "", set(), [], [], []
            usage = {field: 0 for field in TOKEN_FIELDS}

        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = event.get("kind")
                if kind == "UserPromptEvent":
                    if prompt:
                        finish()
                    prompt = str(event.get("presentablePrompt") or event.get("prompt") or "").strip()
                    parsed.turn_in_progress = bool(prompt)
                    continue
                if kind == "TaskState" and event.get("state") == "COMPLETED":
                    finish()
                    parsed.turn_in_progress = False
                    continue
                agent_event = event.get("event", {}).get("agentEvent") if isinstance(event.get("event"), dict) else None
                if not isinstance(agent_event, dict) or not prompt:
                    continue
                agent_kind = agent_event.get("kind")
                if agent_kind in {"ResultBlockUpdatedEvent", "MarkdownBlockUpdatedEvent"}:
                    value = str(agent_event.get("result") or agent_event.get("text") or "").strip()
                    if value:
                        answer = value
                if agent_kind in {"TerminalBlockUpdatedEvent", "ToolBlockUpdatedEvent", "ViewFilesBlockUpdatedEvent"}:
                    tool_id = str(agent_event.get("stepId") or f"{agent_kind}:{len(tool_ids)}")
                    if tool_id not in tool_ids:
                        tool_details.append({"name": agent_kind.removesuffix("BlockUpdatedEvent"), "arguments": json.dumps({key: agent_event[key] for key in ("command", "path", "paths") if key in agent_event})})
                    tool_ids.add(tool_id)
                    command = str(agent_event.get("command") or "")
                    if command:
                        commands.append(command)
                        helpers.extend(self.detect_helpers(command))
                if agent_kind == "LlmResponseMetadataEvent":
                    model_usage = agent_event.get("modelUsage") if isinstance(agent_event.get("modelUsage"), list) else []
                    for model in model_usage:
                        if not isinstance(model, dict):
                            continue
                        fresh = int(model.get("inputTokens") or 0)
                        cached = int(model.get("cacheInputTokens") or 0)
                        created = int(model.get("cacheCreateTokens") or 0)
                        output = int(model.get("outputTokens") or 0)
                        usage["input_tokens"] += fresh + cached + created
                        usage["cached_input_tokens"] += cached
                        usage["output_tokens"] += output
                        usage["total_tokens"] += fresh + cached + created + output
        parsed.current_total_token_usage = {
            field: sum(int(turn.get("token_usage", {}).get(field) or 0) for turn in parsed.turns)
            for field in TOKEN_FIELDS
        }
        parsed.offset = path.stat().st_size
        return parsed


TOKEN_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)


def normalize_token_usage(value: object) -> dict[str, int]:
    source = value if isinstance(value, dict) else {}
    return {field: max(0, int(source.get(field) or 0)) for field in TOKEN_FIELDS}


def subtract_token_usage(current: dict[str, int], previous: dict[str, int]) -> dict[str, int]:
    return {
        field: max(0, int(current.get(field) or 0) - int(previous.get(field) or 0))
        for field in TOKEN_FIELDS
    }


# Per-file caches for child_activity, which runs on every snapshot.
_CHILD_METADATA: dict[str, SessionMetadata] = {}


_CHILD_PROGRESS: dict[str, tuple[int, float, bool, int]] = {}


def _child_metadata(path: Path) -> SessionMetadata:
    key = str(path)
    cached = _CHILD_METADATA.get(key)
    if cached is not None:
        return cached
    metadata = read_session_metadata(path)
    if metadata.session_type != "unknown" and metadata.timestamp is not None:
        _CHILD_METADATA[key] = metadata
    return metadata


def _child_progress(path: Path) -> tuple[bool, int]:
    """Return (active, completed turns) for a subagent file, re-reading only on change."""
    try:
        stat = path.stat()
    except OSError:
        return False, 0
    key = str(path)
    cached = _CHILD_PROGRESS.get(key)
    if cached and cached[0] == stat.st_size and cached[1] == stat.st_mtime:
        return cached[2], cached[3]
    active = False
    completed_turns = 0
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                event = json.loads(line)
                payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
                if event.get("type") == "event_msg" and payload.get("type") == "task_started":
                    active = True
                elif event.get("type") == "event_msg" and payload.get("type") == "task_complete":
                    active = False
                    completed_turns += 1
    except (OSError, json.JSONDecodeError):
        pass
    _CHILD_PROGRESS[key] = (stat.st_size, stat.st_mtime, active, completed_turns)
    return active, completed_turns


def child_activity(root: Path, parent_id: str, since: datetime | None) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for path in find_rollout_files(root, since):
        metadata = _child_metadata(path)
        if metadata.session_type != "subagent" or metadata.parent_session_id != parent_id:
            continue
        active, completed_turns = _child_progress(path)
        items.append({
            "id": metadata.session_id,
            "path": metadata.agent_path,
            "depth": metadata.agent_depth,
            "status": "active" if active else "completed",
            "completed_turns": completed_turns,
        })
    return {
        "active": sum(item["status"] == "active" for item in items),
        "completed": sum(item["status"] == "completed" for item in items),
        "items": items,
    }
