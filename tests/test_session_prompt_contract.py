from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import session_prompt_contract as spc  # noqa: E402


class SessionPromptContractTests(unittest.TestCase):
    def test_from_text_infers_mode_and_validates(self) -> None:
        for text, mode in (
            ("Debug the login failure", "Debugger"),
            ("Review the open pull request", "Reviewer"),
            ("Plan and estimate the migration", "Planner"),
            ("Implement the cache", "Builder"),
        ):
            with self.subTest(mode=mode):
                contract = spc.from_text(text, owner="Billing")
                self.assertEqual(mode, contract["mode"])
                self.assertEqual([], spc.validate(contract))

    def test_unknown_owner_adds_resolution_constraint(self) -> None:
        contract = spc.from_text("Implement the cache")
        self.assertEqual("unknown", contract["owner"])
        self.assertTrue(any("Resolve the owner" in item for item in contract["constraints"]))
        self.assertEqual([], spc.validate(contract))

    def test_validation_rejects_vague_or_incomplete_contracts(self) -> None:
        contract = spc.from_text("Implement the cache", owner="Billing")
        contract["stopping_point"] = "When done."
        contract["verification"] = []
        contract["deliverables"] = []
        errors = spc.validate(contract)
        self.assertEqual(3, len(errors))
        self.assertTrue(spc.validate("nope"))
        self.assertIn("mode must be one of", " ".join(spc.validate({**contract, "mode": "Poet"})))

    def test_reviewer_must_state_fix_policy_and_cross_system_must_narrow(self) -> None:
        contract = spc.from_text("Review the change", owner="Billing")
        contract["constraints"] = []
        self.assertTrue(any("Reviewer" in item for item in spc.validate(contract)))
        contract = spc.from_text("Implement it", owner="cross-system")
        contract["constraints"] = ["Keep scope small."]
        self.assertTrue(any("Cross-system" in item for item in spc.validate(contract)))

    def test_render_refuses_invalid_and_formats_valid(self) -> None:
        with self.assertRaises(ValueError):
            spc.render({})
        rendered = spc.render(spc.from_text("Implement the cache", owner="Billing"))
        self.assertTrue(rendered.startswith("Mode: Builder\nOwner: Billing\n"))
        self.assertIn("Stopping point:", rendered)
        self.assertIn("Continuation rule:", rendered)

    def test_cli_round_trip_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "contract.json"
            path.write_text(json.dumps(spc.from_text("Implement the cache", owner="Billing")))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(0, spc.main(["validate", str(path)]))
                self.assertEqual(0, spc.main(["render", str(path)]))
            self.assertIn("Owner: Billing", out.getvalue())
            path.write_text("{}")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(1, spc.main(["validate", str(path)]))
                self.assertEqual(2, spc.main(["validate", str(Path(folder) / "missing.json")]))


if __name__ == "__main__":
    unittest.main()
