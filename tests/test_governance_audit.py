"""Governance audit log: redaction, the shared writer, and the summary."""
from __future__ import annotations

import datetime
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1] / "governance"
POLICY_PATH = TOOLS / "policy.example.json"
sys.path.insert(0, str(TOOLS))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


GP = _load("governance_policy")
AUDIT = _load("governance_audit")
HOOK = _load("governance_claude_hook")

MASK = GP.MASK


class RedactionTests(unittest.TestCase):
    def assert_redacted(self, text: str, secret: str, keep: str = "") -> None:
        out = GP.redact(text)
        self.assertNotIn(secret, out, text)
        self.assertIn(MASK, out, text)
        if keep:
            self.assertIn(keep, out, text)

    def test_token_shaped_strings(self) -> None:
        for token in (
            "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
            "github_pat_11ABCDEFG0123456789_abcdefghij",
            "gho_16C7e42F292c6912E7710c838347Ae178B4a",
            "xoxb-123456789012-abcdefghijkl",
            "sk-proj-abcd1234efgh5678",
            "sk-ant-api03-abcdefgh1234",
            "glpat-abcdEFGH1234ijkl",
            "npm_abcdefghijklmnop1234",
            "AKIAIOSFODNN7EXAMPLE",
            "AIzaSyA1234567890abcdefghijklmnopqrstu",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl",
            "0f3a9c1e5b7d2a4c6e8f0a1b3c5d7e9f",  # 32 hex
            "dGhpcyBpcyBhIHNlY3JldC9rZXkxMjM0NTY3OD/kwYWJjZGVm",  # base64 with a slash
            "0ec7fc03-4573-485b-ac56-c91da4d24a5b",  # UUID (session-like identifier)
            "Zm9vYmFyYmF6cXV4cXV1eHF1dXhmb29iYXI1",  # base64, one digit, one piece
        ):
            with self.subTest(token=token[:12]):
                self.assert_redacted(f"tool --flag {token} next", token, keep="tool --flag")

    def test_authorization_and_credential_headers(self) -> None:
        cases = (
            ('curl -H "Authorization: Bearer abc.def-123" https://api.example.com', "abc.def-123", "Bearer"),
            ("curl -H 'authorization: Basic dXNlcjpwYXNz' https://x", "dXNlcjpwYXNz", "Basic"),
            ("curl -H 'Authorization: token s3cr3t' https://x", "s3cr3t", "token"),
            ("curl -H 'Proxy-Authorization: xyz789' https://x", "xyz789", "Proxy-Authorization"),
            ("curl -H 'X-Api-Key: k123' https://x", "k123", "X-Api-Key"),
            ("curl -H 'Private-Token: pt-42' https://gitlab", "pt-42", "Private-Token"),
            ("curl -H 'Cookie: session=abc' https://x", "abc", "Cookie"),
        )
        for text, secret, keep in cases:
            with self.subTest(text=text):
                self.assert_redacted(text, secret, keep=keep)

    def test_password_and_token_option_values(self) -> None:
        cases = (
            ("mysql -u root -pS3cret db", "S3cret"),
            ("mysql -u root -p S3cret db", "S3cret"),
            ("mysqldump -h h -p hunter2 db", "hunter2"),
            ("sshpass -p hunter2 ssh host", "hunter2"),
            ("acli login --password hunter2", "hunter2"),
            ("acli login --password=hunter2", "hunter2"),
            ("tool --token abcd", "abcd"),
            ("tool --api-key=abcd", "abcd"),
            ("tool --client-secret abcd", "abcd"),
            ("curl -u someone:pw123 https://x", "pw123"),
            ("curl --user someone:pw123 https://x", "pw123"),
            ("openssl enc -pass pass:hunter2", "hunter2"),
            ("git push https://u:p4ss@github.com/x.git main", "p4ss"),
            ("GITHUB_TOKEN=abc gh api x", "abc"),
            ("export API_KEY='xyz' && run", "xyz"),
            ("env DB_PASSWORD=hunter2 ./run.sh", "hunter2"),
        )
        for text, secret in cases:
            with self.subTest(text=text):
                self.assert_redacted(text, secret)

    def test_ordinary_commands_stay_readable(self) -> None:
        for text in (
            "mkdir -p tools/example/x",
            "git log -p -3",
            "ssh -p 2222 host",
            "find . -perm 644 -print",
            "rg password src",
            "git commit -m 'fix token refresh'",
            "cat Documentation~/Systems/Common/Tooling/ImplementationPlan_GovernancePolicyHook.md",
            "python3 -m unittest discover -s tests -p 'test_governance*'",
            "cd /home/someone/Repos/project && git status",
            "cat /home/someone/Repos/project/tools/engineering-support-kit/governance/governance_policy.py",
            "ls /private/tmp/claude-502/-home-someone-Repos-project/scratchpad",
        ):
            with self.subTest(text=text):
                self.assertEqual(text, GP.redact(text))

    def test_whitespace_collapsed_and_length_capped(self) -> None:
        self.assertEqual("a b c", GP.redact("a\n  b\tc"))
        self.assertEqual(GP.AUDIT_SUMMARY_CAP, len(GP.redact("x " * 400)))

    def test_paths_are_redacted_per_segment(self) -> None:
        token = "b7" * 20
        self.assertEqual(f"/repo/.codex/{MASK}/config.toml", GP.redact_path(f"/repo/.codex/{token}/config.toml"))
        long_name = "/repo/Tooling/ImplementationPlan_GovernancePolicyHook.md"
        self.assertEqual(long_name, GP.redact_path(long_name))

    def test_session_hash_is_stable_and_not_the_id(self) -> None:
        self.assertEqual(GP.session_hash("abc"), GP.session_hash("abc"))
        self.assertNotEqual(GP.session_hash("abc"), GP.session_hash("abd"))
        self.assertEqual(12, len(GP.session_hash("abc")))
        self.assertNotIn("abc", GP.session_hash("abc"))
        self.assertIsNone(GP.session_hash(None))


class WriterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(dir=os.path.expanduser("~"))
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "audit"
        patcher = mock.patch.dict(os.environ, {"SUPPORT_KIT_GOVERNANCE_AUDIT_DIR": str(self.dir)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def event(self, **extra) -> dict:
        return dict({"session_id": "raw-session-id-123", "cwd": "/repo", "permission_mode": "bypassPermissions",
                     "tool_name": "Bash", "tool_input": {"command": "git push"}}, **extra)

    def test_entry_fields_and_file_modes(self) -> None:
        decision = GP.Decision("ask", "publish", "Push, force-push, merge, publish, deploy, or release", "r")
        self.assertEqual(0, GP.write_audit(self.event(), decision, "passed", "git push", "claude"))
        files = list(self.dir.glob("*.jsonl"))
        self.assertEqual([f"{datetime.date.today():%Y-%m-%d}.jsonl"], [f.name for f in files])
        self.assertEqual(0o600, files[0].stat().st_mode & 0o777)
        self.assertEqual(0o700, self.dir.stat().st_mode & 0o777)
        entry = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual({"time", "client", "session", "cwd", "permission_mode", "tool", "decision", "outcome",
                          "rule_id", "summary"}, set(entry))
        self.assertEqual(("claude", "ask", "passed", "publish", "git push"),
                         (entry["client"], entry["decision"], entry["outcome"], entry["rule_id"], entry["summary"]))
        self.assertEqual(GP.session_hash("raw-session-id-123"), entry["session"])
        self.assertNotIn("raw-session-id-123", files[0].read_text(encoding="utf-8"))

    def test_entries_append(self) -> None:
        decision = GP.Decision("deny", "secret-print")
        for _ in range(3):
            GP.write_audit(self.event(), decision, "denied", "gh auth token", "codex")
        lines = next(self.dir.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()
        self.assertEqual(3, len(lines))

    def test_unwritable_dir_never_raises(self) -> None:
        blocker = Path(self.tmp.name) / "blocker"
        blocker.write_text("", encoding="utf-8")
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"SUPPORT_KIT_GOVERNANCE_AUDIT_DIR": str(blocker / "audit")}), redirect_stderr(err):
            self.assertEqual(0, GP.write_audit(self.event(), GP.Decision("ask", "commit"), "passed", "x", "claude"))
        self.assertIn("audit entry not written", err.getvalue())

    def test_hook_redacts_shell_credentials(self) -> None:
        payload = self.event(tool_input={"command": "curl -X POST -H 'Authorization: Bearer s3cr3tvalue' "
                                                    "-d @body.json https://api.example.com/x"})
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SUPPORT_KIT_GOVERNANCE_ASK_ENFORCEMENT": "log", GP.POLICY_ENV: str(POLICY_PATH)}), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), redirect_stdout(out):
            self.assertEqual(0, HOOK.main(["--pre"]))
        self.assertEqual("", out.getvalue())
        entry = json.loads(next(self.dir.glob("*.jsonl")).read_text(encoding="utf-8"))
        self.assertEqual("external-other", entry["rule_id"])
        self.assertNotIn("s3cr3tvalue", entry["summary"])
        self.assertIn("Authorization: Bearer [masked]", entry["summary"])


class RetentionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def touch(self, name: str) -> Path:
        path = self.dir / name
        path.write_text("{}\n", encoding="utf-8")
        return path

    def test_prune_keeps_the_window_and_unrelated_files(self) -> None:
        today = datetime.date(2026, 11, 25)
        for name in ("2026-08-27.jsonl", "2026-08-28.jsonl", "2026-11-25.jsonl", "notes.jsonl", "2026-01-01.txt"):
            self.touch(name)
        removed = GP.prune_audit(self.dir, today, 90)
        self.assertEqual(["2026-08-27.jsonl"], removed)  # 2026-08-28 is day 90
        self.assertEqual(["2026-01-01.txt", "2026-08-28.jsonl", "2026-11-25.jsonl", "notes.jsonl"],
                         sorted(p.name for p in self.dir.iterdir()))

    def test_first_entry_of_the_day_prunes_once(self) -> None:
        old = self.touch("2000-01-01.jsonl")
        env = {"SUPPORT_KIT_GOVERNANCE_AUDIT_DIR": str(self.dir), "SUPPORT_KIT_GOVERNANCE_AUDIT_RETENTION_DAYS": "30"}
        with mock.patch.dict(os.environ, env):
            GP.write_audit({}, GP.Decision("ask", "commit"), "passed", "git commit", "claude")
            self.assertFalse(old.exists())
            late = self.touch("2000-01-02.jsonl")  # appears after today's file exists: left for tomorrow
            GP.write_audit({}, GP.Decision("ask", "commit"), "passed", "git commit", "claude")
            self.assertTrue(late.exists())

    def test_retention_setting_and_validation(self) -> None:
        with mock.patch.dict(os.environ, {"SUPPORT_KIT_GOVERNANCE_AUDIT_RETENTION_DAYS": "0"}):
            self.assertEqual(1, GP.audit_retention_days())
        with mock.patch.dict(os.environ, {"SUPPORT_KIT_GOVERNANCE_AUDIT_RETENTION_DAYS": "x"}):
            self.assertEqual(GP.DEFAULT_AUDIT_RETENTION_DAYS, GP.audit_retention_days())
        self.assertEqual(90, GP.load_policy(POLICY_PATH)["audit_retention_days"])
        for bad in (0, "90", 1.5, True):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(GP.PolicyError, "audit_retention_days"):
                    GP.validate_policy(dict(GP.load_policy(POLICY_PATH), audit_retention_days=bad))


class SummaryTests(unittest.TestCase):
    TODAY = datetime.date(2026, 11, 25)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        legacy = {"time": "2026-11-24T10:00:00-08:00", "client": "codex", "session_id": "legacy-raw-id",
                  "cwd": "/repo", "permission_mode": "default", "tool": "Bash", "rule_id": "publish",
                  "summary": "git push"}
        new = [
            {"time": "2026-11-25T09:00:00-08:00", "client": "claude", "session": "aaa", "decision": "deny",
             "outcome": "denied", "rule_id": "secret-read", "summary": "cat ~/.ssh/id"},
            {"time": "2026-11-25T09:05:00-08:00", "client": "claude", "session": "aaa", "decision": "ask",
             "outcome": "ran", "rule_id": "publish", "summary": "git push origin develop"},
        ]
        (self.dir / "2026-11-24.jsonl").write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        (self.dir / "2026-11-25.jsonl").write_text("\n".join(json.dumps(e) for e in new) + "\nnot json\n",
                                                   encoding="utf-8")
        (self.dir / "2026-11-10.jsonl").write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        (self.dir / "notes.jsonl").write_text("ignored\n", encoding="utf-8")

    def summary(self, days: int = 7, limit: int = 30, client=None) -> dict:
        entries, malformed, files = AUDIT.load_entries(self.dir, days, today=self.TODAY)
        if client:
            entries = [e for e in entries if e["client"] == client]
        return AUDIT.summarise(entries, malformed, files, days, limit)

    def test_counts_and_legacy_entries(self) -> None:
        s = self.summary()
        self.assertEqual(3, s["entries"])
        self.assertEqual(1, s["malformed_lines"])
        self.assertEqual(["2026-11-24.jsonl", "2026-11-25.jsonl"], s["files"])
        self.assertEqual({"passed": 2, "denied": 1}, s["by_outcome"])
        self.assertEqual({"claude": 2, "codex": 1}, s["by_client"])
        self.assertEqual({"rule_id": "publish", "decision": "ask", "count": 2}, s["by_rule"][0])
        self.assertEqual(2, s["sessions"])
        self.assertNotIn("legacy-raw-id", json.dumps(s))

    def test_days_window_and_client_filter(self) -> None:
        self.assertEqual(2, self.summary(days=1)["entries"])
        self.assertEqual(4, self.summary(days=30)["entries"])
        self.assertEqual({"codex": 1}, self.summary(client="codex")["by_client"])

    def test_recent_list_is_newest_last_and_limited(self) -> None:
        recent = self.summary(limit=2)["recent"]
        self.assertEqual(["cat ~/.ssh/id", "git push origin develop"], [e["summary"] for e in recent])
        self.assertEqual([], self.summary(limit=0)["recent"])

    def test_render_lists_rules_and_recent(self) -> None:
        text = AUDIT.render(self.summary())
        self.assertIn("3 decision(s) in 2 file(s)", text)
        self.assertIn("Skipped 1 malformed line(s).", text)
        self.assertIn("deny  secret-read", text)
        self.assertIn("denied", text)

    def test_cli_json_and_missing_dir(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(0, AUDIT.main(["--dir", str(self.dir / "missing"), "--json"]))
        self.assertEqual(0, json.loads(out.getvalue())["entries"])

    def test_script_runs_standalone(self) -> None:
        result = subprocess.run([sys.executable, str(TOOLS / "governance_audit.py"), "--dir", str(self.dir), "--days", "30"],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Governance audit, last 30 day(s)", result.stdout)


if __name__ == "__main__":
    unittest.main()
