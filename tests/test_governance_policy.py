from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1] / "governance"
POLICY_PATH = TOOLS / "policy.example.json"
SCRIPT = TOOLS / "governance_policy.py"
SPEC = importlib.util.spec_from_file_location("governance_policy", SCRIPT)
assert SPEC and SPEC.loader
GP = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = GP
SPEC.loader.exec_module(GP)

POLICY = GP.load_policy(POLICY_PATH)
RULES = {rule["id"]: rule for rule in POLICY["rules"]}
REPO = "/fixture/project"
HOME = "/fixture/home"
PATH_TOOLS = {"Read": "file_path", "Write": "file_path", "Edit": "file_path", "NotebookEdit": "notebook_path"}


def ctx(**overrides) -> "GP.Context":
    base = dict(repo_root=REPO, home=HOME, env={}, dirty_status=lambda root: "repository: clean")
    base.update(overrides)
    return GP.Context(**base)


def example_event(example: str, cwd: str = REPO) -> dict:
    """Turn a policy example ("Write path", "mcp__x__y key=value", or shell) into a hook event."""
    head, _, rest = example.partition(" ")
    if head in PATH_TOOLS:
        return {"tool_name": head, "tool_input": {PATH_TOOLS[head]: rest.strip()}, "cwd": cwd}
    if head == "Artifact":
        return {"tool_name": "Artifact", "tool_input": {"action": rest.strip()} if rest.strip() != "publish" else {}, "cwd": cwd}
    if head.startswith("mcp__") or (head[:1].isupper() and head.isidentifier()):
        tool_input = dict(pair.split("=", 1) for pair in shlex.split(rest)) if rest else {}
        return {"tool_name": head, "tool_input": tool_input, "cwd": cwd}
    return {"tool_name": "Bash", "tool_input": {"command": example}, "cwd": cwd}


def rule_hits(rule_id: str, event: dict, context=None) -> bool:
    context = context or ctx()
    call = GP.build_call(event, POLICY, context)
    if call.unparsed is not None:
        raise AssertionError(f"unparsed shell for {event}: {call.unparsed}")
    return GP.match_rule(RULES[rule_id]["match"], call, POLICY, context)


def decide(event: dict, context=None) -> "GP.Decision":
    return GP.evaluate(event, POLICY, context or ctx())


def bash(command: str, cwd: str = REPO) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}


class PolicyFileTests(unittest.TestCase):
    def test_policy_loads_and_validates(self) -> None:
        self.assertEqual(14, len(POLICY["rules"]))

    def test_unknown_match_key_fails_validation(self) -> None:
        broken = copy.deepcopy(POLICY)
        broken["rules"][3]["match"]["any"][0]["has_flagg"] = ["-x"]
        with self.assertRaisesRegex(GP.PolicyError, "unknown shell match key"):
            GP.validate_policy(broken)

    def test_unknown_match_kind_fails_validation(self) -> None:
        broken = copy.deepcopy(POLICY)
        broken["rules"][0]["match"]["kind"] = "read_paths"
        with self.assertRaisesRegex(GP.PolicyError, "unknown match kind"):
            GP.validate_policy(broken)

    def test_every_rule_has_examples(self) -> None:
        for rule in POLICY["rules"]:
            self.assertTrue(rule["examples"]["hit"], rule["id"])
            self.assertTrue(rule["examples"]["miss"], rule["id"])


class ExampleTests(unittest.TestCase):
    """Every context-free example in governance_policy.json must behave as declared."""

    def test_hit_examples_match_their_rule(self) -> None:
        for rule in POLICY["rules"]:
            for example in rule["examples"]["hit"]:
                if "  #" in example:
                    continue
                with self.subTest(rule=rule["id"], example=example):
                    self.assertTrue(rule_hits(rule["id"], example_event(example)))

    def test_miss_examples_do_not_match_their_rule(self) -> None:
        for rule in POLICY["rules"]:
            for example in rule["examples"]["miss"]:
                if "  #" in example:
                    continue
                with self.subTest(rule=rule["id"], example=example):
                    self.assertFalse(rule_hits(rule["id"], example_event(example)))


