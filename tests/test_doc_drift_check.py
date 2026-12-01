from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import doc_drift_check as ddc  # noqa: E402

CONTRACT = {
    "schema_version": 1,
    "project": {"id": "demo", "name": "Demo", "repository_root": ".."},
    "sources": {key: [] for key in ("orientation", "architecture", "ownership", "current_state", "active_work",
                                    "open_questions", "build_and_test", "constraints")},
    "ownership_rules": [
        {"owner": "widgets", "path_prefixes": ["src/widgets", "tests/widgets"], "contains": ["widget"], "sources": []},
        {"owner": "gadgets", "path_prefixes": ["src/gadgets"], "contains": ["gadget"], "sources": []},
    ],
    "search": {"code_roots": ["src"], "documentation_roots": ["docs"], "exclude": ["vendor"]},
    "actions": {"build": [], "test": [], "validate": []},
    "boundaries": {"private_paths": [], "generated_paths": [], "prohibited_paths": []},
    "adapters": {name: {"enabled": False, "skills": []} for name in ("codex", "claude", "gemini", "jetbrains", "shell")},
}

OWNER_DOCS = "docs/systems/{owner}"
DRIFT = {
    "categories": [
        {"name": "docs", "path_prefixes": ["docs"]},
        {"name": "tooling", "path_prefixes": ["tools"]},
        {"name": "tests", "path_prefixes": ["tests"], "contains": ["/tests/"]},
        {"name": "editor", "contains": ["/editor/"]},
        {"name": "runtime", "path_prefixes": ["src", "vendor"]},
    ],
    "code_categories": ["runtime", "editor", "tests"],
    "owner_docs": {"root": "docs/systems", "exclude": ["common"]},
    "doc_kinds": {"PLAN.md": "plan", "CHANGELOG.md": "changelog"},
    "list_categories": ["tooling"],
    "owner_rules": [
        {"id": "no-owner-docs", "when": {"docs_touched": False},
         "warn": "{owner} {categories} changed but {owner} docs did not",
         "recommend": ["{owner}: start with {owner}/PLAN.md and {owner}/CHANGELOG.md"]},
        {"id": "no-owner-docs-overview", "when": {"docs_touched": False, "code_categories_any": ["runtime", "editor"]},
         "recommend": ["{owner}: review {owner}/OVERVIEW_NOW.md for current-state changes"]},
        {"id": "plan", "when": {"docs_touched": True, "missing_doc_kind": "plan"},
         "warn": "{owner} docs changed, but {owner}/PLAN.md was not touched",
         "recommend": ["{owner}: update docs/systems/{owner}/PLAN.md"]},
        {"id": "changelog", "when": {"docs_touched": True, "code_categories_any": ["runtime", "editor"],
                                     "missing_doc_kind": "changelog"},
         "warn": "{owner} runtime/editor changed, but {owner}/CHANGELOG.md was not touched",
         "recommend": ["{owner}: update docs/systems/{owner}/CHANGELOG.md"]},
        {"id": "overview", "when": {"docs_touched": True, "code_categories_any": ["runtime", "editor"],
                                    "untouched_if_exists": "docs/systems/{owner}/OVERVIEW_NOW.md"},
         "recommend": ["{owner}: review {path} if the snapshot changed"]},
        {"id": "tests-only", "when": {"docs_touched": True, "categories_exactly": ["tests"], "missing_doc_kind": "plan"},
         "recommend": ["{owner}: record test-only follow-up in PLAN.md"]},
    ],
    "global_rules": [
        {"id": "tooling-docs", "when": {"category_changed": "tooling", "none_touched": ["docs/tooling-guides/*"]},
         "warn": "Tooling changed, but tooling docs were not touched",
         "recommend": ["Tooling: review docs/tooling-guides/"]},
    ],
}


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)


class DriftCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.email", "t@example.com")
        git(self.root, "config", "user.name", "T")
        self.write("README.md", "base\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        self.config_dir = self.root / ".kit"
        self.config_dir.mkdir()
        self.set_contract(CONTRACT)
        self.set_drift(DRIFT)
        self.previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.previous)

    def write(self, path: str, text: str = "x\n", stage: bool = False) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        if stage:
            git(self.root, "add", path)

    def stage(self, *paths: str) -> None:
        for path in paths:
            self.write(path, f"change {path}\n", stage=True)

    def set_contract(self, payload: dict) -> None:
        (self.config_dir / "project.contract.json").write_text(json.dumps(payload), encoding="utf-8")

    def set_drift(self, payload: dict) -> None:
        (self.config_dir / "drift.json").write_text(json.dumps(payload), encoding="utf-8")

    def run_main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ddc.main(["--project", str(self.config_dir / "project.contract.json"),
                             "--config", str(self.config_dir / "drift.json"), *argv])
        return code, out.getvalue(), err.getvalue()


