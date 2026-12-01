from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1] / "scripts"
MODULE_PATH = TOOLS_ROOT / "review_loop_guard.py"
SPEC = importlib.util.spec_from_file_location("review_loop_guard", MODULE_PATH)
module = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(module)


class ReviewLoopGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.root, check=True)
        (self.root / "sample.txt").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "add", "sample.txt"], cwd=self.root, check=True)
        subprocess.run(["git", "commit", "-qm", "base"], cwd=self.root, check=True)
        (self.root / "sample.txt").write_text("staged\n", encoding="utf-8")
        subprocess.run(["git", "add", "sample.txt"], cwd=self.root, check=True)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def state(self) -> dict:
        return {
            "scope": ["sample.txt"],
            "lastReviewedIndexHash": None,
            "fullReviewCycles": 1,
            "findings": [],
            "evidence": {"build": "pending", "tests": "pending", "notes": []},
        }

    def test_detects_staged_and_unstaged_ambiguity(self) -> None:
        (self.root / "sample.txt").write_text("working\n", encoding="utf-8")
        report = module.evaluate(self.state(), self.root)
        self.assertEqual("choose staged or working-tree snapshot before review", report["verdict"])
        self.assertEqual("MM", report["ambiguousFiles"][0]["status"])

    def test_open_p1_blocks_commit_and_p2_does_not_after_evidence(self) -> None:
        state = self.state()
        state["evidence"] = {"build": "passed", "tests": "passed", "notes": []}
        state["findings"] = [
            {"id": "R1-P1", "kind": "gate", "status": "open"},
            {"id": "R1-P2", "kind": "polish", "status": "open"},
        ]
        report = module.evaluate(state, self.root)
        self.assertFalse(report["readyToCommit"])
        state["findings"][0]["status"] = "closed"
        report = module.evaluate(state, self.root)
        self.assertTrue(report["readyToCommit"])
        self.assertEqual("commit bounded slice; defer open P2/P3 findings", report["verdict"])

    def test_third_full_review_is_rejected(self) -> None:
        state_path = self.root / "review.json"
        state = self.state()
        state["fullReviewCycles"] = 2
        state_path.write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Two full review cycles"):
            module.command_review(Namespace(state=state_path), self.root)

    def test_second_full_review_requires_build_and_test_evidence(self) -> None:
        state_path = self.root / "review.json"
        state_path.write_text(json.dumps(self.state()), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Build gate"):
            module.command_review(Namespace(state=state_path), self.root)

        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["evidence"]["build"] = "passed"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Test gate"):
            module.command_review(Namespace(state=state_path), self.root)

    def test_changed_head_invalidates_bound_review_contract(self) -> None:
        state = self.state()
        state["gitContext"] = module.git_context(self.root, "HEAD")
        subprocess.run(["git", "commit", "-qm", "changed head"], cwd=self.root, check=True)

        report = module.evaluate(state, self.root)

        self.assertFalse(report["readyToCommit"])
        self.assertEqual("review contract context changed: start a new contract", report["verdict"])
        self.assertTrue(any("HEAD changed" in item for item in report["contextMismatches"]))


if __name__ == "__main__":
    unittest.main()