class ShellNormalisationTests(unittest.TestCase):
    """Spellings the prefix-based permission backstop misses (the project's governance notes)."""

    def test_bypass_spellings_of_push_ask(self) -> None:
        for command in (
            "git --git-dir=.git push origin HEAD",
            "env git push",
            "env -u FOO GIT_TRACE=1 git push",
            "command git push",
            "/usr/bin/git push",
            "git -c core.x=y -C tools/example push",
            "true && git push",
            "echo ok; git push",
            "bash -c 'git push origin develop'",
            "sh -c \"cd tools/example && git push\"",
            "echo $(git push)",
            "echo `git push`",
            "nohup git push &",
            "xargs -n 1 git push < remotes.txt",
            "( git push )",
            "if true; then git push; fi",
            "bash <<'EOF'\ngit push\nEOF",
        ):
            with self.subTest(command=command):
                decision = decide(bash(command))
                self.assertEqual("ask", decision.decision)
                self.assertEqual("publish", decision.rule_id)

    def test_quoted_and_heredoc_text_is_not_a_command(self) -> None:
        for command in (
            "echo 'git push'",
            "git log --grep='git push'",
            "cat <<'EOF' > /tmp/x\ngit push\nrm -rf /\nEOF",
            "printf '%s\\n' \"git commit\"",
        ):
            with self.subTest(command=command):
                self.assertIsNone(decide(bash(command)).decision)

    def test_eval_and_variable_commands_ask_as_unparsed(self) -> None:
        for command in ("eval \"$CMD\"", "$GIT push", "echo 'unterminated"):
            with self.subTest(command=command):
                decision = decide(bash(command))
                self.assertEqual("ask", decision.decision)
                self.assertEqual("unparsed-shell", decision.rule_id)

    def test_cd_changes_resolution_of_relative_paths(self) -> None:
        self.assertTrue(rule_hits("client-config", bash("cd .git && echo x >> info/exclude")))
        self.assertTrue(rule_hits("secret-read", bash("cd ~/.ssh && cat id_example")))

    def test_sudo_both_asks_and_unwraps(self) -> None:
        self.assertTrue(rule_hits("machine-change", bash("sudo -u root git push")))
        self.assertTrue(rule_hits("publish", bash("sudo -u root git push")))

    def test_secret_read_through_cat_is_denied_not_just_read_tool(self) -> None:
        decision = decide(bash("cat ~/.ssh/id_example | pbcopy"))
        self.assertEqual("deny", decision.decision)
        self.assertEqual("secret-read", decision.rule_id)

    def test_redirect_to_dev_null_is_not_a_write(self) -> None:
        self.assertIsNone(decide(bash("git status > /dev/null 2>&1")).decision)


class EvaluationOrderTests(unittest.TestCase):
    def test_deny_wins_over_earlier_ask(self) -> None:
        decision = decide(bash("git commit -m x && cat .env"))
        self.assertEqual("deny", decision.decision)
        self.assertEqual("secret-read", decision.rule_id)

    def test_first_ask_wins_among_asks(self) -> None:
        decision = decide(bash("git commit -m x && git push"))
        self.assertEqual("commit", decision.rule_id)

    def test_no_match_is_silent_never_allow(self) -> None:
        for event in (bash("ls -la"), example_event("Read README.md"), example_event("Glob")):
            with self.subTest(event=event):
                self.assertIsNone(decide(event).decision)

    def test_decision_carries_matrix_action_and_reason(self) -> None:
        decision = decide(bash("git commit -m x"))
        self.assertEqual("Create a local commit", decision.matrix_action)
        self.assertIn("explicit authorization", decision.reason)

    def test_destructive_git_reason_reports_tree_state(self) -> None:
        context = ctx(dirty_status=lambda root: "repository: 3 uncommitted path(s)")
        decision = decide(bash("git reset --hard HEAD~1"), context)
        self.assertEqual("git-destructive", decision.rule_id)
        self.assertIn("3 uncommitted path(s)", decision.reason)


