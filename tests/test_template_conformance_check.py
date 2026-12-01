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
import template_conformance_check as tcc  # noqa: E402

TEMPLATE_HEADINGS = ["Purpose", "When To Use It", "Template", "Guidance"]


def doc(*headings: str) -> str:
    return "# Title\n\n" + "".join(f"## {heading}\n\ntext\n\n" for heading in headings)


CONFIG = {
    "template_dir": "docs/templates",
    "template_filename_regex": r"^[A-Z][A-Za-z0-9]*_Template\.md$",
    "template_filename_message": "expected Name_Template.md in docs/templates/",
    "skip_patterns": ["docs/templates/README.md"],
    "default_scan_paths": ["docs/templates", "docs/*/QUESTIONS.md", "docs/REVIEW.md"],
    "families": [
        {"id": "guide", "template_paths": ["docs/templates/Guide_Template.md"],
         "template_required": TEMPLATE_HEADINGS, "template_optional_tail": ["Examples"]},
        {"id": "questions", "template_paths": ["docs/templates/Questions_Template.md"],
         "template_required": TEMPLATE_HEADINGS,
         "instance": {"mode": "entry_layout", "paths": ["docs/*/QUESTIONS.md"], "preamble": ["Purpose"],
                      "container": ["Open Questions", "Questions"], "entry_patterns": ["^Q-", r"^\d+\)"],
                      "labels": {"layout": "Questions", "entry": "question"}}},
        {"id": "review", "template_paths": ["docs/templates/Review_Template.md"],
         "template_required": TEMPLATE_HEADINGS,
         "instance": {"mode": "ordered_required", "paths": ["docs/REVIEW.md"],
                      "required": ["Purpose", "High Use", "Low Use"]}},
    ],
}


class CheckCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.previous)
        self.write("docs/templates/Guide_Template.md", doc(*TEMPLATE_HEADINGS, "Examples"))
        self.write("docs/templates/Questions_Template.md", doc(*TEMPLATE_HEADINGS))
        self.write("docs/templates/Review_Template.md", doc(*TEMPLATE_HEADINGS))
        self.write("docs/templates/README.md", "# Templates\n")
        self.write("docs/a/QUESTIONS.md", doc("Purpose", "Open Questions"))
        self.write("docs/REVIEW.md", doc("Purpose", "High Use", "Low Use"))
        self.config_path = self.root / "conformance.json"
        self.set_config(CONFIG)

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def set_config(self, payload: dict) -> None:
        self.config_path.write_text(json.dumps(payload), encoding="utf-8")

    def run_main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tcc.main(["--config", str(self.config_path), *argv])
        return code, out.getvalue(), err.getvalue()


class TemplateTests(CheckCase):
    def test_conforming_templates_and_instances_pass_by_default(self) -> None:
        code, out, _ = self.run_main()
        self.assertEqual(0, code)
        self.assertIn("No template-conformance warnings found.", out)
        self.assertIn("Scanned files: 5", out)
        self.assertIn("skipped template helper file: docs/templates/README.md", out)

    def test_missing_heading_and_order_drift_are_reported(self) -> None:
        self.write("docs/templates/Guide_Template.md", doc("Purpose", "Template", "When To Use It"))
        code, out, _ = self.run_main("--templates-only")
        self.assertEqual(1, code)
        self.assertIn("missing heading: ## Guidance", out)
        self.assertIn("heading order drift: expected ## Purpose -> When To Use It -> Template -> Guidance", out)

    def test_optional_tail_must_come_after_the_required_sections(self) -> None:
        self.write("docs/templates/Guide_Template.md", doc("Purpose", "Examples", "When To Use It", "Template", "Guidance"))
        _, out, _ = self.run_main("--templates-only")
        self.assertIn("## Examples should appear after the standard template sections", out)

    def test_filename_rule_applies_only_inside_the_template_directory(self) -> None:
        self.write("docs/templates/bad-name.md", doc(*TEMPLATE_HEADINGS))
        _, out, _ = self.run_main("docs/templates/bad-name.md")
        self.assertIn("unknown file family: docs/templates/bad-name.md", out)
        self.write("docs/templates/Guide_Template.md", doc(*TEMPLATE_HEADINGS))
        config = json.loads(self.config_path.read_text())
        config["families"][0]["template_paths"] = ["docs/templates/bad-name.md"]
        self.set_config(config)
        code, out, _ = self.run_main("docs/templates/bad-name.md")
        self.assertEqual(1, code)
        self.assertIn("template filename drift: expected Name_Template.md in docs/templates/", out)

    def test_unknown_files_are_informational_and_strict_makes_them_warnings(self) -> None:
        self.write("docs/notes/NOTES.md", "# Notes\n")
        code, out, _ = self.run_main("docs/notes/NOTES.md")
        self.assertEqual((0, True), (code, "unknown file family: docs/notes/NOTES.md" in out))
        code, out, _ = self.run_main("--strict", "docs/notes/NOTES.md")
        self.assertEqual(1, code)
        self.assertIn("- unknown file family", out)
        self.assertIn("strict", out)


