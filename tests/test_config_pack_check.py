from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import config_pack_check as cpc  # noqa: E402

TEMPLATES = ROOT / "templates" / "consumer-config"


def run(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, cwd=cwd, check=False)


class PackCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pack = Path(self.tmp.name) / "pack"
        shutil.copytree(TEMPLATES, self.pack)

    def manifest(self) -> dict:
        return json.loads((self.pack / cpc.MANIFEST_NAME).read_text())

    def write_manifest(self, payload: dict) -> None:
        (self.pack / cpc.MANIFEST_NAME).write_text(json.dumps(payload))

    def problems(self) -> list[str]:
        return cpc.check_pack(self.pack)


class ShippedTemplates(PackCase):
    def test_templates_are_a_complete_pack(self) -> None:
        self.assertEqual(self.problems(), [])

    def test_cli_exit_codes(self) -> None:
        self.assertEqual(run(str(ROOT / "scripts" / "config_pack_check.py"), "--pack", str(self.pack)).returncode, 0)
        self.assertEqual(run(str(ROOT / "scripts" / "config_pack_check.py"), "--pack", str(self.pack / "nope")).returncode, 2)
        (self.pack / "git" / "branch-names.json").unlink()
        result = run(str(ROOT / "scripts" / "config_pack_check.py"), "--pack", str(self.pack))
        self.assertEqual(result.returncode, 1)
        self.assertIn("git/branch-names.json: file is missing", result.stdout)

    def test_templates_load_in_their_tools(self) -> None:
        docs = self.pack / "docs"
        (docs / "systems" / "alpha").mkdir(parents=True)
        plan = docs / "systems" / "alpha" / "PLAN.md"
        plan.write_text("# Plan\n\n## Work\n\n- [ ] Task\n")
        scripts = ROOT / "scripts"
        style = run(str(scripts / "doc_style_check.py"), "--config", str(docs / "style.json"), str(plan))
        self.assertEqual(style.returncode, 0, style.stderr)
        cited = run(str(scripts / "doc_cited_paths_check.py"), "--config", str(docs / "cited-paths.json"), str(plan))
        self.assertIn(cited.returncode, (0, 1), cited.stderr)
        self.assertNotEqual(cited.returncode, 2, cited.stderr)
        branch = run(str(scripts / "branch_name_check.py"), "--config", str(self.pack / "git" / "branch-names.json"), "feature/x")
        self.assertEqual(branch.returncode, 0, branch.stderr)
        rollup = run(str(scripts / "markdown_rollup.py"), "--config", str(docs / "rollups" / "rollup.json"), "--check")
        self.assertNotIn("invalid", rollup.stderr.lower())


class Failures(PackCase):
    def test_unlisted_json_is_reported(self) -> None:
        (self.pack / "extra.json").write_text("{}")
        self.assertIn("extra.json: JSON file is not listed in pack.manifest.json", self.problems())

    def test_unknown_kind(self) -> None:
        manifest = self.manifest()
        manifest["files"][0]["kind"] = "mystery"
        self.write_manifest(manifest)
        self.assertTrue(any("unknown kind `mystery`" in p for p in self.problems()))

    def test_entry_needs_parity_and_restores(self) -> None:
        manifest = self.manifest()
        manifest["files"][0]["parity"] = ""
        del manifest["files"][0]["restores"]
        self.write_manifest(manifest)
        problems = self.problems()
        self.assertTrue(any("`parity` must say" in p for p in problems))
        self.assertTrue(any("`restores` must say" in p for p in problems))

    def test_path_cannot_escape_pack(self) -> None:
        manifest = self.manifest()
        manifest["files"][0]["path"] = "../outside.json"
        self.write_manifest(manifest)
        self.assertTrue(any("inside the pack" in p for p in self.problems()))

    def test_bad_regex_and_unknown_code_category(self) -> None:
        buckets = self.pack / "git" / "diff-buckets.json"
        buckets.write_text(json.dumps({"default": "source", "buckets": [{"name": "x", "regex": "("}]}))
        drift = self.pack / "docs" / "drift.json"
        payload = json.loads(drift.read_text())
        payload["code_categories"] = ["nope"]
        drift.write_text(json.dumps(payload))
        problems = "\n".join(self.problems())
        self.assertIn("not a valid regular expression", problems)
        self.assertIn("unknown category `nope`", problems)

    def test_drift_rule_may_recommend_without_warning(self) -> None:
        drift = self.pack / "docs" / "drift.json"
        payload = json.loads(drift.read_text())
        payload["owner_rules"].append({"id": "note", "when": {"docs_touched": True}, "recommend": ["x"]})
        drift.write_text(json.dumps(payload))
        self.assertEqual(self.problems(), [])
        payload["owner_rules"].append({"id": "empty", "when": {}})
        drift.write_text(json.dumps(payload))
        self.assertTrue(any("`warn` or `recommend`" in p for p in self.problems()))

    def test_invalid_json(self) -> None:
        (self.pack / "docs" / "style.json").write_text("{")
        self.assertTrue(any(p.startswith("docs/style.json: invalid JSON") for p in self.problems()))

    def test_missing_manifest(self) -> None:
        (self.pack / cpc.MANIFEST_NAME).unlink()
        self.assertTrue(any("pack.manifest.json" in p for p in self.problems()))

    def test_losses_section_required(self) -> None:
        manifest = self.manifest()
        del manifest["known_losses"]
        manifest["retained_in_project"] = [{"item": "x"}]
        self.write_manifest(manifest)
        problems = "\n".join(self.problems())
        self.assertIn("`known_losses` must be a list", problems)
        self.assertIn("`retained_in_project[1]` needs", problems)


