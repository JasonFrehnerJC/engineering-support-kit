from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCANNED_ROOTS = [
    ROOT / "scripts",
    ROOT / "contracts",
    ROOT / "skills",
    ROOT / "templates",
    ROOT / "session_support",
    ROOT / "governance",
    ROOT / "adapters",
    ROOT / "tests",
    ROOT / "docs",
    ROOT / "examples",
]
SKIPPED_PARTS = {"__pycache__", "build", ".gradle", ".idea"}

# Private names (projects, companies, ticket formats) must not be committed,
# including here. List them one per line in this untracked file; a line
# starting with "re:" is a regular expression.
PRIVATE_TERMS_FILE = Path(
    os.environ.get("SUPPORT_KIT_PRIVATE_TERMS", ROOT / "tests" / "private-terms.local.txt")
)


def _private_terms() -> tuple[list[str], list[re.Pattern[str]]]:
    try:
        lines = PRIVATE_TERMS_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], []
    terms = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    literals = [term for term in terms if not term.startswith("re:")]
    patterns = [re.compile(term[3:]) for term in terms if term.startswith("re:")]
    return literals, patterns


PRIVATE_LITERALS, PRIVATE_PATTERNS = _private_terms()


def scanned_files():
    for root in SCANNED_ROOTS:
        for path in root.rglob("*"):
            if (
                path.is_file()
                and not SKIPPED_PARTS.intersection(path.parts)
                and not path.name.startswith(".")
                and path != PRIVATE_TERMS_FILE
                and path != Path(__file__).resolve()  # holds the generic literals
            ):
                yield path


class RepositoryHygieneTests(unittest.TestCase):
    def test_json_files_parse(self) -> None:
        for path in ROOT.rglob("*.json"):
            with self.subTest(path=path):
                json.loads(path.read_text(encoding="utf-8"))

    def test_core_has_no_private_project_coupling(self) -> None:
        literals = ["/Users/", *PRIVATE_LITERALS]
        for path in scanned_files():
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue  # binary files such as the Gradle wrapper jar
            with self.subTest(path=path.relative_to(ROOT)):
                for value in literals:
                    self.assertNotIn(value, text)
                for pattern in PRIVATE_PATTERNS:
                    self.assertIsNone(pattern.search(text))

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
