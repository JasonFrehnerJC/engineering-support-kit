from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS_ROOT = Path(__file__).resolve().parents[1] / "session_support"
SCRIPT = TOOLS_ROOT / "session_retrospective.py"
SPEC = importlib.util.spec_from_file_location("session_retrospective", TOOLS_ROOT / "session_retrospective.py")
retrospective = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(retrospective)


class SessionRetrospectiveTests(unittest.TestCase):
    def test_current_week_cutoff_is_local_monday_midnight(self) -> None:
        zone = timezone(timedelta(hours=-7))
        cutoff = retrospective.current_week_cutoff(datetime(2026, 10, 2, 14, 30, tzinfo=zone))
        self.assertEqual(cutoff, datetime(2026, 9, 28, 0, 0, tzinfo=zone))

    def test_calendar_day_bounds_use_local_midnight_across_dst(self) -> None:
        zone = ZoneInfo("America/Los_Angeles")
        now = datetime(2026, 11, 5, 12, 30, tzinfo=zone)

        previous_start, latest_start, end = retrospective.calendar_day_bounds(21, now)

        self.assertEqual(previous_start, datetime(2026, 9, 25, 0, 0, tzinfo=zone))
        self.assertEqual(latest_start, datetime(2026, 10, 16, 0, 0, tzinfo=zone))
        self.assertEqual(end, now)
        self.assertEqual(latest_start.utcoffset(), timedelta(hours=-7))
        self.assertEqual(end.utcoffset(), timedelta(hours=-8))

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="session-retrospective-"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.sessions_root = self.root / "sessions"
        self.state_root = self.root / "state"
        self.sessions_root.mkdir()
        self.state_root.mkdir()
        self.config = self.root / "project.json"
        self.config.write_text(json.dumps({
            "default_agent": "codex",
            "category_config": str(TOOLS_ROOT / "categories.example.json"),
            "helper_path_prefixes": ["tools/"],
            "state_root": str(self.state_root),
            "helper_recommendations": {"categories": {}},
        }), encoding="utf-8")

    def write_session(
        self,
        session_id: str,
        timestamp: str,
        turns: int,
        commands_by_turn: dict[int, list[str]] | None = None,
    ) -> None:
        path = self.sessions_root / f"rollout-{timestamp[:10]}-{session_id}.jsonl"
        events = [{
            "type": "session_meta",
            "payload": {"id": session_id, "timestamp": timestamp, "source": "cli"},
        }]
        prompts = (
            "Plan the work.",
            "Review the change.",
            "Debug the failure.",
            "Implement the fix.",
            "Update the documentation.",
        )
        for index in range(1, turns + 1):
            events.extend([
                {"type": "event_msg", "payload": {"type": "task_started"}},
                {"type": "response_item", "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": prompts[(index - 1) % len(prompts)]}],
                }},
            ])
            for command in (commands_by_turn or {}).get(index, []):
                events.append({"type": "response_item", "payload": {
                    "type": "function_call",
                    "arguments": json.dumps({"cmd": command}),
                }})
            events.extend([
                {"type": "event_msg", "payload": {"type": "token_count", "info": {
                    "total_token_usage": {
                        "input_tokens": index * 90,
                        "cached_input_tokens": 0,
                        "output_tokens": index * 10,
                        "reasoning_output_tokens": 0,
                        "total_tokens": index * 100,
                    },
                }}},
                {"type": "event_msg", "timestamp": timestamp, "payload": {
                    "type": "task_complete",
                    "turn_id": f"{session_id}-{index}",
                    "last_agent_message": "Done.",
                }},
            ])
        path.write_text("\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")

    def test_since_windows_metrics_concentration_and_decision_coverage(self) -> None:
        self.write_session("previous-1", "2026-09-01T10:00:00Z", 10)
        self.write_session("previous-2", "2026-09-02T10:00:00Z", 20)
        self.write_session("latest-1", "2026-09-10T10:00:00Z", 40)
        self.write_session("latest-2", "2026-09-11T10:00:00Z", 41)
        (self.state_root / "latest-1.json").write_text(json.dumps({"controls": {"decision": {
            "session_id": "latest-1",
            "recorded_at": "2026-09-10T12:00:00Z",
            "value": "continue",
            "reason": "same_acceptance",
        }}}), encoding="utf-8")

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--project-config",
                str(self.config),
                "--sessions-root",
                str(self.sessions_root),
                "--window",
                "2",
                "--since",
                "2026-09-10",
                "--format",
                "json",
            ],
            cwd=TOOLS_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        report = json.loads(result.stdout)
        latest = report["latest_window"]
        previous = report["previous_window"]

        self.assertEqual(report["contract_version"], 3)
        self.assertEqual(latest["start_at"], "2026-09-10T10:00:00Z")
        self.assertEqual(latest["end_at"], "2026-09-11T10:00:00Z")
        self.assertEqual(previous["start_at"], "2026-09-01T10:00:00Z")
        self.assertEqual(previous["end_at"], "2026-09-02T10:00:00Z")
        self.assertEqual(latest["tokens_per_turn"], 100.0)
        self.assertEqual(latest["top_five_session_token_concentration"], 1.0)
        self.assertEqual(latest["sessions_20_plus"], 2)
        self.assertEqual(latest["sessions_40_plus"], 2)
        self.assertEqual(latest["sessions_5_plus_categories"], 2)
        self.assertEqual(latest["decision_coverage"]["recorded"], 1)
        self.assertEqual(latest["decision_coverage"]["missing"], 1)
        self.assertEqual(
            [item["status"] for item in latest["long_session_decisions"]],
            ["recorded", "missing"],
        )

        config = json.loads(self.config.read_text(encoding="utf-8"))
        config["decision_recording"] = False
        self.config.write_text(json.dumps(config), encoding="utf-8")
        unavailable = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--project-config",
                str(self.config),
                "--sessions-root",
                str(self.sessions_root),
                "--window",
                "2",
                "--since",
                "2026-09-10",
                "--format",
                "json",
            ],
            cwd=TOOLS_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        unavailable_latest = json.loads(unavailable.stdout)["latest_window"]
        self.assertEqual(
            [item["status"] for item in unavailable_latest["long_session_decisions"]],
            ["unavailable", "unavailable"],
        )

    def test_applicable_helper_coverage_distinguishes_any_from_recommended_helpers(self) -> None:
        config = json.loads(self.config.read_text(encoding="utf-8"))
        config["helper_recommendations"] = {
            "categories": {
                "planning": [{"helper": "owner_lookup.sh", "reason": "find the owner"}],
                "review": [{"helper": "change_summary.sh", "reason": "summarize churn"}],
            },
        }
        self.config.write_text(json.dumps(config), encoding="utf-8")
        self.write_session(
            "helper-coverage",
            "2026-10-20T10:00:00Z",
            3,
            commands_by_turn={
                1: ["bash tools/owner_lookup.sh session"],
                2: ["bash tools/owner_lookup.sh review"],
                3: ["bash tools/seam_lookup.sh failure"],
            },
        )

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--project-config",
                str(self.config),
                "--sessions-root",
                str(self.sessions_root),
                "--format",
                "json",
            ],
            cwd=TOOLS_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        latest = json.loads(result.stdout)["latest_window"]

        self.assertEqual(latest["helper_coverage_all_turns"], 1.0)
        self.assertEqual(latest["applicable_turns"], 2)
        self.assertEqual(latest["helper_coverage_applicable_turns"], 1.0)
        self.assertEqual(latest["recommended_helper_turns"], 1)
        self.assertEqual(latest["recommended_helper_coverage_applicable_turns"], 0.5)
        self.assertEqual(latest["recommended_helper_coverage_by_category"]["planning"]["coverage"], 1.0)
        self.assertEqual(latest["recommended_helper_coverage_by_category"]["review"]["missing_turns"], 1)

    def test_days_scope_uses_equal_calendar_windows_and_reports_leading_gap(self) -> None:
        now = datetime(2026, 11, 19, 12).astimezone()
        latest_start = datetime.combine(now.date() - timedelta(days=20), time.min).astimezone()
        comparison_start = datetime.combine(now.date() - timedelta(days=41), time.min).astimezone()
        source_first = comparison_start - timedelta(days=1)
        previous = latest_start - timedelta(days=10)
        latest_first = latest_start
        latest_last = now - timedelta(days=1)
        self.write_session("source-first", source_first.isoformat(), 1)
        self.write_session("previous", previous.isoformat(), 1)
        self.write_session("latest-first", latest_first.isoformat(), 1)
        self.write_session("latest-last", latest_last.isoformat(), 1)

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--project-config",
                str(self.config),
                "--sessions-root",
                str(self.sessions_root),
                "--days",
                "21",
                "--end-at",
                now.isoformat(),
                "--format",
                "json",
            ],
            cwd=TOOLS_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        report = json.loads(result.stdout)

        self.assertEqual(report["scope"], "calendar-days")
        self.assertEqual(report["window_days"], 21)
        self.assertEqual(report["latest_window"]["sessions"], 2)
        self.assertEqual(report["previous_window"]["sessions"], 1)
        self.assertFalse(report["coverage"]["source_leading_gap"])
        self.assertFalse(report["coverage"]["latest_window_activity_gap"])
        self.assertEqual(report["coverage"]["requested_comparison_start_at"], comparison_start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"))
        self.assertEqual(report["coverage"]["source_first_session_at"], source_first.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"))
        self.assertEqual(report["coverage"]["observed_start_at"], latest_first.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"))

    def test_days_scope_distinguishes_source_gap_from_latest_window_activity_gap(self) -> None:
        now = datetime.now().astimezone()
        latest_start = datetime.combine(now.date() - timedelta(days=20), time.min, tzinfo=now.tzinfo)
        first_session = latest_start + timedelta(days=5)
        self.write_session("latest-only", first_session.isoformat(), 1)

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--project-config",
                str(self.config),
                "--sessions-root",
                str(self.sessions_root),
                "--days",
                "21",
                "--format",
                "json",
            ],
            cwd=TOOLS_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        coverage = json.loads(result.stdout)["coverage"]

        self.assertTrue(coverage["source_leading_gap"])
        self.assertTrue(coverage["latest_window_activity_gap"])

        markdown = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--project-config",
                str(self.config),
                "--sessions-root",
                str(self.sessions_root),
                "--days",
                "21",
                "--format",
                "markdown",
            ],
            cwd=TOOLS_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertIn("| Sessions | 1 | unavailable | - |", markdown)
        self.assertIn("| Turns | 1 | unavailable | unavailable |", markdown)
        self.assertNotIn("| Turns | 1 | 0 | +1 |", markdown)


if __name__ == "__main__":
    unittest.main()
