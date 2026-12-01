"""Codex deny-only governance hook (MultiClientGovernanceParity Step 5).

Events follow openai/codex codex-rs/hooks/schema/generated/pre-tool-use.command.input.schema.json:
Bash sends tool_input.command as one shell string; apply_patch sends the patch text under command.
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

TOOLS = Path(__file__).resolve().parents[1] / "governance"
POLICY_PATH = TOOLS / "policy.example.json"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location("governance_codex_hook", TOOLS / "governance_codex_hook.py")
assert SPEC and SPEC.loader
HOOK = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = HOOK
SPEC.loader.exec_module(HOOK)


class CodexHookTests(unittest.TestCase):
    """ask_enforcement 'prompt': ask-class calls must reach a Codex prompt or be denied."""

    ASK_ENFORCEMENT = "prompt"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(dir=os.path.expanduser("~"))
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.state = self.root / "state"
        os.environ[HOOK.gp.POLICY_ENV] = str(POLICY_PATH)
        os.environ["SUPPORT_KIT_GOVERNANCE_REPO_ROOT"] = str(self.repo)
        os.environ["SUPPORT_KIT_GOVERNANCE_STATE_DIR"] = str(self.state)
        self.codex_home = self.root / "codex-home"
        self.codex_home.mkdir()
        os.environ["CODEX_HOME"] = str(self.codex_home)
        os.environ["SUPPORT_KIT_GOVERNANCE_AUDIT_DIR"] = str(self.root / "audit")
        os.environ["SUPPORT_KIT_GOVERNANCE_ASK_ENFORCEMENT"] = self.ASK_ENFORCEMENT

    def tearDown(self) -> None:
        os.environ.pop("CODEX_HOME", None)
        os.environ.pop(HOOK.gp.POLICY_ENV, None)
        os.environ.pop("SUPPORT_KIT_GOVERNANCE_AUDIT_DIR", None)
        os.environ.pop("SUPPORT_KIT_GOVERNANCE_ASK_ENFORCEMENT", None)
        os.environ.pop("SUPPORT_KIT_GOVERNANCE_REPO_ROOT", None)
        os.environ.pop("SUPPORT_KIT_GOVERNANCE_STATE_DIR", None)
        self.tmp.cleanup()

    def event(self, tool: str, tool_input: dict, mode: str = "default", hook: str = "PreToolUse") -> dict:
        return {"session_id": "s1", "turn_id": "t1", "cwd": str(self.repo), "hook_event_name": hook,
                "model": "m", "permission_mode": mode, "tool_name": tool, "tool_use_id": "u1",
                "transcript_path": None, "tool_input": tool_input}

    def run_hook(self, flag: str, payload) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        old = sys.stdin
        sys.stdin = io.StringIO(payload if isinstance(payload, str) else json.dumps(payload))
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = HOOK.main([flag])
        finally:
            sys.stdin = old
        return code, out.getvalue().strip(), err.getvalue()

    def pre(self, tool: str, tool_input: dict, mode: str = "default") -> str:
        code, out, err = self.run_hook("--pre", self.event(tool, tool_input, mode))
        self.assertEqual(0, code, err)
        if not out:
            return ""
        output = json.loads(out)["hookSpecificOutput"]
        self.assertEqual("PreToolUse", output["hookEventName"])
        self.assertEqual("deny", output["permissionDecision"])
        return output["permissionDecisionReason"]

    def bash(self, command: str, mode: str = "default") -> str:
        return self.pre("Bash", {"command": command}, mode)

    # Bash ---------------------------------------------------------------

    def test_canonical_spellings_are_left_to_codex_prompt_rules(self) -> None:
        for command in ("git push origin develop", "git commit -m x", "git status && git push",
                        "sudo -n true", "rm -rf build"):
            with self.subTest(command=command):
                self.assertEqual("", self.bash(command))

    def test_bypass_spellings_are_denied_with_a_prompted_spelling(self) -> None:
        cases = {
            "env git push": "`git push`",
            "git --git-dir=.git push": "`git push`",
            "git -C tools/example push origin main": "`cd tools/example && git push origin main`",
            "bash -c 'git reset --hard'": "`git reset --hard`",
            "git commit -m x > /dev/null": "`git commit -m x`",
        }
        for command, spelling in cases.items():
            with self.subTest(command=command):
                reason = self.bash(command)
                self.assertIn("bypasses Codex's approval prompt", reason)
                self.assertIn(spelling, reason)

    def test_ask_without_any_prompted_spelling_says_the_user_runs_it(self) -> None:
        reason = self.bash("gh api -X PATCH repos/x/y")
        self.assertIn("external-record", reason)
        self.assertIn("they run it themselves", reason)

    def test_deny_rules_always_deny(self) -> None:
        for command in ("cat ~/.ssh/id_ed25519", "gh auth token"):
            with self.subTest(command=command):
                self.assertTrue(self.bash(command).startswith("Governance secret-"))

    def test_no_prompt_modes_deny_even_canonical_spellings(self) -> None:
        for mode in ("bypassPermissions", "dontAsk"):
            with self.subTest(mode=mode):
                reason = self.bash("git push origin develop", mode)
                self.assertIn(f"Codex is in {mode} mode", reason)

    def test_ordinary_commands_are_silent(self) -> None:
        for command in ("git status", "ls -la", "rg TODO src", "python3 -m unittest"):
            with self.subTest(command=command):
                self.assertEqual("", self.bash(command))

    def test_argv_form_is_accepted(self) -> None:
        self.assertIn("bypasses", self.pre("Bash", {"command": ["env", "git", "push"]}))

    # apply_patch -------------------------------------------------------

    def patch(self, *lines: str) -> str:
        return self.pre("apply_patch", {"command": "\n".join(["*** Begin Patch", *lines, "*** End Patch"])})

    def test_patch_to_a_denied_path_is_denied(self) -> None:
        policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
        policy["rules"].insert(0, {"id": "secret-write", "decision": "deny", "reason": "No secrets.",
                                   "match": {"kind": "write_path", "path_set": "secrets"}})
        custom = self.root / "custom.json"
        custom.write_text(json.dumps(policy), encoding="utf-8")
        os.environ[HOOK.gp.POLICY_ENV] = str(custom)
        self.assertIn("secret-write", self.patch("*** Add File: config/.env", "+KEY=1"))

    def test_patch_to_client_config_is_denied_without_prompt(self) -> None:
        reason = self.patch("*** Update File: .codex/hooks.json", "@@", "-a", "+b")
        self.assertIn("client-config", reason)
        self.assertIn("cannot prompt for patches", reason)

    def test_ordinary_patch_is_silent(self) -> None:
        self.assertEqual("", self.patch("*** Update File: src/foo.py", "@@", "-a", "+b"))

    # MCP and other tools ---------------------------------------------------

    def test_mcp_write_is_denied_and_read_is_silent(self) -> None:
        self.assertIn("not configured to prompt",
                      self.pre("mcp__04162a7e-56d8-4c07-bc23-316afbc05f83__send_message", {"to": "x"}))
        self.assertEqual("", self.pre("mcp__04162a7e-56d8-4c07-bc23-316afbc05f83__search_threads", {"q": "x"}))

    def test_codex_app_connector_read_is_silent_and_write_is_denied(self) -> None:
        self.assertEqual("", self.pre("mcp__codex_apps__atlassian__getconfluencecontent", {"content_id": "1"}))
        self.assertIn("external-record", self.pre("mcp__codex_apps__atlassian__createconfluencecontent", {}))

    def codex_config(self, text: str) -> None:
        (self.codex_home / "config.toml").write_text(text, encoding="utf-8")

    CREATE = "mcp__codex_apps__atlassian__createconfluencecontent"

    def test_app_write_is_left_to_codex_prompt_when_apps_default_to_writes(self) -> None:
        self.codex_config('[apps._default]\ndefault_tools_approval_mode = "writes"\n')
        self.assertEqual("", self.pre(self.CREATE, {"title": "x"}))

    def test_app_write_is_denied_when_codex_would_not_prompt(self) -> None:
        configs = {
            "no apps config": "model = \"x\"\n",
            "auto default": '[apps._default]\ndefault_tools_approval_mode = "auto"\n',
            "per-app approve": '[apps._default]\ndefault_tools_approval_mode = "writes"\n'
                               '[apps.atlassian]\ndefault_tools_approval_mode = "approve"\n',
            "per-tool approve": '[apps._default]\ndefault_tools_approval_mode = "writes"\n'
                                '[apps.atlassian.tools.createconfluencecontent]\napproval_mode = "approve"\n',
            "inline approve": '[apps._default]\ndefault_tools_approval_mode = "writes"\n'
                              '[apps]\natlassian = { default_tools_approval_mode = "auto" }\n',
            "subagent reviewer": 'approvals_reviewer = "auto_review"\n'
                                 '[apps._default]\ndefault_tools_approval_mode = "writes"\n',
        }
        for name, text in configs.items():
            with self.subTest(config=name):
                self.codex_config(text)
                self.assertIn("external-record", self.pre(self.CREATE, {}))

    def test_app_write_is_denied_in_no_prompt_mode_even_when_configured(self) -> None:
        self.codex_config('[apps._default]\ndefault_tools_approval_mode = "prompt"\n')
        self.assertIn("bypassPermissions mode", self.pre(self.CREATE, {}, mode="bypassPermissions"))

    def test_mcp_server_write_uses_its_own_server_setting(self) -> None:
        tool = "mcp__slack__send_message"
        self.codex_config('[mcp_servers.slack]\ncommand = "x"\ndefault_tools_approval_mode = "writes"\n')
        self.assertEqual("", self.pre(tool, {}))
        self.codex_config('[apps._default]\ndefault_tools_approval_mode = "writes"\n')
        self.assertIn("[mcp_servers.slack]", self.pre(tool, {}))

    def test_codex_function_tools_are_not_governed_here(self) -> None:
        self.assertEqual("", self.pre("update_plan", {"plan": []}))

    # Failure handling and PostToolUse --------------------------------------

    def test_malformed_event_blocks_with_exit_2(self) -> None:
        code, out, err = self.run_hook("--pre", "not json")
        self.assertEqual((2, ""), (code, out))
        self.assertIn("blocked", err)

    def test_post_never_blocks(self) -> None:
        code, out, _ = self.run_hook("--post", "not json")
        self.assertEqual((0, ""), (code, out))

    def test_post_records_reads_so_overwrite_is_allowed_later(self) -> None:
        notes = self.repo / "notes.md"
        notes.write_text("keep\n", encoding="utf-8")
        self.assertIn("overwrite-unseen", self.bash("cat > notes.md <<'EOF'\nnew\nEOF"))
        code, _, _ = self.run_hook("--post", self.event("Bash", {"command": "sed -n 1,5p notes.md"},
                                                        hook="PostToolUse"))
        self.assertEqual(0, code)
        self.assertIn(str(notes), HOOK.gp.load_seen(str(self.state), "s1"))
        self.assertNotIn("overwrite-unseen", self.bash("cat > notes.md <<'EOF'\nnew\nEOF"))

    def test_post_records_patched_files(self) -> None:
        target = self.repo / "a.md"
        target.write_text("x\n", encoding="utf-8")
        self.run_hook("--post", self.event("apply_patch", {"command": "*** Begin Patch\n*** Update File: a.md\n"
                                                                     "@@\n-x\n+y\n*** End Patch"}, hook="PostToolUse"))
        self.assertIn(str(target), HOOK.gp.load_seen(str(self.state), "s1"))


    def audit(self) -> list[dict]:
        files = list((self.root / "audit").glob("*.jsonl"))
        return [json.loads(line) for f in files for line in f.read_text(encoding="utf-8").splitlines()]

    def test_denies_and_prompts_are_audited(self) -> None:
        self.assertEqual("", self.bash("git push origin develop", "default"))  # prefix rule prompts
        self.assertTrue(self.bash("env git push origin develop", "default"))   # bypass spelling: denied
        self.assertTrue(self.bash("gh auth token", "default"))                 # deny rule
        entries = self.audit()
        self.assertEqual([("publish", "prompted"), ("publish", "denied"), ("secret-print", "denied")],
                         [(e["rule_id"], e["outcome"]) for e in entries])
        self.assertEqual({"codex"}, {e["client"] for e in entries})


class CodexHookLogModeTests(CodexHookTests):
    """ask_enforcement 'log' (full access): ask-class calls run and are audited; denies still block."""

    ASK_ENFORCEMENT = "log"

    def test_ask_class_calls_run_in_every_mode_and_are_logged(self) -> None:
        for mode in ("default", "bypassPermissions"):
            with self.subTest(mode=mode):
                self.assertEqual("", self.bash("env git push origin develop", mode))
                self.assertEqual("", self.pre("mcp__codex_apps__atlassian__createconfluencecontent", {}, mode))
                self.assertEqual("", self.patch("*** Update File: .codex/hooks.json", "@@", "-a", "+b"))
        self.assertIn("mcp__codex_apps__atlassian__createconfluencecontent",
                      [entry["summary"] for entry in self.audit()])
        rules = [entry["rule_id"] for entry in self.audit()]
        self.assertIn("publish", rules)
        self.assertIn("external-record", rules)
        self.assertIn("client-config", rules)

    def test_deny_rules_still_block(self) -> None:
        for command in ("cat ~/.ssh/id_ed25519", "gh auth token"):
            with self.subTest(command=command):
                self.assertTrue(self.bash(command, "bypassPermissions").startswith("Governance secret-"))
        entries = self.audit()
        self.assertEqual(["secret-read", "secret-print"], [e["rule_id"] for e in entries])
        self.assertEqual({("codex", "deny", "denied")}, {(e["client"], e["decision"], e["outcome"]) for e in entries})

    def test_audit_summary_masks_long_tokens(self) -> None:
        self.bash("git push https://user:" + "a" * 40 + "@example.invalid/repo.git main")
        summary = self.audit()[0]["summary"]
        self.assertIn("[masked]", summary)
        self.assertNotIn("a" * 40, summary)

    # Prompt-mode expectations that do not apply when nothing prompts.
    test_bypass_spellings_are_denied_with_a_prompted_spelling = None
    test_ask_without_any_prompted_spelling_says_the_user_runs_it = None
    test_no_prompt_modes_deny_even_canonical_spellings = None
    test_patch_to_client_config_is_denied_without_prompt = None
    test_mcp_write_is_denied_and_read_is_silent = None
    test_app_write_is_denied_when_codex_would_not_prompt = None
    test_app_write_is_denied_in_no_prompt_mode_even_when_configured = None
    test_mcp_server_write_uses_its_own_server_setting = None
    test_post_records_reads_so_overwrite_is_allowed_later = None
    test_codex_app_connector_read_is_silent_and_write_is_denied = None
    test_argv_form_is_accepted = None
    test_denies_and_prompts_are_audited = None


class CodexRepoRootTests(unittest.TestCase):
    """The repository root comes from the override or Git, never from CLAUDE_PROJECT_DIR."""

    def test_claude_project_dir_is_ignored(self) -> None:
        import subprocess
        with tempfile.TemporaryDirectory(dir=os.path.expanduser("~")) as tmp:
            repo = Path(tmp) / "repo"
            other = Path(tmp) / "other"
            repo.mkdir()
            other.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            event = {"session_id": "s", "cwd": str(repo), "hook_event_name": "PreToolUse", "permission_mode": "default",
                     "tool_name": "apply_patch",
                     "tool_input": {"command": "*** Begin Patch\n*** Update File: .codex/hooks.json\n@@\n-a\n+b\n*** End Patch"}}
            env = {k: v for k, v in os.environ.items() if not k.startswith("SUPPORT_KIT_GOVERNANCE_")}
            env.update({"CLAUDE_PROJECT_DIR": str(other), HOOK.gp.POLICY_ENV: str(POLICY_PATH),
                        "SUPPORT_KIT_GOVERNANCE_STATE_DIR": str(Path(tmp) / "state"),
                        "SUPPORT_KIT_GOVERNANCE_AUDIT_DIR": str(Path(tmp) / "audit"),
                        "CODEX_HOME": str(Path(tmp) / "codex-home")})
            result = subprocess.run([sys.executable, str(TOOLS / "governance_codex_hook.py"), "--pre"], input=json.dumps(event),
                                    capture_output=True, text=True, cwd=repo, env=env, timeout=30)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("client-config", result.stdout)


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
