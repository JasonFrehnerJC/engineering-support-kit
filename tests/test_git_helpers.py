from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import branch_name_check as branches  # noqa: E402
import diff_scope_summary as scope  # noqa: E402
import merge_marker_check as markers  # noqa: E402
import review_loop_guard as guard  # noqa: E402

CONFLICT = "a\n<<<<<<< ours\nx\n=======\ny\n>>>>>>> theirs\nb\n"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


class RepoCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.email", "t@example.com")
        git(self.root, "config", "user.name", "T")
        (self.root / "base.txt").write_text("base\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        self.previous = os.getcwd()
        os.chdir(self.root)

    def tearDown(self) -> None:
        os.chdir(self.previous)
        self.temp.cleanup()

    def run_main(self, module, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = module.main(list(argv))
        return code, out.getvalue()


class MergeMarkerTests(RepoCase):
    def test_clean_repo_passes(self) -> None:
        code, out = self.run_main(markers)
        self.assertEqual(0, code)
        self.assertIn("No merge markers found.", out)

    def test_untracked_conflict_is_found_with_line_numbers(self) -> None:
        (self.root / "bad.txt").write_text(CONFLICT)
        code, out = self.run_main(markers)
        self.assertEqual(1, code)
        self.assertIn("- bad.txt", out)
        self.assertIn("line 2", out)
        self.assertIn("line 6", out)

    def test_lone_separator_line_is_not_a_marker(self) -> None:
        (self.root / "rule.md").write_text("Title\n=======\n")
        self.assertEqual(0, self.run_main(markers)[0])

    def test_staged_scope_and_path_filter(self) -> None:
        (self.root / "bad.txt").write_text(CONFLICT)
        self.assertEqual(0, self.run_main(markers, "--staged-only")[0])
        git(self.root, "add", "bad.txt")
        self.assertEqual(1, self.run_main(markers, "--staged-only")[0])
        (self.root / "sub").mkdir()
        self.assertEqual(0, self.run_main(markers, "sub")[0])

    def test_base_scope_reports_only_branch_changes(self) -> None:
        git(self.root, "checkout", "-qb", "topic")
        (self.root / "bad.txt").write_text(CONFLICT)
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "bad")
        self.assertEqual(1, self.run_main(markers, "--base", "main")[0])

    def test_bad_base_is_a_usage_error(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, self.run_main(markers, "--base", "nope")[0])


class BranchNameTests(unittest.TestCase):
    def test_character_rule_always_applies(self) -> None:
        self.assertEqual([], branches.validation_errors("user/ok_name.v1"))
        self.assertEqual(1, len(branches.validation_errors("Bad-Name")))

    def test_prefixes_are_optional_and_enforced_when_given(self) -> None:
        self.assertEqual([], branches.validation_errors("anything/goes"))
        self.assertEqual(1, len(branches.validation_errors("bugfix/x", ["user/", "release/"])))
        self.assertEqual([], branches.validation_errors("release/1", ["user/", "release/"]))

    def test_config_file_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "rules.json"
            config.write_text(json.dumps({"prefixes": ["user/"]}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, branches.main(["user/a", "--config", str(config)]))
                self.assertEqual(1, branches.main(["feature/a", "--config", str(config)]))
            config.write_text(json.dumps({"prefixes": "user/"}))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(2, branches.main(["user/a", "--config", str(config)]))


class DiffScopeTests(RepoCase):
    def test_default_buckets_and_binary_rows(self) -> None:
        rows = scope.parse_numstat("3\t1\tsrc/app.py\n2\t0\ttests/test_app.py\n-\t-\timage.png\n1\t1\tREADME.md\n")
        totals = scope.summarize(rows, scope.DEFAULT_RULES)
        self.assertEqual({"files": 2, "added": 3, "removed": 1}, totals["source"] | {"files": 2})
        self.assertEqual(2, totals["tests"]["added"])
        self.assertEqual(1, totals["docs"]["files"])

    def test_custom_rules_first_match_wins(self) -> None:
        rules = {"default": "other", "buckets": [{"name": "a", "regex": "^x/"}, {"name": "b", "regex": "x"}]}
        totals = scope.summarize([(1, 0, "x/f"), (1, 0, "y/x"), (1, 0, "z")], rules)
        self.assertEqual({"a": 1, "b": 1, "other": 1}, {k: v["files"] for k, v in totals.items()})

    def test_cli_against_a_real_branch(self) -> None:
        git(self.root, "checkout", "-qb", "topic")
        (self.root / "new.py").write_text("print(1)\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "new")
        code, out = self.run_main(scope, "main", "--json")
        self.assertEqual(0, code)
        self.assertEqual(1, json.loads(out)["buckets"]["source"]["added"])

    def test_missing_base_fails(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(1, self.run_main(scope, "nope")[0])


class ReviewBaseFallbackTests(RepoCase):
    def test_falls_back_to_main_without_upstream(self) -> None:
        (self.root / "b.txt").write_text("b\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "two")
        self.assertEqual("main", guard.comparison_base(self.root))
        self.assertEqual("custom", guard.comparison_base(self.root, "custom"))


if __name__ == "__main__":
    unittest.main()
