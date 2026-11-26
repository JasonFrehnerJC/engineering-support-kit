from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import diagram_export as export  # noqa: E402

OVERVIEW = "\n".join(
    [
        "# Overview",
        "",
        "```mermaid",
        "---",
        "title: First Diagram",
        "---",
        "flowchart TD",
        "    A --> B",
        "```",
        "",
        "```mermaid",
        "sequenceDiagram",
        "    A->>B: hi",
        "```",
    ]
)


def fake_renderer(calls: list):
    def render(source_file: Path, output_file: Path):
        calls.append(output_file.name)
        output_file.write_bytes(b"rendered:" + source_file.read_bytes())
        return 0, ""

    return render


class DiagramExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "Docs").mkdir()
        (self.root / "Docs" / "Overview.md").write_text(OVERVIEW, encoding="utf-8")
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps({"systems": {"Demo": {
            "overview": "Docs/Overview.md",
            "output_dir": "Docs/Diagrams",
            "diagrams": [{"title": "First Diagram", "output_base": "first"}],
        }}}), encoding="utf-8")

    def quiet(self, function, *args, **kwargs):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = function(*args, **kwargs)
        return code, output.getvalue()

    def test_extract_mermaid_blocks_reads_front_matter_titles(self) -> None:
        blocks = export.extract_mermaid_blocks(OVERVIEW)
        self.assertEqual([block.title for block in blocks], ["First Diagram", None])

    def test_manifest_paths_resolve_from_the_manifest_folder(self) -> None:
        systems = export.load_diagram_manifest(self.manifest)
        self.assertEqual(systems["Demo"].overview_path, (self.root / "Docs/Overview.md").resolve())
        self.assertEqual(systems["Demo"].output_dir, (self.root / "Docs/Diagrams").resolve())
        self.assertEqual(systems["Demo"].diagrams[0].output_base, "first")
        self.assertIn("Demo", export.load_diagram_manifest_raw(self.manifest)["systems"])

    def test_refresh_renders_and_rewrites_only_changed_files(self) -> None:
        calls: list[str] = []
        code, output = self.quiet(
            export.refresh_system, self.manifest, "Demo", renderer=fake_renderer(calls)
        )
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["first.svg", "first.png"])
        svg = self.root / "Docs" / "Diagrams" / "first.svg"
        self.assertEqual(svg.read_bytes(), b"rendered:---\ntitle: First Diagram\n---\nflowchart TD\n    A --> B\n")
        self.assertIn("- changed: 2", output)

        _, output = self.quiet(export.refresh_system, self.manifest, "Demo", renderer=fake_renderer([]))
        self.assertIn("- changed: 0", output)
        self.assertIn("- unchanged: 2", output)

    def test_refresh_check_validates_titles_without_rendering(self) -> None:
        calls: list[str] = []
        _, output = self.quiet(
            export.refresh_system, self.manifest, "Demo", formats=("svg",), check_only=True,
            renderer=fake_renderer(calls),
        )
        self.assertEqual(calls, [])
        self.assertIn("  - First Diagram -> first.svg", output)
        self.assertFalse((self.root / "Docs" / "Diagrams").exists())

    def test_refresh_fails_closed(self) -> None:
        manifest = json.loads(self.manifest.read_text())
        manifest["systems"]["Demo"]["diagrams"].append({"title": "Absent", "output_base": "absent"})
        self.manifest.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(SystemExit, "titles were not found .*: Absent"):
            export.refresh_system(self.manifest, "Demo", renderer=fake_renderer([]))
        with self.assertRaisesRegex(SystemExit, "System is not configured for diagram export refresh: Other"):
            export.refresh_system(self.manifest, "Other", renderer=fake_renderer([]))

        def failing(source_file, output_file):
            return 1, "parse error"

        manifest["systems"]["Demo"]["diagrams"].pop()
        self.manifest.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(SystemExit, r"mmdc failed for First Diagram \(svg\): parse error"):
            export.refresh_system(self.manifest, "Demo", renderer=failing)

    def test_missing_mmdc_names_the_install_hint(self) -> None:
        with mock.patch.object(export.shutil, "which", return_value=None):
            with self.assertRaisesRegex(SystemExit, "`mmdc` is not installed.*mermaid-cli"):
                export.refresh_system(self.manifest, "Demo")
            with self.assertRaisesRegex(SystemExit, "See the host setup guide."):
                export.refresh_system(self.manifest, "Demo", mmdc_hint="See the host setup guide.")

    def test_list_check_and_scaffold(self) -> None:
        _, output = self.quiet(export.main, ["--manifest", str(self.manifest), "list"])
        self.assertIn("- Demo", output)
        _, output = self.quiet(export.main, ["--manifest", str(self.manifest), "check", "Demo"])
        self.assertIn("  - First Diagram -> first", output)

        args = ["--manifest", str(self.manifest), "scaffold", "New", "--overview", "Docs/New.md",
                "--output-dir", "Docs/NewDiagrams", "--title", "Flow", "--output-base", "flow"]
        _, output = self.quiet(export.main, args)
        self.assertIn('"New"', output)
        self.assertNotIn("New", json.loads(self.manifest.read_text())["systems"])
        self.quiet(export.main, args + ["--write"])
        self.assertIn("New", json.loads(self.manifest.read_text())["systems"])
        with self.assertRaisesRegex(SystemExit, "System already exists in manifest: New"):
            self.quiet(export.main, args)


if __name__ == "__main__":
    unittest.main()