class StatefulRuleTests(unittest.TestCase):
    """Overwrite-guard and pip venv examples need real files or environment."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(dir=os.path.expanduser("~"))
        self.root = self.tmp.name
        self.existing = os.path.join(self.root, "notes.md")
        Path(self.existing).write_text("keep me\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def context(self, seen=()):
        return ctx(repo_root=self.root, seen=frozenset(seen))

    def test_overwrite_of_unseen_existing_file_asks(self) -> None:
        for event in (
            {"tool_name": "Write", "tool_input": {"file_path": self.existing}, "cwd": self.root},
            bash("cat > notes.md <<EOF\nnew\nEOF", cwd=self.root),
            bash("cp other.md notes.md", cwd=self.root),
        ):
            with self.subTest(event=event):
                decision = decide(event, self.context())
                self.assertEqual("overwrite-unseen", decision.rule_id)

    def test_overwrite_of_seen_or_new_file_or_append_is_silent(self) -> None:
        cases = (
            ({"tool_name": "Write", "tool_input": {"file_path": self.existing}, "cwd": self.root}, [self.existing]),
            ({"tool_name": "Write", "tool_input": {"file_path": os.path.join(self.root, "new.md")}, "cwd": self.root}, []),
            (bash("echo x >> notes.md", cwd=self.root), []),
            ({"tool_name": "Edit", "tool_input": {"file_path": self.existing}, "cwd": self.root}, []),
        )
        for event, seen in cases:
            with self.subTest(event=event):
                self.assertIsNone(decide(event, self.context(seen)).decision)

    def test_overwrite_of_temp_file_is_silent(self) -> None:
        with tempfile.NamedTemporaryFile(dir="/tmp", delete=False) as handle:
            path = handle.name
        try:
            self.assertIsNone(decide(bash(f"echo x > {path}", cwd=self.root), self.context()).decision)
        finally:
            os.unlink(path)

    def test_pip_install_inside_venv_is_silent(self) -> None:
        context = ctx(env={"VIRTUAL_ENV": "/fixture/.venv"})
        self.assertFalse(rule_hits("machine-change", bash("pip install -r requirements.txt"), context))
        self.assertFalse(rule_hits("machine-change", bash(".venv/bin/pip install requests")))
        self.assertTrue(rule_hits("machine-change", bash("pip install requests")))


class SeenStoreTests(unittest.TestCase):
    """PostToolUse seen list that feeds the overwrite guard."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(dir=os.path.expanduser("~"))
        self.root = os.path.join(self.tmp.name, "repo")
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(self.root)
        self.notes = os.path.join(self.root, "notes.md")
        Path(self.notes).write_text("keep me\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def record(self, event: dict, session: str = "s1") -> None:
        event = dict(event, session_id=session, hook_event_name="PostToolUse")
        paths = GP.seen_paths_from_event(event, POLICY, ctx(repo_root=self.root))
        GP.record_seen(self.state, session, paths)

    def overwrite_decision(self, session: str = "s1") -> "GP.Decision":
        seen = GP.load_seen(self.state, session)
        event = {"tool_name": "Write", "tool_input": {"file_path": self.notes}, "cwd": self.root}
        return decide(event, ctx(repo_root=self.root, seen=seen))

    def test_read_tool_then_overwrite_is_silent(self) -> None:
        self.assertEqual("overwrite-unseen", self.overwrite_decision().rule_id)
        self.record({"tool_name": "Read", "tool_input": {"file_path": self.notes}, "cwd": self.root})
        self.assertIsNone(self.overwrite_decision().decision)

    def test_shell_read_then_overwrite_is_silent(self) -> None:
        self.record(bash("sed -n 1,20p notes.md", cwd=self.root))
        self.assertIsNone(self.overwrite_decision().decision)

    def test_shell_write_marks_file_seen(self) -> None:
        self.record(bash("echo x >> notes.md", cwd=self.root))
        self.assertIsNone(self.overwrite_decision().decision)

    def test_seen_list_is_per_session(self) -> None:
        self.record({"tool_name": "Read", "tool_input": {"file_path": self.notes}, "cwd": self.root}, session="s1")
        self.assertEqual("overwrite-unseen", self.overwrite_decision(session="s2").rule_id)

    def test_only_existing_files_are_recorded(self) -> None:
        paths = GP.seen_paths_from_event(bash("grep -r foo missing.txt notes.md", cwd=self.root), POLICY,
                                         ctx(repo_root=self.root))
        self.assertEqual([self.notes], paths)

    def test_store_is_private_and_session_id_is_sanitised(self) -> None:
        GP.record_seen(self.state, "../../evil id", [self.notes])
        target = GP.seen_file(self.state, "../../evil id")
        self.assertEqual(Path(self.state, "seen"), target.parent)
        self.assertEqual(0o600, target.stat().st_mode & 0o777)
        self.assertEqual(0o700, target.parent.stat().st_mode & 0o777)

    def test_cap_keeps_most_recent_paths(self) -> None:
        GP.record_seen(self.state, "s1", [f"/p/{i}" for i in range(GP.SEEN_CAP + 10)])
        seen = GP.load_seen(self.state, "s1")
        self.assertEqual(GP.SEEN_CAP, len(seen))
        self.assertNotIn("/p/0", seen)
        self.assertIn(f"/p/{GP.SEEN_CAP + 9}", seen)

    def test_new_session_prunes_lists_older_than_a_week(self) -> None:
        GP.record_seen(self.state, "old", ["/p/a"])
        old = GP.seen_file(self.state, "old")
        week_ago = old.stat().st_mtime - GP.SEEN_MAX_AGE_S - 60
        os.utime(old, (week_ago, week_ago))
        GP.record_seen(self.state, "new", ["/p/b"])
        self.assertFalse(old.exists())

    def test_unwritable_store_never_raises(self) -> None:
        blocker = os.path.join(self.tmp.name, "blocker")
        Path(blocker).write_text("", encoding="utf-8")
        self.assertEqual(0, GP.record_seen(blocker, "s1", [self.notes]))


class McpTests(unittest.TestCase):
    def test_verb_detection_handles_snake_and_camel_case(self) -> None:
        self.assertEqual("write_verbs", GP.mcp_verb_category("createJiraIssue", POLICY))
        self.assertEqual("write_verbs", GP.mcp_verb_category("canvas_update_from_svg", POLICY))
        self.assertEqual("read_verbs", GP.mcp_verb_category("canvas_search", POLICY))
        self.assertEqual("delete_verbs", GP.mcp_verb_category("trash_thread", POLICY))
        self.assertIsNone(GP.mcp_verb_category("do_thing", POLICY))

    def test_reinstalled_connector_with_new_id_still_asks_by_verb(self) -> None:
        decision = decide({"tool_name": "mcp__ffffffff-0000-1111-2222-333333333333__send_message", "tool_input": {}})
        self.assertEqual("ask", decision.decision)
        self.assertEqual("external-other", decision.rule_id)

    def test_named_connector_write_uses_record_row(self) -> None:
        decision = decide({"tool_name": "mcp__plugin_engineering_atlassian__createJiraIssue", "tool_input": {}})
        self.assertEqual("external-record", decision.rule_id)

    def test_connector_read_is_silent(self) -> None:
        self.assertIsNone(decide({"tool_name": "mcp__plugin_engineering_atlassian__getJiraIssue", "tool_input": {}}).decision)

    def test_codex_app_tools_use_the_app_as_server(self) -> None:
        self.assertEqual(("atlassian", "getconfluencecontent"),
                         GP.mcp_parts("mcp__codex_apps__atlassian__getconfluencecontent"))
        self.assertEqual(("atlassian", "getconfluencecontent"),
                         GP.mcp_parts("mcp__codex_apps__atlassian_getconfluencecontent"))

    def test_codex_app_reads_are_silent(self) -> None:
        for name in ("mcp__codex_apps__atlassian__getconfluencecontent",
                     "mcp__codex_apps__atlassian_searchjiraissuesusingjql"):
            with self.subTest(name=name):
                self.assertIsNone(decide({"tool_name": name, "tool_input": {}}).decision)

    def test_codex_app_writes_use_record_row(self) -> None:
        for name in ("mcp__codex_apps__atlassian__createconfluencecontent",
                     "mcp__codex_apps__atlassian__editjiraissue",
                     "mcp__codex_apps__atlassian__addoreditjiraissuecomment"):
            with self.subTest(name=name):
                self.assertEqual("external-record", decide({"tool_name": name, "tool_input": {}}).rule_id)

    def test_run_together_read_verb_followed_by_write_verb_asks(self) -> None:
        self.assertEqual("write_verbs", GP.mcp_verb_category("getorcreatepage", POLICY))
        self.assertEqual("delete_verbs", GP.mcp_verb_category("listanddeletepages", POLICY))
        self.assertIsNone(GP.mcp_verb_category("executewrite", POLICY))
        self.assertEqual("ask", decide({"tool_name": "mcp__codex_apps__atlassian__executewrite",
                                        "tool_input": {}}).decision)


class PolicyParameterTests(unittest.TestCase):
    """Behaviour that the policy file, not the engine, decides."""

    def sidecar_policy(self, suffixes) -> dict:
        policy = copy.deepcopy(POLICY)
        policy["path_sets"]["sidecars"] = ["**/*.meta"]
        policy["writers"]["paired_suffixes"] = suffixes
        policy["rules"].insert(0, {
            "id": "sidecar", "decision": "deny", "reason": "Sidecars are generated.",
            "match": {"kind": "write_path", "path_set": "sidecars", "allow_paired_move": True},
        })
        GP.validate_policy(policy)
        return policy

    def decide_with(self, policy: dict, command: str) -> "GP.Decision":
        return GP.evaluate(bash(command), policy, ctx())

    def test_paired_move_is_allowed_only_when_the_policy_lists_the_suffix(self) -> None:
        move = "mv a.bin.meta b.bin.meta"
        self.assertIsNone(self.decide_with(self.sidecar_policy([".meta"]), move).rule_id)
        self.assertEqual("sidecar", self.decide_with(self.sidecar_policy([]), move).rule_id)
        self.assertEqual("sidecar", self.decide_with(self.sidecar_policy([".meta"]), "cp a.meta b.meta").rule_id)
        self.assertEqual("sidecar", self.decide_with(self.sidecar_policy([".meta"]), "echo x > c.meta").rule_id)

    def test_dirty_status_lists_the_repository_and_each_nested_repository(self) -> None:
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            for folder in (tmp, os.path.join(tmp, "inner")):
                os.makedirs(folder, exist_ok=True)
                subprocess.run(["git", "init", "-q", folder], check=True)
            Path(tmp, "inner", "new.txt").write_text("x")
            status = GP.default_dirty_status(tmp, {"nested_repositories": ["inner", "missing"]})
        self.assertIn("repository: 1 uncommitted path(s)", status)
        self.assertIn("inner: 1 uncommitted path(s)", status)
        self.assertIn("missing: unknown", status)
        self.assertEqual("repository: unknown", GP.default_dirty_status("/nonexistent-dir-for-test"))

    def test_audit_retention_comes_from_the_given_policy(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "SUPPORT_KIT_GOVERNANCE_AUDIT_RETENTION_DAYS"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(7, GP.audit_retention_days({"audit_retention_days": 7}))
            self.assertEqual(GP.DEFAULT_AUDIT_RETENTION_DAYS, GP.audit_retention_days())


class CliTests(unittest.TestCase):
    def run_cli(self, argv, stdin: str):
        out, err = io.StringIO(), io.StringIO()
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(stdin)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = GP.main(argv)
        finally:
            sys.stdin = old_stdin
        return code, out.getvalue(), err.getvalue()

    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {GP.POLICY_ENV: str(POLICY_PATH)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_default_repo_root_prefers_project_dir_then_git_toplevel(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": "/fixture/project"}):
            self.assertEqual("/fixture/project", GP.default_repo_root())
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(os.path.isdir(os.path.join(GP.default_repo_root(), ".git")))

    def test_no_policy_is_an_error_not_a_default(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != GP.POLICY_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = self.run_cli(["--check"], "")
        self.assertEqual(2, code)
        self.assertIn("no policy file", err)

    def test_check_passes(self) -> None:
        code, out, _ = self.run_cli(["--check"], "")
        self.assertEqual(0, code)
        self.assertIn("14 rules", out)

    def test_evaluate_prints_decision(self) -> None:
        code, out, _ = self.run_cli(["--evaluate", "--repo-root", REPO], json.dumps(bash("git push")))
        self.assertEqual(0, code)
        self.assertEqual("publish", json.loads(out)["rule_id"])

    def test_record_then_evaluate_uses_session_seen_list(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.path.expanduser("~")) as tmp:
            root, state = os.path.join(tmp, "repo"), os.path.join(tmp, "state")
            os.makedirs(root)
            notes = os.path.join(root, "notes.md")
            Path(notes).write_text("x\n", encoding="utf-8")
            base = ["--repo-root", root, "--state-dir", state]
            write = {"tool_name": "Write", "tool_input": {"file_path": notes}, "cwd": root, "session_id": "cli"}
            _, out, _ = self.run_cli(["--evaluate", *base], json.dumps(write))
            self.assertEqual("overwrite-unseen", json.loads(out)["rule_id"])
            read = {"tool_name": "Read", "tool_input": {"file_path": notes}, "cwd": root, "session_id": "cli",
                    "hook_event_name": "PostToolUse"}
            code, out, _ = self.run_cli(["--record-seen", *base], json.dumps(read))
            self.assertEqual((0, ""), (code, out))
            _, out, _ = self.run_cli(["--evaluate", *base], json.dumps(write))
            self.assertIsNone(json.loads(out)["decision"])

    def test_record_seen_never_fails_on_bad_input(self) -> None:
        code, out, err = self.run_cli(["--record-seen"], "not json")
        self.assertEqual((0, ""), (code, out))
        self.assertIn("not updated", err)

    def test_malformed_event_exits_2(self) -> None:
        for stdin in ("not json", "[]"):
            with self.subTest(stdin=stdin):
                code, _, err = self.run_cli(["--evaluate"], stdin)
                self.assertEqual(2, code)
                self.assertIn("cannot evaluate", err)

    def test_broken_policy_exits_2(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write("{}")
        try:
            code, _, err = self.run_cli(["--check", "--policy", handle.name], "")
            self.assertEqual(2, code)
            self.assertIn("missing", err)
        finally:
            os.unlink(handle.name)


if __name__ == "__main__":
    unittest.main()