class OtherKinds(PackCase):
    def add(self, rel: str, kind: str, source: Path) -> None:
        target = self.pack / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)
        manifest = self.manifest()
        manifest["files"].append({"path": rel, "kind": kind, "restores": "x", "parity": "y"})
        self.write_manifest(manifest)

    def test_kit_examples_pass_for_their_kinds(self) -> None:
        self.add("project.contract.json", "project-contract", ROOT / "templates" / "project.contract.json")
        self.add("session/project.json", "session-project", ROOT / "session_support" / "project.example.json")
        self.add("session/categories.json", "session-categories", ROOT / "session_support" / "categories.example.json")
        self.add("governance/policy.json", "governance-policy", ROOT / "governance" / "policy.example.json")
        self.assertEqual(self.problems(), [])

    def test_session_monitor_launch_config(self) -> None:
        launch = Path(self.tmp.name) / "launch.json"
        launch.write_text(json.dumps({"state_root": "~/state", "monitor_scripts": ["a.sh"]}))
        self.add("session-monitor.json", "session-monitor", launch)
        self.assertEqual(self.problems(), [])
        launch.write_text(json.dumps({"monitor_scripts": "a.sh"}))
        self.add("other.json", "session-monitor", launch)
        self.assertTrue(any("`monitor_scripts` must be a list" in p for p in self.problems()))

    def test_review_loop_and_miro_configs(self) -> None:
        self.assertEqual(self.problems(), [])
        loop = self.pack / "review" / "loop-guard.json"
        loop.write_text(json.dumps({"owner": "x", "validation": "tests"}))
        found = self.problems()
        self.assertTrue(any("`state_path` is required" in p for p in found))
        self.assertTrue(any("`validation` must be a list" in p for p in found))
        loop.write_text(json.dumps({"state_path": "s.json"}))
        boards = self.pack / "miro" / "boards.json"
        boards.write_text(json.dumps({"diagrams": [{"file": "a.md", "title": "t", "index": 1}]}))
        found = self.problems()
        self.assertTrue(any("exactly one of" in p for p in found))
        self.assertTrue(any("no board_url" in p for p in found))
        boards.write_text(json.dumps({"board_url": "https://example.com/x", "diagrams": []}))
        self.assertTrue(any("`board_url` must be" in p for p in self.problems()))

    def test_governance_policy_failure_is_reported(self) -> None:
        self.add("governance/policy.json", "governance-policy", ROOT / "governance" / "policy.example.json")
        (self.pack / "governance" / "policy.json").write_text('{"schema_version": 1}')
        self.assertTrue(any("policy check failed" in p for p in self.problems()))


if __name__ == "__main__":
    unittest.main()