class OwnerRuleTests(DriftCase):
    def test_no_changes_is_clean(self) -> None:
        code, out, _ = self.run_main()
        self.assertEqual((0, "No staged files found.\n"), (code, out))

    def test_code_without_owner_docs_warns_and_recommends_in_order(self) -> None:
        self.stage("src/widgets/core.py")
        code, out, _ = self.run_main()
        self.assertEqual(1, code)
        self.assertIn("- widgets: code=1 (runtime); docs=none", out)
        self.assertIn("- widgets runtime changed but widgets docs did not", out)
        self.assertLess(out.index("widgets: start with widgets/PLAN.md and widgets/CHANGELOG.md"),
                        out.index("widgets: review widgets/OVERVIEW_NOW.md"))

    def test_docs_without_the_plan_warn(self) -> None:
        self.stage("src/widgets/core.py", "docs/systems/widgets/CHANGELOG.md")
        _, out, _ = self.run_main()
        self.assertIn("widgets docs changed, but widgets/PLAN.md was not touched", out)
        self.assertNotIn("CHANGELOG.md was not touched", out)

    def test_docs_without_the_changelog_warn_for_runtime_changes(self) -> None:
        self.stage("src/widgets/core.py", "docs/systems/widgets/PLAN.md")
        _, out, _ = self.run_main()
        self.assertIn("widgets runtime/editor changed, but widgets/CHANGELOG.md was not touched", out)
        self.assertNotIn("PLAN.md was not touched", out)

    def test_complete_updates_pass_even_when_a_review_recommendation_applies(self) -> None:
        self.write("docs/systems/widgets/OVERVIEW_NOW.md", "o\n", stage=True)
        git(self.root, "commit", "-qm", "overview")
        self.stage("src/widgets/core.py", "docs/systems/widgets/PLAN.md", "docs/systems/widgets/CHANGELOG.md")
        code, out, _ = self.run_main()
        self.assertEqual((0, True), (code, "No likely doc drift found." in out))
        self.assertNotIn("Recommendations:", out)

    def test_existing_overview_is_recommended_only_when_untouched(self) -> None:
        self.write("docs/systems/widgets/OVERVIEW_NOW.md", "o\n", stage=True)
        git(self.root, "commit", "-qm", "overview")
        self.stage("src/widgets/core.py", "docs/systems/widgets/CHANGELOG.md")
        _, out, _ = self.run_main()
        self.assertIn(f"widgets: review docs/systems/widgets/OVERVIEW_NOW.md if the snapshot changed", out)
        self.stage("docs/systems/widgets/OVERVIEW_NOW.md")
        _, out, _ = self.run_main()
        self.assertNotIn("if the snapshot changed", out)

    def test_tests_only_changes_get_the_plan_recommendation(self) -> None:
        self.stage("tests/widgets/test_core.py", "docs/systems/widgets/CHANGELOG.md")
        _, out, _ = self.run_main()
        self.assertIn("widgets: record test-only follow-up in PLAN.md", out)
        self.assertNotIn("runtime/editor changed", out)

    def test_docs_only_changes_for_an_owner_are_not_checked(self) -> None:
        self.stage("docs/systems/widgets/NOTES.md")
        code, out, _ = self.run_main()
        self.assertEqual((0, True), (code, "No likely doc drift found." in out))
        self.assertNotIn("Touched systems:", out)

    def test_owners_are_checked_independently_and_sorted(self) -> None:
        self.stage("src/widgets/a.py", "src/gadgets/b.py", "docs/systems/gadgets/PLAN.md", "docs/systems/gadgets/CHANGELOG.md")
        _, out, _ = self.run_main()
        self.assertIn("widgets runtime changed but widgets docs did not", out)
        self.assertNotIn("gadgets runtime changed", out)
        self.assertLess(out.index("- gadgets: code=1"), out.index("- widgets: code=1"))

    def test_stop_ends_the_rules_for_that_owner(self) -> None:
        drift = copy.deepcopy(DRIFT)
        drift["owner_rules"][0]["stop"] = True
        self.set_drift(drift)
        self.stage("src/widgets/core.py")
        _, out, _ = self.run_main()
        self.assertIn("widgets runtime changed but widgets docs did not", out)
        self.assertNotIn("OVERVIEW_NOW", out)

    def test_files_directly_under_the_docs_root_and_excluded_folders_belong_to_no_owner(self) -> None:
        self.stage("src/widgets/core.py", "docs/systems/PLAN.md", "docs/systems/common/PLAN.md")
        _, out, _ = self.run_main()
        self.assertIn("widgets runtime changed but widgets docs did not", out)