class InstanceTests(CheckCase):
    def test_ordered_required_instances_report_missing_and_misordered_headings(self) -> None:
        self.write("docs/REVIEW.md", doc("Purpose", "Low Use"))
        _, out, _ = self.run_main("docs/REVIEW.md")
        self.assertIn("missing heading: ## High Use", out)
        self.write("docs/REVIEW.md", doc("High Use", "Purpose", "Low Use"))
        _, out, _ = self.run_main("docs/REVIEW.md")
        self.assertIn("heading order drift: expected ## Purpose -> High Use -> Low Use", out)

    def test_entry_layout_accepts_a_container_or_direct_entries(self) -> None:
        for headings in (("Purpose", "Questions"), ("Purpose", "Q-1 First", "Q-2 Second"), ("Purpose", "1) First")):
            with self.subTest(headings=headings):
                self.write("docs/a/QUESTIONS.md", doc(*headings))
                self.assertEqual(0, self.run_main("docs/a/QUESTIONS.md")[0])

    def test_entry_layout_problems_use_the_configured_labels(self) -> None:
        self.write("docs/a/QUESTIONS.md", doc("Purpose", "Custom Section"))
        _, out, _ = self.run_main("docs/a/QUESTIONS.md")
        self.assertIn("no recognized Questions heading layout found; expected a container heading or direct "
                      "question headings", out)
        self.write("docs/a/QUESTIONS.md", doc("Purpose", "Questions", "Open Questions"))
        _, out, _ = self.run_main("docs/a/QUESTIONS.md")
        self.assertIn("multiple Questions container headings found; expected one top-level question container", out)

    def test_each_late_preamble_heading_is_named(self) -> None:
        config = json.loads(self.config_path.read_text())
        config["families"][1]["instance"]["preamble"] = ["Purpose", "Scope"]
        self.set_config(config)
        self.write("docs/a/QUESTIONS.md", doc("Q-1 First", "Purpose", "Scope"))
        _, out, _ = self.run_main("docs/a/QUESTIONS.md")
        self.assertIn("## Purpose should appear before question headings", out)
        self.assertIn("## Scope should appear before question headings", out)

    def test_default_labels_are_generic(self) -> None:
        config = json.loads(self.config_path.read_text())
        del config["families"][1]["instance"]["labels"]
        self.set_config(config)
        self.write("docs/a/QUESTIONS.md", doc("Purpose", "Other"))
        _, out, _ = self.run_main("docs/a/QUESTIONS.md")
        self.assertIn("no recognized entry heading layout found; expected a container heading or direct entry headings", out)


class ScopeAndOutputTests(CheckCase):
    def test_scope_flags_family_filter_and_unknown_family(self) -> None:
        _, out, _ = self.run_main("--templates-only")
        self.assertIn("Scanned files: 3", out)
        self.assertIn("templates only", out)
        _, out, _ = self.run_main("--instances-only")
        self.assertIn("Scanned files: 2", out)
        _, out, _ = self.run_main("--family", "review")
        self.assertIn("Scanned files: 2", out)
        self.assertIn("families=review", out)
        code, _, err = self.run_main("--family", "nope")
        self.assertEqual(2, code)
        self.assertIn("Unknown family: nope", err)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            tcc.main(["--config", str(self.config_path), "--templates-only", "--instances-only"])

    def test_unmatched_inputs_are_informational_and_strict_warnings(self) -> None:
        code, out, _ = self.run_main("docs/missing/*.md")
        self.assertEqual((0, True), (code, "no matches for input: docs/missing/*.md" in out))
        code, out, _ = self.run_main("--strict", "docs/missing/*.md")
        self.assertEqual(1, code)
        self.assertIn("(input) docs/missing/*.md", out)

    def test_markdown_report_has_summary_and_grouped_warnings(self) -> None:
        self.write("docs/REVIEW.md", doc("Purpose"))
        report = self.root / "out" / "report.md"
        code, _, _ = self.run_main("--report-md", str(report), "--report-title", "Nightly", "docs/REVIEW.md")
        self.assertEqual(1, code)
        text = report.read_text(encoding="utf-8")
        for part in ("# Nightly", "| Metric | Value |", "- Warning count: `2`", "### `docs/REVIEW.md`",
                     "- missing heading: ## High Use"):
            self.assertIn(part, text)
        clean = self.root / "clean.md"
        self.write("docs/REVIEW.md", doc("Purpose", "High Use", "Low Use"))
        self.run_main("--report-md", str(clean), "docs/REVIEW.md")
        self.assertIn("No template-conformance warnings found.", clean.read_text(encoding="utf-8"))

    def test_bad_configs_and_missing_paths_exit_two(self) -> None:
        bad = {
            "nofamilies": {},
            "badmode": {"families": [{"id": "a", "template_required": ["A"], "instance": {"mode": "weird"}}]},
            "noreq": {"families": [{"id": "a"}]},
            "dupes": {"families": [CONFIG["families"][0], CONFIG["families"][0]]},
            "badregex": dict(CONFIG, template_filename_regex="("),
            "badpattern": {"families": [{"id": "a", "template_required": ["A"],
                                         "instance": {"mode": "entry_layout", "container": ["X"], "entry_patterns": ["("]}}]},
            "nocontent": {"families": [{"id": "a", "template_required": ["A"], "instance": {"mode": "entry_layout"}}]},
        }
        for name, payload in bad.items():
            with self.subTest(case=name):
                self.set_config(payload)
                code, _, err = self.run_main("docs")
                self.assertEqual(2, code)
                self.assertIn("template-conformance-check:", err)
        code, _, err = self.run_main()
        self.assertEqual(2, code)
        self.set_config({**CONFIG, "default_scan_paths": []})
        code, _, err = self.run_main()
        self.assertEqual(2, code)
        self.assertIn("default_scan_paths", err)

    def test_unwritable_report_path_exits_two(self) -> None:
        blocker = self.root / "blocker"
        blocker.write_text("file", encoding="utf-8")
        code, _, err = self.run_main("--report-md", str(blocker / "report.md"), "docs/REVIEW.md")
        self.assertEqual(2, code)
        self.assertIn("Failed to write markdown report", err)


if __name__ == "__main__":
    unittest.main()
