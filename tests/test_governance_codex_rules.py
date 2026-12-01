from __future__ import annotations

import copy
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "governance"
POLICY_PATH = TOOLS / "policy.example.json"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


GCR = _load("governance_codex_rules")
GP = _load("governance_policy")
POLICY = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
PROMPT_POLICY = dict(POLICY, ask_enforcement="prompt")
CODEX = shutil.which("codex")


def codex_decision(rules_path: Path, command: str) -> str:
    argv = command.split()
    out = subprocess.run([CODEX, "execpolicy", "check", "--rules", str(rules_path), "--", *argv],
                         capture_output=True, text=True, timeout=30)
    if out.returncode != 0 or not out.stdout.strip().startswith("{"):
        raise AssertionError(f"codex execpolicy failed: {out.stderr or out.stdout}")
    return json.loads(out.stdout).get("decision", "none")


class ExpansionTests(unittest.TestCase):
    def test_subcommand_list_becomes_union(self) -> None:
        patterns, approx, reason = GCR.clause_patterns({"program": "git", "subcommand": ["push", "pull"]}, "prompt")
        self.assertEqual([["git", ["push", "pull"]]], patterns)
        self.assertEqual(("exact", None), (approx, reason))

    def test_args_prefix_any_expands_one_rule_each(self) -> None:
        patterns, _, _ = GCR.clause_patterns({"program": "gh", "args_prefix_any": [["pr", "merge"], ["release"]]},
                                             "prompt")
        self.assertEqual([["gh", "pr", "merge"], ["gh", "release"]], patterns)

    def test_flag_after_subcommand_is_under_approximation(self) -> None:
        patterns, approx, _ = GCR.clause_patterns({"program": "git", "subcommand": ["reset"],
                                                   "has_flag": ["--hard", "--merge"]}, "prompt")
        self.assertEqual([["git", "reset", ["--hard", "--merge"]]], patterns)
        self.assertTrue(approx.startswith("under"))

    def test_lacks_flag_over_matches_only_for_prompt(self) -> None:
        clause = {"program": "git", "subcommand": ["checkout"], "lacks_flag": ["-b"]}
        patterns, approx, _ = GCR.clause_patterns(clause, "prompt")
        self.assertEqual([["git", "checkout"]], patterns)
        self.assertTrue(approx.startswith("over"))
        self.assertEqual([], GCR.clause_patterns(clause, "forbidden")[0])

    def test_unexpressible_conditions_are_hook_only(self) -> None:
        for clause in ({"program": "curl", "non_loopback_url": True},
                       {"program": "pip", "subcommand": ["install"], "outside_venv": True},
                       {"program": "npm", "has_flag": ["-g"]},
                       {"program": "rm", "any_of": [{"has_flag_char": ["r"]}]}):
            with self.subTest(clause=clause):
                patterns, _, reason = GCR.clause_patterns(clause, "prompt")
                self.assertEqual([], patterns)
                self.assertTrue(reason)

    def test_every_policy_rule_is_covered_or_listed_hook_only(self) -> None:
        gen = GCR.generate(POLICY)
        covered = {r.rule_id for r in gen.rules} | {item.split(":")[0] for item in gen.hook_only}
        self.assertEqual({r["id"] for r in POLICY["rules"]}, covered)

    def test_deny_rules_only_emit_forbidden_and_ask_rules_only_prompt(self) -> None:
        decisions = {r["id"]: r["decision"] for r in POLICY["rules"]}
        for rule in GCR.generate(POLICY).rules:
            with self.subTest(rule=rule.rule_id, pattern=rule.pattern):
                expected = "forbidden" if decisions[rule.rule_id] == "deny" else "prompt"
                self.assertEqual(expected, rule.decision)
                if rule.decision == "forbidden":
                    self.assertFalse(rule.approximation.startswith("over"))

    def test_selected_examples_agree_with_prefix(self) -> None:
        for rule in GCR.generate(POLICY).rules:
            for example in rule.match:
                self.assertTrue(GCR.prefix_matches(rule.pattern, GCR._argv(example)), example)
            for example in rule.not_match:
                self.assertFalse(GCR.prefix_matches(rule.pattern, GCR._argv(example)), example)


