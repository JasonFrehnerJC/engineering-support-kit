from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import session_analytics as analytics  # noqa: E402
import session_reports as reports  # noqa: E402

PARENT = "11111111-1111-4111-8111-111111111111"
OTHER = "33333333-3333-4333-8333-333333333333"


def usage(total: int, input_tokens: int, output: int, reasoning: int = 0, cached: int = 0) -> dict:
    return {"input_tokens": input_tokens, "cached_input_tokens": cached, "output_tokens": output,
            "reasoning_output_tokens": reasoning, "total_tokens": total}


def turn(turn_id, prompt, response, tokens) -> dict:
    return {"turn_id": turn_id, "user_message": prompt, "last_agent_message": response, "token_usage": tokens}


def rollout_lines(session_id: str, turns: list[tuple[str, str, str, dict]], meta_id: str | None = None,
                  source: object = "cli") -> str:
    """A Codex rollout; `turns` holds (turn id, prompt, response, cumulative token usage)."""
    events = [{"type": "session_meta", "payload": {"id": meta_id or session_id, "timestamp": "2026-07-01T00:00:00Z",
                                                  "source": source}}]
    for turn_id, prompt, response, cumulative in turns:
        events += [
            {"type": "event_msg", "payload": {"type": "task_started"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": prompt}]}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": cumulative}}},
            {"type": "event_msg", "timestamp": "2026-07-01T00:01:00Z",
             "payload": {"type": "task_complete", "turn_id": turn_id, "last_agent_message": response}},
        ]
    return "\n".join(json.dumps(event) for event in events) + "\n"


