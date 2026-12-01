"""Claude Code fail-closed governance hook adapter.

Hook timeouts and a missing interpreter are covered by `"onFailure": "block"` in the
consumer's settings, not by this adapter; the README says to set it.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1] / "governance"
POLICY_PATH = TOOLS / "policy.example.json"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location("governance_claude_hook", TOOLS / "governance_claude_hook.py")
assert SPEC and SPEC.loader
HOOK = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = HOOK
SPEC.loader.exec_module(HOOK)

MODES = ("manual", "acceptEdits", "auto", "bypassPermissions", "dontAsk", "plan")


class HookCase(unittest.TestCase):
    """Shared setup: a temporary repository, state, and audit folder, and the example policy."""

    ASK_ENFORCEMENT = "prompt"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(dir=os.path.expanduser("~"))
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.state = self.root / "state"
        self.env = mock.patch.dict(os.environ, {
            HOOK.gp.POLICY_ENV: str(POLICY_PATH),
            "SUPPORT_KIT_GOVERNANCE_REPO_ROOT": str(self.repo),
            "SUPPORT_KIT_GOVERNANCE_STATE_DIR": str(self.state),
            "SUPPORT_KIT_GOVERNANCE_AUDIT_DIR": str(self.root / "audit"),
            "SUPPORT_KIT_GOVERNANCE_ASK_ENFORCEMENT": self.ASK_ENFORCEMENT,
        })
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.tmp.cleanup()

    def event(self, tool: str, tool_input: dict, mode: str = "manual", hook: str = "PreToolUse") -> dict:
        return {"session_id": "s1", "cwd": str(self.repo), "hook_event_name": hook, "permission_mode": mode,
                "prompt_id": "p1", "tool_name": tool, "tool_input": tool_input, "tool_use_id": "u1",
                "transcript_path": "/dev/null"}

    def run_hook(self, flag: str, payload) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(payload if isinstance(payload, str) else json.dumps(payload))), \
                redirect_stdout(out), redirect_stderr(err):
            code = HOOK.main([flag])
        return code, out.getvalue().strip(), err.getvalue()

    def pre(self, tool: str, tool_input: dict, mode: str = "manual") -> tuple[str, str]:
        """(decision, reason) for one PreToolUse call; ("", "") when the hook stays silent."""
        code, out, err = self.run_hook("--pre", self.event(tool, tool_input, mode))
        self.assertEqual(0, code, err)
        if not out:
            return "", ""
        output = json.loads(out)["hookSpecificOutput"]
        self.assertEqual("PreToolUse", output["hookEventName"])
        self.assertIn(output["permissionDecision"], ("deny", "ask"))  # never "allow"
        return output["permissionDecision"], output["permissionDecisionReason"]

    def audit(self) -> list[dict]:
        files = list((self.root / "audit").glob("*.jsonl"))
        return [json.loads(line) for f in files for line in f.read_text(encoding="utf-8").splitlines()]



class ClaudeHookTests(HookCase):
    """ask_enforcement 'prompt': deny rules deny, ask-class calls ask, nothing else is emitted."""

    # Deny rules ------------------------------------------------------------

    def test_deny_rules_deny_in_every_mode(self) -> None:
        cases = [
            ("Read", {"file_path": str(Path.home() / ".ssh" / "id_ed25519")}, "secret-read"),
            ("Bash", {"command": "cat ~/.ssh/id_ed25519"}, "secret-read"),
            ("Bash", {"command": "gh auth token"}, "secret-print"),
        ]
        for mode in MODES:
            for tool, tool_input, rule in cases:
                with self.subTest(mode=mode, tool=tool, rule=rule):
                    decision, reason = self.pre(tool, tool_input, mode)
                    self.assertEqual("deny", decision)
                    self.assertTrue(reason.startswith(f"Governance {rule}:"), reason)
        entries = self.audit()
        self.assertEqual(len(MODES) * len(cases), len(entries))
        self.assertEqual({("deny", "denied")}, {(e["decision"], e["outcome"]) for e in entries})

    # Ask-class rules -------------------------------------------------------

    def test_ask_class_calls_ask(self) -> None:
        for tool, tool_input, rule in (
            ("Bash", {"command": "git push origin develop"}, "publish"),
            ("Bash", {"command": "env git commit -m x"}, "commit"),
            ("Edit", {"file_path": str(self.repo / ".claude/settings.json"), "old_string": "a", "new_string": "b"},
             "client-config"),
        ):
            with self.subTest(rule=rule):
                decision, reason = self.pre(tool, tool_input)
                self.assertEqual("ask", decision)
                self.assertIn(rule, reason)
        entries = self.audit()
        self.assertEqual(["publish", "commit", "client-config"], [e["rule_id"] for e in entries])
        self.assertEqual({("ask", "prompted")}, {(e["decision"], e["outcome"]) for e in entries})

    def test_ordinary_calls_are_silent(self) -> None:
        for tool, tool_input in (
            ("Bash", {"command": "git status"}),
            ("Bash", {"command": "rg TODO src"}),
            ("Read", {"file_path": str(self.repo / "README.md")}),
            ("Write", {"file_path": str(self.repo / "new.md"), "content": "x"}),
        ):
            with self.subTest(tool=tool, tool_input=tool_input):
                self.assertEqual(("", ""), self.pre(tool, tool_input))

    # Failure handling ------------------------------------------------------

    def test_malformed_event_blocks_with_exit_2(self) -> None:
        for payload in ("not json", "[1, 2]"):
            with self.subTest(payload=payload):
                code, out, err = self.run_hook("--pre", payload)
                self.assertEqual((2, ""), (code, out))
                self.assertIn("blocked", err)

    def test_policy_load_failure_blocks_with_exit_2(self) -> None:
        with mock.patch.object(HOOK.gp, "load_policy", side_effect=HOOK.gp.PolicyError("broken")):
            code, out, err = self.run_hook("--pre", self.event("Bash", {"command": "git status"}))
        self.assertEqual((2, ""), (code, out))
        self.assertIn("broken", err)

    def test_engine_crash_blocks_with_exit_2(self) -> None:
        with mock.patch.object(HOOK.gp, "evaluate", side_effect=RuntimeError("boom")):
            code, out, _ = self.run_hook("--pre", self.event("Bash", {"command": "git status"}))
        self.assertEqual((2, ""), (code, out))

    def test_unknown_flag_exits_2(self) -> None:
        self.assertEqual(2, self.run_hook("--evaluate", "{}")[0])

    # PostToolUse -----------------------------------------------------------

    def test_post_never_blocks(self) -> None:
        self.assertEqual((0, ""), self.run_hook("--post", "not json")[:2])

    def test_post_records_reads_so_overwrite_is_quiet_later(self) -> None:
        notes = self.repo / "notes.md"
        notes.write_text("keep\n", encoding="utf-8")
        write = {"file_path": str(notes), "content": "new\n"}
        self.assertEqual("overwrite-unseen", self.pre("Write", write)[1].split(":")[0].split()[-1])
        code, _, _ = self.run_hook("--post", self.event("Read", {"file_path": str(notes)}, hook="PostToolUse"))
        self.assertEqual(0, code)
        self.assertIn(str(notes), HOOK.gp.load_seen(str(self.state), "s1"))
        self.assertEqual(("", ""), self.pre("Write", write))


class ClaudeHookLogModeTests(ClaudeHookTests):
    """ask_enforcement 'log' (full access, 2026-11-24): ask-class calls run and are audited."""

    ASK_ENFORCEMENT = "log"

    def test_ask_class_calls_ask(self) -> None:  # replaced: nothing asks in log mode
        for mode in MODES:
            with self.subTest(mode=mode):
                self.assertEqual(("", ""), self.pre("Bash", {"command": "git push origin develop"}, mode))
        entries = self.audit()
        self.assertEqual(len(MODES), len(entries))
        self.assertEqual({"claude"}, {e["client"] for e in entries})
        self.assertEqual({"publish"}, {e["rule_id"] for e in entries})
        self.assertEqual(set(MODES), {e["permission_mode"] for e in entries})

    def test_audit_records_target_not_content(self) -> None:
        settings = self.repo / ".claude" / "settings.json"
        self.pre("Write", {"file_path": str(settings), "content": "SECRET-BODY"})
        self.pre("mcp__claude_ai_Gmail__send_message", {"to": "x", "body": "SECRET-BODY"})
        entries = self.audit()
        self.assertEqual([f"Write {settings}", "mcp__claude_ai_Gmail__send_message"],
                         [e["summary"] for e in entries])
        self.assertNotIn("SECRET-BODY", json.dumps(entries))

    def test_audit_masks_token_segments_in_paths_and_urls(self) -> None:
        token = "b7" * 20
        self.pre("Write", {"file_path": str(self.repo / ".codex" / token / "config.toml"), "content": "x"})
        summaries = [e["summary"] for e in self.audit()]
        self.assertEqual(1, len(summaries))
        self.assertNotIn(token, summaries[0])
        self.assertTrue(summaries[0].endswith("/.codex/[masked]/config.toml"), summaries[0])
        policy = HOOK.gp.load_policy(POLICY_PATH)
        url_summary = HOOK.audit_summary({"tool_name": "WebFetch",
                                          "tool_input": {"url": f"https://example.invalid/dl?key={token}"}}, policy)
        self.assertNotIn(token, url_summary)
        self.assertTrue(url_summary.startswith("WebFetch "), url_summary)

    def test_audit_masks_long_tokens(self) -> None:
        self.pre("Bash", {"command": "git push https://user:" + "a" * 40 + "@example.invalid/r.git main"})
        summary = self.audit()[0]["summary"]
        self.assertIn("[masked]", summary)
        self.assertNotIn("a" * 40, summary)

    def test_post_records_reads_so_overwrite_is_quiet_later(self) -> None:  # the overwrite guard never asks in log mode
        notes = self.repo / "notes.md"
        notes.write_text("keep\n", encoding="utf-8")
        self.assertEqual(("", ""), self.pre("Write", {"file_path": str(notes), "content": "new\n"}))
        self.assertEqual(["overwrite-unseen"], [e["rule_id"] for e in self.audit()])


class ClaudeHookPolicySelectionTests(HookCase):
    """The adapter never falls back to a policy it was not given."""

    def run_main(self, argv, payload) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), redirect_stdout(out), redirect_stderr(err):
            code = HOOK.main(argv)
        return code, out.getvalue().strip(), err.getvalue()

    def test_missing_policy_blocks_the_call(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != HOOK.gp.POLICY_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = self.run_main(["--pre"], self.event("Read", {"file_path": "x"}))
        self.assertEqual((2, ""), (code, out))
        self.assertIn("no policy file", err)

    def test_unreadable_policy_blocks_the_call(self) -> None:
        code, _, err = self.run_main(["--policy", str(self.root / "missing.json"), "--pre"], self.event("Read", {"file_path": "x"}))
        self.assertEqual(2, code)
        self.assertIn("could not evaluate", err)

    def test_policy_flag_overrides_the_environment(self) -> None:
        strict = json.loads(Path(POLICY_PATH).read_text(encoding="utf-8"))
        strict["rules"] = [r for r in strict["rules"] if r["id"] != "commit"]
        custom = self.root / "custom.json"
        custom.write_text(json.dumps(strict), encoding="utf-8")
        event = self.event("Bash", {"command": "git commit -m x"})
        self.assertIn("commit", self.run_main(["--pre"], event)[1])
        self.assertEqual("", self.run_main(["--policy", str(custom), "--pre"], event)[1])


class HookHelpTests(unittest.TestCase):
    def test_help_prints_usage_and_exits_zero_while_no_arguments_still_fail(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(0, HOOK.main(["--help"]))
            self.assertEqual(0, HOOK.main(["-h"]))
            self.assertEqual(2, HOOK.main([]))
        self.assertIn("hook adapter", out.getvalue())
        self.assertIn("usage:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
