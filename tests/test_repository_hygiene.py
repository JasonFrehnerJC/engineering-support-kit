from __future__ import annotations

import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CORE_ROOTS = [
    ROOT / "scripts",
    ROOT / "contracts",
    ROOT / "skills",
    ROOT / "templates",
    ROOT / "session_support",
]


class RepositoryHygieneTests(unittest.TestCase):
    def test_json_files_parse(self) -> None:
        for path in ROOT.rglob("*.json"):
            with self.subTest(path=path):
                json.loads(path.read_text(encoding="utf-8"))

    def test_core_has_no_private_project_coupling(self) -> None:
        banned = [
            "Assets/JF",
            "TripleMatch3D",
            "JamCity",
            "socialgamingnetwork",
            "mindjolt",
            "/Users/",
        ]
        ticket_pattern = re.compile(r"\bDT-\d+\b")
        for root in CORE_ROOTS:
            for path in root.rglob("*"):
                if (
                    not path.is_file()
                    or "__pycache__" in path.parts
                    or "tests" in path.parts
                    or path.name.startswith(".")
                ):
                    continue
                text = path.read_text(encoding="utf-8")
                with self.subTest(path=path):
                    for value in banned:
                        self.assertNotIn(value, text)
                    self.assertIsNone(ticket_pattern.search(text))

    def test_capability_registry_points_to_existing_files(self) -> None:
        registry = json.loads(
            (ROOT / "contracts" / "capabilities.json").read_text()
        )
        for capability in registry["capabilities"]:
            path_value = capability.get("implementation") or capability.get(
                "canonical"
            )
            with self.subTest(capability=capability["id"]):
                self.assertTrue((ROOT / path_value).exists())


if __name__ == "__main__":
    unittest.main()
