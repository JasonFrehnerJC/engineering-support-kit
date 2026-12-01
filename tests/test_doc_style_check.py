from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import doc_style_check as dsc  # noqa: E402

FIXTURES = {
    "valid": "# Plan\n\n## Status Legend\n\n- `🟡` Active\n- `⚪` Not started\n\n## Current Work\n\n"
             "- [ ] **🟡 Active task**\n- [x] **✅ Completed task**\n",
    "mixed": "# Plan\n\n## Current Work\n\n- [ ] Checkbox task\n- 🟡 Emoji task\n",
    "invalid": "# Plan\n\n## Current Work\n\n- [~] Ambiguous task\n- 🚧 In progress\n",
    "duplicate": "# Plan\n\n## Backlog\n\n- [ ] First task\n\n## Backlog\n\n- [ ] Second task\n",
    "fenced": "# Plan\n\n## Backlog\n\n```\n## Backlog\n```\n",
    "notes": "# Notes\n\n## Backlog\n",
}


class StyleCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name, text in FIXTURES.items():
            folder = self.root / "plans" / name
            folder.mkdir(parents=True)
            (folder / ("Notes.md" if name == "notes" else "Plan.md")).write_text(text, encoding="utf-8")
        self.previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.previous)

    def config(self, **overrides) -> str:
        payload = {"families": [{"id": "plan", "paths": ["plans/*/Plan.md"]}],
                   "disallowed_markers": ["🚧", "❌"], **overrides}
        path = self.root / "style.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def run_main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dsc.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class CheckTests(StyleCase):
    def test_a_valid_document_has_no_warnings(self) -> None:
        code, out, _ = self.run_main("--config", self.config(), "plans/valid/Plan.md")
        self.assertEqual(0, code)
        self.assertIn("No documentation-style warnings found.", out)

    def test_mixed_marker_styles_warn_but_exit_zero(self) -> None:
        code, out, _ = self.run_main("--config", self.config(), "plans/mixed/Plan.md")
        self.assertEqual(0, code)
        self.assertIn("[mixed-status-marker-styles]", out)
        self.assertIn("checkbox at line 5, emoji at line 6", out)

    def test_duplicate_section_heading_warns_with_every_line(self) -> None:
        _, out, _ = self.run_main("--config", self.config(), "plans/duplicate/Plan.md")
        self.assertIn("[duplicate-section-heading]", out)
        self.assertIn("lines 3, 7", out)

    def test_headings_inside_code_fences_are_ignored(self) -> None:
        _, out, _ = self.run_main("--config", self.config(), "plans/fenced/Plan.md")
        self.assertNotIn("duplicate-section-heading", out)

    def test_malformed_checkboxes_and_listed_markers_are_flagged(self) -> None:
        _, out, _ = self.run_main("--config", self.config(), "plans/invalid/Plan.md")
        self.assertEqual(2, out.count("[status-marker-format]"))
        self.assertIn("'[~]'", out)
        self.assertIn("'🚧'", out)

    def test_without_a_marker_list_only_malformed_checkboxes_are_flagged(self) -> None:
        _, out, _ = self.run_main("--config", self.config(disallowed_markers=[]), "plans/invalid/Plan.md")
        self.assertEqual(1, out.count("[status-marker-format]"))

    def test_the_emoji_vocabulary_is_configurable(self) -> None:
        text = "# P\n\n- [ ] 🧪 Experiment\n- [x] ✅ Done\n"
        (self.root / "plans" / "custom").mkdir()
        (self.root / "plans" / "custom" / "Plan.md").write_text(text, encoding="utf-8")
        _, default_out, _ = self.run_main("--config", self.config(), "plans/custom/Plan.md")
        _, custom_out, _ = self.run_main("--config", self.config(status_emojis="✅🧪"), "plans/custom/Plan.md")
        self.assertIn("mixed-status-marker-styles", default_out)
        self.assertNotIn("mixed-status-marker-styles", custom_out)

    def test_rule_option_runs_only_the_named_check(self) -> None:
        _, out, _ = self.run_main("--config", self.config(), "--rule", "duplicate-section-heading",
                                  "plans/mixed/Plan.md", "plans/duplicate/Plan.md")
        self.assertIn("duplicate-section-heading", out)
        self.assertNotIn("mixed-status-marker-styles", out)