class GlobalAndPathTests(DriftCase):
    def test_tooling_changes_need_tooling_docs(self) -> None:
        self.stage("tools/run.py")
        code, out, _ = self.run_main()
        self.assertEqual(1, code)
        self.assertIn("Touched tooling:\n- tools/run.py", out)
        self.assertIn("- Tooling changed, but tooling docs were not touched", out)
        self.assertIn("- Tooling: review docs/tooling-guides/", out)
        self.stage("docs/tooling-guides/runbook.md")
        self.assertEqual(0, self.run_main()[0])

    def test_unmapped_code_paths_are_listed_with_a_default_recommendation(self) -> None:
        self.stage("src/other/thing.py")
        code, out, _ = self.run_main()
        self.assertEqual(1, code)
        self.assertIn("Could not infer an owner for some changed code paths", out)
        self.assertIn("Unmapped paths:\n- src/other/thing.py", out)
        self.assertIn("add or correct an ownership rule in the project contract", out)

    def test_ambiguous_paths_get_their_own_section_and_are_not_attributed(self) -> None:
        self.stage("src/widget_gadget.py")
        code, out, _ = self.run_main()
        self.assertEqual(1, code)
        self.assertIn("Ambiguous paths:\n- src/widget_gadget.py: gadgets, widgets", out)
        self.assertNotIn("Touched systems:", out)
        self.assertNotIn("Unmapped paths:", out)

    def test_paths_the_contract_excludes_are_neither_mapped_nor_unmapped(self) -> None:
        self.stage("vendor/lib.py")
        code, out, _ = self.run_main()
        self.assertEqual((0, True), (code, "No likely doc drift found." in out))

    def test_unmapped_and_ambiguous_messages_are_configurable(self) -> None:
        drift = dict(DRIFT, unmapped={"warn": "Nobody owns this", "recommend": ["Ask around"]},
                     ambiguous={"warn": "Too many owners"})
        self.set_drift(drift)
        self.stage("src/other/thing.py", "src/widget_gadget.py")
        _, out, _ = self.run_main()
        self.assertIn("- Nobody owns this", out)
        self.assertIn("- Ask around", out)
        self.assertIn("- Too many owners", out)

    def test_recommendations_are_deduplicated_in_first_seen_order(self) -> None:
        drift = copy.deepcopy(DRIFT)
        drift["global_rules"] = [{"id": "a", "when": {"category_changed": "tooling"}, "warn": "A",
                                  "recommend": ["same", "first"]},
                                 {"id": "b", "when": {"category_changed": "tooling"}, "warn": "B",
                                  "recommend": ["same", "second"]}]
        self.set_drift(drift)
        self.stage("tools/run.py")
        _, out, _ = self.run_main()
        self.assertEqual(1, out.count("- same\n"))
        self.assertLess(out.index("- first"), out.index("- second"))


class OwnerNamingTests(DriftCase):
    """Contract owner ids and doc folder names are joined by name; the join rule is explicit."""

    def test_names_must_match_exactly_by_default(self) -> None:
        self.stage("src/widgets/core.py", "docs/systems/Widgets/PLAN.md", "docs/systems/Widgets/CHANGELOG.md")
        code, out, _ = self.run_main()
        self.assertEqual(1, code)
        self.assertIn("widgets runtime changed but widgets docs did not", out)

    def test_case_insensitive_matching_joins_them(self) -> None:
        drift = copy.deepcopy(DRIFT)
        drift["owner_docs"]["case_insensitive"] = True
        self.set_drift(drift)
        self.stage("src/widgets/core.py", "docs/systems/Widgets/PLAN.md", "docs/systems/Widgets/CHANGELOG.md")
        code, out, _ = self.run_main()
        self.assertEqual((0, True), (code, "No likely doc drift found." in out))
        self.assertIn("- widgets: code=1 (runtime); docs=CHANGELOG.md, PLAN.md", out)


