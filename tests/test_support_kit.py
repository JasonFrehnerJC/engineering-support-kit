from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "support-kit"
FIXTURE = ROOT / "tests" / "fixtures" / "minimal-project"
CONTRACT = FIXTURE / ".engineering-support-kit" / "project.contract.json"


def run_cli(*args: str, contract: Path = CONTRACT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(CLI),
            "--project",
            str(contract),
            "--json",
            *args,
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )


def payload(result: subprocess.CompletedProcess[str]) -> dict:
    if not result.stdout:
        raise AssertionError(f"no stdout; stderr={result.stderr}")
    return json.loads(result.stdout)


class SupportKitTests(unittest.TestCase):
    def test_project_contract_is_valid(self) -> None:
        result = run_cli("project.validate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(payload(result)["status"], "ok")

    def test_route_resolution_prefers_owner_sources(self) -> None:
        result = run_cli(
            "route.resolve",
            "--task",
            "Find WidgetService ownership and tests",
            "--path",
            "src/widgets/widget_service.py",
        )
        data = payload(result)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(data["result"]["owners"][0]["owner"], "widgets")
        top_paths = [item["path"] for item in data["result"]["routes"][:2]]
        self.assertIn("docs/ownership.md", top_paths)
        self.assertIn("docs/architecture.md", top_paths)

    def test_owner_lookup_reports_match(self) -> None:
        result = run_cli(
            "owner.lookup", "--value", "src/widgets/widget_service.py"
        )
        data = payload(result)
        self.assertEqual(data["result"]["matches"][0]["owner"], "widgets")

    def test_seam_lookup_finds_code_and_skips_boundaries(self) -> None:
        result = run_cli("seam.locate", "--query", "WidgetService")
        data = payload(result)
        paths = {item["path"] for item in data["result"]["hits"]}
        self.assertIn("src/widgets/widget_service.py", paths)
        self.assertNotIn("private/notes.md", paths)
        self.assertNotIn("generated/catalog.md", paths)

    def test_routes_validate_detects_unowned_change(self) -> None:
        result = run_cli(
            "routes.validate", "--changed-path", "src/unowned/unknown.py"
        )
        data = payload(result)
        self.assertEqual(result.returncode, 1)
        self.assertIn("src/unowned/unknown.py", data["result"]["uncovered"])

    def test_routes_validate_accepts_owned_change(self) -> None:
        result = run_cli(
            "routes.validate", "--changed-path", "src/widgets/widget_service.py"
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(payload(result)["status"], "ok")

    def test_absolute_repository_root_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            contract = json.loads(CONTRACT.read_text())
            contract["project"]["repository_root"] = "/tmp/not-portable"
            path = Path(temp) / "contract.json"
            path.write_text(json.dumps(contract))
            result = run_cli("project.validate", contract=path)
            self.assertEqual(result.returncode, 1)
            errors = payload(result)["result"]["errors"]
            self.assertTrue(
                any("repository_root must be repository-relative" in item for item in errors)
            )

    def test_prohibited_source_fails(self) -> None:
        with tempfile.TemporaryDirectory(dir=FIXTURE) as temp:
            temp_path = Path(temp)
            contract = json.loads(CONTRACT.read_text())
            contract["project"]["repository_root"] = ".."
            contract["sources"]["architecture"] = ["secrets/design.md"]
            path = temp_path / "contract.json"
            path.write_text(json.dumps(contract))
            result = run_cli("project.validate", contract=path)
            errors = payload(result)["result"]["errors"]
            self.assertTrue(any("prohibited path" in item for item in errors))

    def test_skill_install_and_drift_check(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            result = run_cli(
                "skills.install", "--client", "codex", "--target", temp
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            installed = Path(temp) / "repository-orientation"
            self.assertTrue((installed / "SKILL.md").exists())
            self.assertTrue(
                (installed / ".support-kit-provenance.json").exists()
            )

            checked = run_cli(
                "skills.check", "--client", "codex", "--target", temp
            )
            self.assertEqual(payload(checked)["status"], "ok")

            with (installed / "SKILL.md").open("a") as handle:
                handle.write("\nlocal drift\n")
            drifted = run_cli(
                "skills.check", "--client", "codex", "--target", temp
            )
            self.assertEqual(payload(drifted)["status"], "drift")

    def test_skill_name_traversal_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)
            contract = json.loads(CONTRACT.read_text())
            contract["project"]["repository_root"] = str(FIXTURE)
            contract["adapters"]["codex"]["skills"] = ["../docs", "repository-orientation"]
            path = temp_path / "contract.json"
            path.write_text(json.dumps(contract))
            # repository_root is absolute here, so only the skill error matters.
            errors = payload(run_cli("project.validate", contract=path))["result"]["errors"]
            self.assertTrue(any("unsafe skill name: '../docs'" in item for item in errors))

            target = temp_path / "install"
            sibling = temp_path / "docs"
            sibling.mkdir()
            (sibling / "keep.md").write_text("keep")
            # The CLI refuses to act on a contract that fails validation.
            result = run_cli("skills.install", "--client", "codex", "--target", str(target), contract=path)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("skills", payload(result)["result"])
            self.assertFalse(target.exists())

            # The installer guards the path itself for callers that skip validation.
            sys.path.insert(0, str(ROOT / "scripts"))
            from support_kit.model import load_contract
            from support_kit.skills import install_skills

            statuses = {
                item["skill"]: item["status"]
                for item in install_skills(load_contract(path), "codex", str(target))
            }
            self.assertEqual(statuses["../docs"], "invalid-name")
            self.assertEqual(statuses["repository-orientation"], "installed")
            self.assertEqual((sibling / "keep.md").read_text(), "keep")

    def test_malformed_contract_types_report_errors_instead_of_crashing(self) -> None:
        mutations = {
            "path_prefixes is a number": lambda c: c["ownership_rules"][0].__setitem__("path_prefixes", 5),
            "source item is a number": lambda c: c["sources"].__setitem__("orientation", [5]),
            "source list is null": lambda c: c["sources"].__setitem__("architecture", None),
            "action id is missing": lambda c: c["actions"].__setitem__("build", [{}, {}]),
            "project is a list": lambda c: c.__setitem__("project", []),
        }
        for label, mutate in mutations.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as temp:
                contract = json.loads(CONTRACT.read_text())
                mutate(contract)
                path = Path(temp) / "contract.json"
                path.write_text(json.dumps(contract))
                for command in (["project.validate"], ["owner.lookup", "--value", "src/x.py"]):
                    result = run_cli(*command, contract=path)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(payload(result)["status"], "error")
                    self.assertTrue(payload(result)["result"]["errors"])

    def test_contains_rules_match_whole_words(self) -> None:
        sys.path.insert(0, str(ROOT / "scripts"))
        from support_kit.routing import contains_term, words

        cases = {
            ("src/ui/panel.py", "ui"): True,
            ("src/build/panel.py", "ui"): False,
            ("Find WidgetService ownership", "widget"): True,
            ("src/widgets/a.py", "widget"): True,
            ("src/widget_service.py", "widget service"): True,
            ("src/service_widget.py", "widget service"): False,
        }
        for (value, term), expected in cases.items():
            with self.subTest(value=value, term=term):
                self.assertEqual(contains_term(words(value), term), expected)

        result = run_cli("owner.lookup", "--value", "src/build/rebuild.py")
        self.assertEqual(payload(result)["result"]["matches"], [])

    def test_removal_property_fixture_keeps_project_truth(self) -> None:
        required = [
            FIXTURE / "AGENTS.md",
            FIXTURE / "docs" / "architecture.md",
            FIXTURE / "docs" / "ownership.md",
            FIXTURE / "docs" / "build-and-test.md",
        ]
        self.assertTrue(all(path.exists() for path in required))


if __name__ == "__main__":
    unittest.main()