class ScopeTests(StyleCase):
    def test_files_outside_every_family_are_informational(self) -> None:
        code, out, _ = self.run_main("--config", self.config(), "plans/notes/Notes.md")
        self.assertEqual(0, code)
        self.assertIn("unknown family, skipped", out)
        self.assertIn("Matched files: 0", out)

    def test_folder_and_glob_inputs_expand_to_matching_files(self) -> None:
        for target in ("plans", "plans/*/Plan.md"):
            with self.subTest(target=target):
                _, out, _ = self.run_main("--config", self.config(), target)
                self.assertIn("Matched files: 5", out)

    def test_missing_input_is_informational(self) -> None:
        _, out, _ = self.run_main("--config", self.config(), "plans/nope/Plan.md")
        self.assertIn("missing input: plans/nope/Plan.md", out)

    def test_family_filter_and_unknown_family(self) -> None:
        config = self.config(families=[{"id": "plan", "paths": ["plans/*/Plan.md"]},
                                       {"id": "notes", "paths": ["plans/*/Notes.md"], "rules": ["duplicate-section-heading"]}])
        _, out, _ = self.run_main("--config", config, "--family", "notes", "plans")
        self.assertIn("Matched files: 1", out)
        code, _, err = self.run_main("--config", config, "--family", "missing", "plans")
        self.assertEqual(2, code)
        self.assertIn("Unknown family: missing", err)

    def test_default_scan_paths_apply_when_no_paths_are_given(self) -> None:
        _, out, _ = self.run_main("--config", self.config(default_scan_paths=["plans/valid/Plan.md"]))
        self.assertIn("Matched files: 1", out)
        code, _, err = self.run_main("--config", self.config())
        self.assertEqual(2, code)
        self.assertIn("default_scan_paths", err)

    def test_without_a_config_every_file_is_checked_with_every_rule(self) -> None:
        _, out, _ = self.run_main("plans/duplicate/Plan.md", "plans/notes/Notes.md")
        self.assertIn("Matched files: 2", out)
        self.assertIn("[duplicate-section-heading]", out)


class OutputTests(StyleCase):
    def test_report_has_summary_rule_counts_and_grouped_warnings(self) -> None:
        report = self.root / "out" / "style.md"
        code, out, _ = self.run_main("--config", self.config(), "--report-md", str(report), "--report-title", "Plans",
                                     "plans/mixed/Plan.md")
        self.assertEqual(0, code)
        text = report.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Plans\n"))
        for part in ("## Summary", "## Rule Counts", "`mixed-status-marker-styles`", "plans/mixed/Plan.md",
                     "**Fixability:** manual-review."):
            self.assertIn(part, text)
        self.assertIn(f"Markdown report: {report}", out)

    def test_fail_on_warnings_changes_the_exit_code_only_when_warnings_exist(self) -> None:
        self.assertEqual(1, self.run_main("--config", self.config(), "--fail-on-warnings", "plans/mixed/Plan.md")[0])
        self.assertEqual(0, self.run_main("--config", self.config(), "--fail-on-warnings", "plans/valid/Plan.md")[0])

    def test_bad_configs_exit_two_with_a_reason(self) -> None:
        bad = {"nofamilies": {}, "badrule": {"families": [{"id": "a", "paths": ["*"], "rules": ["nope"]}]},
               "dupes": {"families": [{"id": "a", "paths": ["*"]}, {"id": "a", "paths": ["*"]}]},
               "nopaths": {"families": [{"id": "a"}]}}
        for name, payload in bad.items():
            with self.subTest(case=name):
                path = self.root / f"{name}.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                code, _, err = self.run_main("--config", str(path), "plans")
                self.assertEqual(2, code)
                self.assertIn("doc-style-check:", err)
        code, _, err = self.run_main("--config", str(self.root / "missing.json"), "plans")
        self.assertEqual(2, code)


if __name__ == "__main__":
    unittest.main()