class ScopeAndRepositoryTests(DriftCase):
    def test_staged_is_the_default_and_worktree_adds_unstaged_changes(self) -> None:
        self.stage("src/widgets/core.py")
        git(self.root, "commit", "-qm", "code")
        self.write("src/widgets/core.py", "edited\n")  # unstaged
        self.assertEqual("No staged files found.\n", self.run_main()[1])
        self.assertEqual("No staged files found.\n", self.run_main("--staged-only")[1])
        code, out, _ = self.run_main("--worktree")
        self.assertEqual(1, code)
        self.assertIn("Doc drift check (worktree)", out)

    def test_base_compares_committed_changes_and_reports_the_mode(self) -> None:
        git(self.root, "checkout", "-qb", "topic")
        self.stage("src/widgets/core.py")
        git(self.root, "commit", "-qm", "code")
        code, out, _ = self.run_main("--base", "main")
        self.assertEqual(1, code)
        self.assertIn("Doc drift check (base compare main...HEAD)", out)
        self.assertEqual("No changed files found for topic...HEAD.\n", self.run_main("--base", "topic")[1])

    def test_a_missing_base_ref_or_a_non_repository_exits_two(self) -> None:
        code, _, err = self.run_main("--base", "no-such-ref")
        self.assertEqual(2, code)
        self.assertIn("Base ref does not exist: no-such-ref", err)
        with tempfile.TemporaryDirectory() as elsewhere:  # not inside any Git repository
            contract = copy.deepcopy(CONTRACT)
            contract["project"]["repository_root"] = "."
            (Path(elsewhere) / "project.contract.json").write_text(json.dumps(contract), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ddc.main(["--project", str(Path(elsewhere) / "project.contract.json"),
                                 "--config", str(self.config_dir / "drift.json")])
        self.assertEqual(2, code)
        self.assertIn("doc-drift-check:", err.getvalue())

    def test_deleted_files_do_not_count(self) -> None:
        self.stage("src/widgets/core.py")
        git(self.root, "commit", "-qm", "code")
        git(self.root, "rm", "-q", "src/widgets/core.py")
        code, out, _ = self.run_main()
        self.assertEqual((0, "No staged files found.\n"), (code, out))

    def test_it_works_from_any_directory_using_the_contracts_repository_root(self) -> None:
        self.stage("src/widgets/core.py")
        os.chdir(self.root / "src")
        code, out, _ = self.run_main()
        self.assertEqual(1, code)
        self.assertIn("widgets runtime changed but widgets docs did not", out)
        (self.root / "docs" / "systems" / "widgets").mkdir(parents=True, exist_ok=True)
        (self.root / "docs" / "systems" / "widgets" / "OVERVIEW_NOW.md").write_text("o\n", encoding="utf-8")
        self.stage("docs/systems/widgets/PLAN.md")  # a warning remains (no changelog), so the review hint prints
        _, out, _ = self.run_main()
        self.assertIn("review docs/systems/widgets/OVERVIEW_NOW.md", out)  # existence resolved against the root


class ConfigAndContractErrorTests(DriftCase):
    def test_an_invalid_contract_exits_two_with_its_errors(self) -> None:
        bad = copy.deepcopy(CONTRACT)
        del bad["ownership_rules"]
        self.set_contract(bad)
        code, _, err = self.run_main()
        self.assertEqual(2, code)
        self.assertIn("project contract is invalid", err)
        self.assertIn("ownership_rules", err)

    def test_missing_files_exit_two(self) -> None:
        for flag, target in (("--project", "nope.json"), ("--config", "nope.json")):
            argv = ["--project", str(self.config_dir / "project.contract.json"), "--config", str(self.config_dir / "drift.json")]
            argv[argv.index(flag) + 1] = str(self.root / target)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(2, ddc.main(argv))

    def test_bad_drift_configs_exit_two_with_a_reason(self) -> None:
        def mutate(change):
            payload = copy.deepcopy(DRIFT)
            change(payload)
            return payload
        cases = {
            "no categories": mutate(lambda p: p.pop("categories")),
            "no code categories": mutate(lambda p: p.pop("code_categories")),
            "unknown code category": mutate(lambda p: p.update(code_categories=["nope"])),
            "unknown docs category": mutate(lambda p: p.update(docs_category="nope")),
            "no owner docs root": mutate(lambda p: p.pop("owner_docs")),
            "unknown condition": mutate(lambda p: p["owner_rules"][0]["when"].update(bogus=1)),
            "empty when": mutate(lambda p: p["owner_rules"][0].update(when={})),
            "no message": mutate(lambda p: p["owner_rules"][1].update(recommend=[])),
            "duplicate ids": mutate(lambda p: p["owner_rules"][1].update(id="no-owner-docs")),
            "bad docs_touched": mutate(lambda p: p["owner_rules"][0]["when"].update(docs_touched="yes")),
            "bad doc_kinds": mutate(lambda p: p.update(doc_kinds={"PLAN.md": 1})),
        }
        for name, payload in cases.items():
            with self.subTest(case=name):
                self.set_drift(payload)
                self.stage("src/widgets/core.py")
                code, _, err = self.run_main()
                self.assertEqual(2, code)
                self.assertIn("doc-drift-check:", err)

    def test_an_unknown_message_placeholder_exits_two(self) -> None:
        drift = copy.deepcopy(DRIFT)
        drift["owner_rules"][0]["warn"] = "{ownre} changed"
        self.set_drift(drift)
        self.stage("src/widgets/core.py")
        code, _, err = self.run_main()
        self.assertEqual(2, code)
        self.assertIn("unknown placeholder", err)


if __name__ == "__main__":
    unittest.main()