class OutputTests(unittest.TestCase):
    def test_cli_writes_checks_and_detects_stale_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "rules" / "governance.rules"
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(0, GCR.main(["--policy", str(POLICY_PATH), "--output", str(target)]))
                self.assertEqual(0, GCR.main(["--policy", str(POLICY_PATH), "--output", str(target), "--check"]))
            self.assertTrue(target.read_text(encoding="utf-8").startswith("# GENERATED by governance_codex_rules.py"))
            target.write_text("# edited by hand\n", encoding="utf-8")
            with redirect_stdout(out):
                self.assertEqual(1, GCR.main(["--policy", str(POLICY_PATH), "--output", str(target), "--check"]))
            self.assertIn("STALE", out.getvalue())

    def test_missing_policy_is_an_error_and_check_needs_output(self) -> None:
        with redirect_stderr(io.StringIO()):
            self.assertEqual(2, GCR.main(["--policy", "/nonexistent/policy.json"]))
            with self.assertRaises(SystemExit):
                GCR.main(["--policy", str(POLICY_PATH), "--check"])

    def test_log_mode_emits_deny_rules_only(self) -> None:
        log_policy = dict(POLICY, ask_enforcement="log")
        rules = GCR.enforced(GCR.generate(log_policy), log_policy).rules
        self.assertTrue(rules and all(r.decision == "forbidden" for r in rules))
        text = GCR.render_codex_rules(GCR.enforced(GCR.generate(log_policy), log_policy), log_policy)
        self.assertNotIn('decision = "prompt"', text)


@unittest.skipUnless(CODEX, "the codex CLI is not installed")
class CodexExecPolicyTests(unittest.TestCase):
    """The generated file loads in Codex (which validates match/not_match) and decides as the policy says."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.RULES = Path(self.tmp.name) / "prompt.rules"
        self.RULES.write_text(GCR.render_codex_rules(GCR.generate(PROMPT_POLICY), PROMPT_POLICY), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_log_mode_rules_only_forbid(self) -> None:
        log_policy = dict(POLICY, ask_enforcement="log")
        path = Path(self.tmp.name) / "log.rules"
        path.write_text(GCR.render_codex_rules(GCR.enforced(GCR.generate(log_policy), log_policy), log_policy),
                        encoding="utf-8")
        for command, expected in {"git push origin main": "none", "git commit -m x": "none",
                                  "gh auth token": "forbidden", "git credential fill": "forbidden"}.items():
            with self.subTest(command=command):
                self.assertEqual(expected, codex_decision(path, command))

    def test_decisions_match_policy(self) -> None:
        cases = {
            "git push origin main": "prompt",
            "git commit -m x": "prompt",
            "git reset --hard HEAD~1": "prompt",
            "git checkout main": "prompt",
            "gh pr merge 12": "prompt",
            "rm -rf build/": "prompt",
            "sudo ls": "prompt",
            "brew install jq": "prompt",
            "acli jira workitem transition PROJ-1": "prompt",
            "gh auth token": "forbidden",
            "git credential fill": "forbidden",
            "git status": "none",
            "git switch main": "none",
            "git reset HEAD a.txt": "none",
            "gh api repos/x/contents/README.md": "none",
            "rm probe.txt": "none",
            "acli jira workitem view PROJ-1": "none",
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(expected, codex_decision(self.RULES, command))

    def test_engine_and_codex_agree_on_prompted_examples(self) -> None:
        """Every argv-shaped policy example that Codex prompts on must also be ask/deny in the engine."""
        ctx = GP.Context(repo_root="/fixture/project", home="/fixture/home", env={},
                         dirty_status=lambda root: "clean")
        for rule in GCR.generate(POLICY).rules:
            for example in rule.match:
                with self.subTest(rule=rule.rule_id, example=example):
                    decision = GP.evaluate({"tool_name": "Bash", "tool_input": {"command": example}},
                                           GP.load_policy(POLICY_PATH), ctx)
                    self.assertIn(decision.decision, ("ask", "deny"))


if __name__ == "__main__":
    unittest.main()
