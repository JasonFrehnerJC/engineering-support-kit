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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import doc_cited_paths_check as cpc  # noqa: E402

PATTERN = r"src/[A-Za-z0-9_./-]+\.(?:py|json)\b"


class CitedCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "src").mkdir()
        (self.root / "src" / "exists.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "docs").mkdir()
        self.previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.previous)

    def doc(self, text: str, name: str = "docs/guide.md") -> str:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return name

    def run_main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cpc.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class CheckTests(CitedCase):
    def test_existing_citations_pass(self) -> None:
        code, out, _ = self.run_main("--pattern", PATTERN, self.doc("- `src/exists.py`\n"))
        self.assertEqual(0, code)
        self.assertIn("1 doc(s), 1 citation(s), 0 skipped", out)
        self.assertIn("No missing cited paths found.", out)

    def test_a_missing_citation_is_reported_with_document_and_line(self) -> None:
        code, out, _ = self.run_main("--pattern", PATTERN, self.doc("# Files\n- `src/exists.py`\n- `src/gone.py`\n"))
        self.assertEqual(1, code)
        self.assertIn("- docs/guide.md:3: src/gone.py", out)

    def test_a_path_repeated_on_one_line_counts_once(self) -> None:
        _, out, _ = self.run_main("--pattern", PATTERN, self.doc("`src/gone.py` and `src/gone.py`\n"))
        self.assertIn("1 citation(s)", out)
        self.assertEqual(1, out.count("src/gone.py\n"))

    def test_line_and_heading_skip_terms_apply_by_substring(self) -> None:
        text = ("# Paths\n- `src/a.py` (branch-only)\n## Removed files\n- `src/b.py`\n### Live\n- `src/c.py`\n"
                "- `src/d.py` was undeleted\n")
        code, out, _ = self.run_main("--pattern", PATTERN, self.doc(text))
        self.assertEqual(1, code)
        self.assertIn("4 citation(s), 3 skipped", out)
        self.assertIn("- docs/guide.md:6: src/c.py", out)
        self.assertNotIn("src/a.py\n", out)
        self.assertNotIn("src/b.py\n", out)
        self.assertNotIn("src/d.py\n", out)  # "undeleted" contains "deleted"

    def test_a_hash_line_inside_a_code_fence_still_counts_as_a_heading(self) -> None:
        text = "```\n# removed in the example\n```\n- `src/after.py`\n"
        code, out, _ = self.run_main("--pattern", PATTERN, self.doc(text))
        self.assertEqual(0, code)
        self.assertIn("1 skipped", out)

    def test_the_skip_marker_skips_the_whole_document(self) -> None:
        code, out, _ = self.run_main("--pattern", PATTERN,
                                     self.doc("<!-- cited-paths-check: skip -->\n- `src/gone.py`\n"))
        self.assertEqual((0, True), (code, "1 skipped" in out))
        code, out, _ = self.run_main("--pattern", PATTERN, "--skip-marker", "NO-CHECK",
                                     self.doc("NO-CHECK\n- `src/gone.py`\n"))
        self.assertEqual((0, True), (code, "1 skipped" in out))

    def test_skip_terms_can_be_replaced(self) -> None:
        text = "- `src/a.py` (branch-only)\n"
        self.assertEqual(0, self.run_main("--pattern", PATTERN, self.doc(text))[0])
        self.assertEqual(1, self.run_main("--pattern", PATTERN, "--skip-term", "legacy", self.doc(text))[0])
        self.assertEqual(0, self.run_main("--pattern", PATTERN, "--skip-term", "LEGACY",
                                          self.doc("- `src/a.py` legacy\n"))[0])

    def test_a_pattern_with_capture_groups_reports_the_whole_match(self) -> None:
        code, out, _ = self.run_main("--pattern", r"(src)/([a-z_]+)\.py", self.doc("`src/gone.py`\n"))
        self.assertEqual(1, code)
        self.assertIn("src/gone.py", out)


class RootAndInputTests(CitedCase):
    def test_citations_resolve_against_the_git_root_from_any_directory(self) -> None:
        name = self.doc("- `src/exists.py`\n")
        os.chdir(self.root / "docs")
        code, out, _ = self.run_main("--pattern", PATTERN, str(self.root / name))
        self.assertEqual(0, code, out)

    def test_root_can_be_set_explicitly(self) -> None:
        other = self.root / "other"
        (other / "src").mkdir(parents=True)
        (other / "src" / "only_here.py").write_text("", encoding="utf-8")
        name = self.doc("`src/only_here.py`\n")
        self.assertEqual(1, self.run_main("--pattern", PATTERN, name)[0])
        self.assertEqual(0, self.run_main("--pattern", PATTERN, "--root", str(other), name)[0])

    def test_folders_and_globs_expand_to_markdown_files(self) -> None:
        self.doc("`src/gone.py`\n", "docs/a.md")
        self.doc("`src/exists.py`\n", "docs/sub/b.md")
        for target in ("docs", "docs/*.md"):
            with self.subTest(target=target):
                _, out, _ = self.run_main("--pattern", PATTERN, target)
                self.assertIn("docs/a.md:1: src/gone.py", out)
        self.assertIn("2 doc(s)", self.run_main("--pattern", PATTERN, "docs")[1])

    def test_default_docs_come_from_the_config(self) -> None:
        self.doc("`src/gone.py`\n", "docs/a.md")
        config = self.root / "cited.json"
        config.write_text(json.dumps({"citation_pattern": PATTERN, "default_docs": ["docs/*.md"],
                                      "skip_terms": ["legacy"]}), encoding="utf-8")
        code, out, _ = self.run_main("--config", str(config))
        self.assertEqual(1, code)
        self.assertIn("docs/a.md:1: src/gone.py", out)


class UsageTests(CitedCase):
    def test_usage_errors_exit_two_with_a_reason(self) -> None:
        name = self.doc("x\n")
        cases = {
            "no pattern": ([name], "no citation pattern"),
            "bad pattern": (["--pattern", "(", name], "bad citation pattern"),
            "no docs": (["--pattern", PATTERN], "no documents given"),
            "missing doc": (["--pattern", PATTERN, "docs/nope.md"], "Doc not found: docs/nope.md"),
            "missing glob": (["--pattern", PATTERN, "docs/zzz*.md"], "Doc not found"),
            "bad root": (["--pattern", PATTERN, "--root", "/nonexistent-root-xyz", name], "root is not a directory"),
            "missing config": (["--config", "nope.json"], "cannot read config"),
        }
        for label, (argv, message) in cases.items():
            with self.subTest(case=label):
                code, _, err = self.run_main(*argv)
                self.assertEqual(2, code)
                self.assertIn(message, err)

    def test_bad_config_values_exit_two(self) -> None:
        for payload in ({"default_docs": "x"}, {"skip_terms": [1]}, {"citation_pattern": ""}, []):
            with self.subTest(payload=payload):
                path = self.root / "bad.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                self.assertEqual(2, self.run_main("--config", str(path), "--pattern", PATTERN, "docs")[0])

    def test_an_unreadable_document_exits_two(self) -> None:
        path = self.root / "docs" / "binary.md"
        path.write_bytes(b"\xff\xfe\x00bad")
        code, _, err = self.run_main("--pattern", PATTERN, "docs/binary.md")
        self.assertEqual(2, code)
        self.assertIn("cannot read a document", err)


if __name__ == "__main__":
    unittest.main()
