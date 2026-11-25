from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import convert_confluence_export as converter


class ConvertConfluenceExportTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "convert_confluence_export.py"), *args],
            capture_output=True,
            text=True,
        )

    def test_html_document_check_and_fragment_stdout(self) -> None:
        with TemporaryDirectory() as directory:
            source = Path(directory) / "export.html"
            source.write_text("<html><body><h1>Sample manual</h1></body></html>")
            result = self.run_cli(str(source), "--check")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Detected format: html-document", result.stdout)
            self.assertFalse(source.with_suffix(".md").exists())

            source.write_text(
                "<html><body><h1>Sample manual</h1><h2>Install</h2>"
                "<h2>Configure</h2><h2>Run</h2><h2>Stop</h2></body>"
            )
            result = self.run_cli(str(source), "--stdout", "--profile", "tdd")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("# Sample manual", result.stdout)
            self.assertIn("## Contents", result.stdout)
            self.assertIn("## Install", result.stdout)
            self.assertFalse(source.with_suffix(".md").exists())

    def test_code_indentation_and_nested_lists_survive_conversion(self) -> None:
        with TemporaryDirectory() as directory:
            source = Path(directory) / "export.html"
            source.write_text(
                "<html><body><h1>Sample manual</h1>"
                "<pre>def f():\n    # step one\n    return 1</pre>"
                "<pre>items:\n\n- a\n-\n- b</pre>"
                "<ul><li>a<ul><li>nested</li></ul></li><li>b</li></ul>"
                "</body></html>"
            )
            result = self.run_cli(str(source), "--stdout", "--profile", "tdd")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("```\ndef f():\n    # step one\n    return 1\n```", result.stdout)
            self.assertNotIn("## step one", result.stdout)
            self.assertIn("```\nitems:\n\n- a\n-\n- b\n```", result.stdout)
            self.assertIn("- a\n  - nested\n- b", result.stdout)

    def test_pipes_in_table_cells_are_escaped(self) -> None:
        markdown = converter.convert_html_to_markdown(
            "<table><tr><th>A</th><th>B</th></tr><tr><td>x | y</td><td>z</td></tr></table>"
        )
        self.assertIn("| x \\| y | z |", markdown)

    def test_multipart_attachment_and_overwrite(self) -> None:
        message = EmailMessage()
        message.make_related()
        message.add_related('<h1>Sample diagram</h1><img src="cid:mark" alt="Mark">', subtype="html")
        image = bytes.fromhex("89504e470d0a1a0a")
        message.add_related(image, maintype="image", subtype="png", cid="<mark>", filename="mark.png")
        with TemporaryDirectory() as directory:
            source = Path(directory) / "export.doc"
            source.write_bytes(message.as_bytes())
            output = source.with_suffix(".md")

            result = self.run_cli(str(source))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("![Mark](./export.assets/", output.read_text())
            attachment, = source.with_suffix(".assets").iterdir()
            self.assertEqual(attachment.read_bytes(), image)

            output.write_text("keep me")
            result = self.run_cli(str(source))
            self.assertEqual(result.returncode, 1)
            self.assertIn("Use --force to overwrite", result.stderr)
            self.assertEqual(output.read_text(), "keep me")
            result = self.run_cli(str(source), "--force")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("# Sample diagram", output.read_text())

    def test_host_table_signature_resolves_ambiguous_columns(self) -> None:
        markdown = "".join(f"|\n{cell}\n\n" for cell in ("Name", "Value", "Widget", "Blue"))
        self.assertEqual(converter.repair_pseudo_tables(markdown).strip(), markdown.strip())
        repaired = converter.repair_pseudo_tables(markdown, (("Name", "Value"),))
        self.assertIn("| Name | Value |", repaired)
        self.assertIn("| Widget | Blue |", repaired)

    def test_host_can_keep_only_the_label_for_selected_links(self) -> None:
        source = '<p><a href="https://docs.example.test/wiki/start">Start</a></p>'
        self.assertIn("https://docs.example.test/wiki/start", converter.convert_html_to_markdown(source))
        self.assertEqual(
            converter.convert_html_to_markdown(source, ("docs.example.test/wiki/",)),
            "Start\n",
        )