class AggregationTests(unittest.TestCase):
    def test_turns_split_by_type_and_inherited_turns_count_once(self) -> None:
        shared = turn("t1", "Review.", "Done.", usage(100, 90, 10))
        summary = analytics.usage_by_session_type([
            ("primary", [shared, turn("t2", "Fix.", "Fixed.", usage(50, 45, 5))], True),
            ("subagent", [dict(shared), turn("t3", "Check.", "Checked.", usage(40, 36, 4, reasoning=2))], True),
        ])
        self.assertEqual(1, summary["duplicate_turns_excluded"])
        self.assertEqual((1, 2, 150), (summary["by_type"]["primary"]["sessions"], summary["by_type"]["primary"]["turns"],
                                       summary["by_type"]["primary"]["total_tokens"]))
        self.assertEqual((1, 1, 40, 2), (summary["by_type"]["subagent"]["sessions"], summary["by_type"]["subagent"]["turns"],
                                         summary["by_type"]["subagent"]["total_tokens"],
                                         summary["by_type"]["subagent"]["reasoning_output_tokens"]))
        combined = summary["combined"]
        self.assertEqual((2, 3, 190, 171, 19), (combined["sessions"], combined["turns"], combined["total_tokens"],
                                                combined["input_tokens"], combined["output_tokens"]))

    def test_same_turn_id_with_different_content_is_not_a_duplicate(self) -> None:
        summary = analytics.usage_by_session_type([
            ("primary", [turn("t1", "A", "a", usage(10, 8, 2))], True),
            ("subagent", [turn("t1", "B", "b", usage(20, 16, 4))], True),
        ])
        self.assertEqual(0, summary["duplicate_turns_excluded"])
        self.assertEqual(30, summary["combined"]["total_tokens"])

    def test_turns_without_ids_are_never_deduplicated(self) -> None:
        same = turn(None, "A", "a", usage(10, 8, 2))
        summary = analytics.usage_by_session_type([("primary", [same, dict(same)], True)])
        self.assertEqual((0, 2, 20), (summary["duplicate_turns_excluded"], summary["combined"]["turns"],
                                      summary["combined"]["total_tokens"]))

    def test_empty_types_show_zero_and_missing_telemetry_shows_unavailable(self) -> None:
        summary = analytics.usage_by_session_type([("primary", [turn("t1", "A", "a", usage(10, 8, 2))], True)])
        self.assertEqual(0, summary["by_type"]["unknown"]["total_tokens"])
        none = analytics.usage_by_session_type([("primary", [turn(None, "A", "a", {})], False)])
        self.assertIsNone(none["by_type"]["primary"]["total_tokens"])
        self.assertIsNone(none["combined"]["total_tokens"])
        self.assertEqual(1, none["combined"]["turns"])

    def test_unclosed_turn_usage_is_counted_but_is_not_a_turn(self) -> None:
        pending = usage(27, 24, 3)
        summary = analytics.usage_by_session_type([
            ("primary", [turn("t1", "A", "a", usage(10, 8, 2))], True),
            ("subagent", [], True, pending),
            ("subagent", [], False, pending),
        ])
        self.assertEqual((0, 27), (summary["by_type"]["subagent"]["turns"], summary["by_type"]["subagent"]["total_tokens"]))
        self.assertEqual(37, summary["combined"]["total_tokens"])
        self.assertEqual(27, summary["in_progress_total_tokens"])
        text = "\n".join(reports.usage_by_session_type_lines(summary))
        self.assertIn("Includes 27 tokens from turns that never closed", text)

    def test_markdown_lines_show_every_type_and_the_combined_row(self) -> None:
        summary = analytics.usage_by_session_type([("primary", [turn("t1", "A", "a", usage(10, 8, 2))], True)])
        text = "\n".join(reports.usage_by_session_type_lines(summary))
        for label in ("Primary sessions", "Delegated/sub-agent sessions", "Unknown/legacy sessions", "Combined"):
            self.assertIn(label, text)
        self.assertIn("Inherited duplicate turns excluded: 0", text)


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        parent_turns = [("a" * 8 + "-1", "Review the parent work.", "Parent review complete.", usage(100, 90, 10).copy()),
                        ("b" * 8 + "-2", "Implement the parent fix.", "Parent fix complete.", usage(150, 135, 15))]
        fork_turns = [parent_turns[0], ("c" * 8 + "-3", "Review the delegated seam.", "Delegated review complete.",
                                        usage(140, 126, 14))]
        (self.root / f"rollout-2026-07-01T00-00-00-{PARENT}.jsonl").write_text(
            rollout_lines(PARENT, parent_turns), encoding="utf-8")
        # A legacy fork: its own file id differs from the session id it records, so it reads as delegated.
        (self.root / "rollout-2026-07-01T00-01-00-22222222-2222-4222-8222-222222222222.jsonl").write_text(
            rollout_lines("22222222-2222-4222-8222-222222222222", fork_turns, meta_id=PARENT), encoding="utf-8")
        # A newer, unrelated primary session with its own delegated fork.
        (self.root / f"rollout-2026-07-02T00-00-00-{OTHER}.jsonl").write_text(
            rollout_lines(OTHER, [("d" * 8 + "-4", "Plan.", "Planned.", usage(30, 27, 3))]), encoding="utf-8")
        (self.root / "rollout-2026-07-02T00-01-00-44444444-4444-4444-8444-444444444444.jsonl").write_text(
            rollout_lines("44444444-4444-4444-8444-444444444444",
                          [("d" * 8 + "-4", "Plan.", "Planned.", usage(30, 27, 3)),
                           ("e" * 8 + "-5", "Sub task.", "Sub done.", usage(35, 31, 4))], meta_id=OTHER), encoding="utf-8")
        self.config = self.root / "project.json"
        self.config.write_text(json.dumps({"category_config": str(ROOT / "categories.example.json"),
                                           "state_root": str(self.root / "state")}), encoding="utf-8")

    def run_cli(self, *args: str) -> str:
        sessions = self.root
        result = subprocess.run([sys.executable, str(ROOT / "session-support"), "--agent", "codex",
                                 "--project-config", str(self.config), "--sessions-root", str(sessions), *args],
                                capture_output=True, text=True, timeout=60, check=True)
        return result.stdout

    def usage(self, scope: str) -> dict:
        return json.loads(self.run_cli("report", "--scope", scope, "--format", "json"))["usage_by_session_type"]

    def test_all_scope_includes_every_session_and_counts_inherited_turns_once(self) -> None:
        summary = self.usage("all")
        self.assertEqual({"primary": 2, "subagent": 2, "unknown": 0}, {k: v["sessions"] for k, v in summary["by_type"].items()})
        self.assertEqual(2, summary["duplicate_turns_excluded"])
        self.assertEqual(150 + 30, summary["by_type"]["primary"]["total_tokens"])
        self.assertEqual(40 + 5, summary["by_type"]["subagent"]["total_tokens"])
        self.assertEqual(150 + 30 + 40 + 5, summary["combined"]["total_tokens"])

    def test_current_scope_includes_only_the_targets_delegated_sessions(self) -> None:
        summary = self.usage("current")
        self.assertEqual({"primary": 1, "subagent": 1}, {k: summary["by_type"][k]["sessions"] for k in ("primary", "subagent")})
        self.assertEqual(30 + 5, summary["combined"]["total_tokens"])
        self.assertEqual(1, summary["duplicate_turns_excluded"])

    def test_markdown_report_has_the_section_and_labels_primary_only_total(self) -> None:
        text = self.run_cli("report", "--scope", "all", "--format", "markdown")
        self.assertIn("## Usage By Session Type", text)
        self.assertIn("Total tokens (primary sessions): 180", text)
        self.assertIn("| Combined | 4 | 5 | 225 |", text)

    def test_primary_only_total_in_json_is_unchanged_and_noted(self) -> None:
        report = json.loads(self.run_cli("report", "--scope", "all", "--format", "json"))
        self.assertEqual(180, report["token_telemetry"]["total_tokens"])
        self.assertIn("usage_by_session_type", report["token_telemetry"]["note"])

    def test_nested_sub_agents_count_in_scoped_reports_whatever_the_file_order(self) -> None:
        root = Path(self.tmp.name) / "nested"
        root.mkdir()
        primary = "55555555-5555-4555-8555-555555555555"
        child = "66666666-6666-4666-8666-666666666666"
        grandchild = "77777777-7777-4777-8777-777777777777"

        def spawn(parent: str, depth: int) -> dict:
            return {"subagent": {"thread_spawn": {"parent_thread_id": parent, "agent_path": f"/root/agent{depth}",
                                                  "depth": depth}}}

        # The grandchild's file sorts before its parent's, so the selection cannot rely on file order.
        (root / f"rollout-2026-08-01T00-00-00-{grandchild}.jsonl").write_text(
            rollout_lines(grandchild, [("g1", "Deep.", "Deep done.", usage(7, 6, 1))], source=spawn(child, 2)), encoding="utf-8")
        (root / f"rollout-2026-08-01T00-01-00-{child}.jsonl").write_text(
            rollout_lines(child, [("c1", "Mid.", "Mid done.", usage(20, 18, 2))], source=spawn(primary, 1)), encoding="utf-8")
        (root / f"rollout-2026-08-01T00-02-00-{primary}.jsonl").write_text(
            rollout_lines(primary, [("p1", "Top.", "Top done.", usage(100, 90, 10))]), encoding="utf-8")
        config = self.root / "nested.json"
        config.write_text(json.dumps({"category_config": str(ROOT / "categories.example.json"),
                                      "state_root": str(self.root / "nested-state")}), encoding="utf-8")
        for scope in ("current", "last-30", "all"):
            with self.subTest(scope=scope):
                out = subprocess.run([sys.executable, str(ROOT / "session-support"), "--agent", "codex",
                                      "--project-config", str(config), "--sessions-root", str(root),
                                      "report", "--scope", scope, "--format", "json"],
                                     capture_output=True, text=True, timeout=60, check=True).stdout
                summary = json.loads(out)["usage_by_session_type"]
                self.assertEqual(2, summary["by_type"]["subagent"]["sessions"])
                self.assertEqual(27, summary["by_type"]["subagent"]["total_tokens"])
                self.assertEqual(127, summary["combined"]["total_tokens"])

    def test_claude_sub_agent_usage_counts_although_its_file_never_closes_a_turn(self) -> None:
        root = Path(self.tmp.name) / "claude"
        session = "88888888-8888-4888-8888-888888888888"
        (root / session / "subagents").mkdir(parents=True)

        def line(**event) -> str:
            return json.dumps(event)

        def message(stop: str, input_tokens: int, cached: int, output: int, text: str = "") -> dict:
            content = [{"type": "text", "text": text}] if text else [{"type": "tool_use", "name": "Read", "input": {}}]
            return {"role": "assistant", "content": content, "stop_reason": stop,
                    "usage": {"input_tokens": input_tokens, "cache_read_input_tokens": cached,
                              "cache_creation_input_tokens": 0, "output_tokens": output}}

        (root / f"{session}.jsonl").write_text("\n".join([
            line(type="user", promptId="p1", sessionId=session, timestamp="2026-08-01T00:00:00Z",
                 message={"role": "user", "content": "Do the work."}),
            line(type="assistant", sessionId=session, message=message("end_turn", 10, 50, 5, "Done.")),
        ]) + "\n", encoding="utf-8")
        (root / session / "subagents" / "agent-x.jsonl").write_text("\n".join([
            line(type="user", promptId="q1", sessionId=session, agentId="x", isSidechain=True,
                 timestamp="2026-08-01T00:00:10Z", message={"role": "user", "content": "Look around."}),
            line(type="assistant", sessionId=session, agentId="x", isSidechain=True,
                 message=message("tool_use", 4, 20, 3)),
        ]) + "\n", encoding="utf-8")
        config = self.root / "claude.json"
        config.write_text(json.dumps({"category_config": str(ROOT / "categories.example.json"),
                                      "state_root": str(self.root / "claude-state")}), encoding="utf-8")
        out = subprocess.run([sys.executable, str(ROOT / "session-support"), "--agent", "claude", "--project-config",
                              str(config), "--sessions-root", str(root), "report", "--scope", "last-30", "--format", "json"],
                             capture_output=True, text=True, timeout=60, check=True).stdout
        summary = json.loads(out)["usage_by_session_type"]
        self.assertEqual(65, summary["by_type"]["primary"]["total_tokens"])
        self.assertEqual((1, 27), (summary["by_type"]["subagent"]["sessions"], summary["by_type"]["subagent"]["total_tokens"]))
        self.assertEqual(27, summary["in_progress_total_tokens"])
        self.assertEqual(92, summary["combined"]["total_tokens"])

    def test_parser_records_turn_ids_for_codex(self) -> None:
        import session_sources
        path = next(self.root.glob("rollout-2026-07-01T00-00-00-*.jsonl"))
        state = session_sources.IncrementalRolloutParser(path, {}, None, lambda command: []).update()
        self.assertEqual(["aaaaaaaa-1", "bbbbbbbb-2"], [item["turn_id"] for item in state.turns])


if __name__ == "__main__":
    unittest.main()
