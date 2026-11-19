from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from markdown_to_confluence_storage import ConversionError, render_storage, validate_storage


@unittest.skipUnless(importlib.util.find_spec("markdown"), "requires the optional Markdown package")
class StorageRendererTests(unittest.TestCase):
    def test_renders_macros_and_promotes_headings(self) -> None:
        source = (
            "# Sample manual\n\n## Install\n\n"
            "<!-- confluence:TOC: heading=1,2 -->\n\n"
            "```text\nExample\n```\n"
        )
        result = render_storage(source, promote_headings=True)
        self.assertNotIn("Sample manual", result)
        self.assertIn("<h1>Install</h1>", result)
        self.assertIn('ac:name="toc"', result)
        self.assertIn('ac:name="code"', result)

    def test_preserves_existing_review_marker(self) -> None:
        existing = '<p><ac:inline-comment-marker ac:ref="sample">Review this</ac:inline-comment-marker></p>'
        self.assertEqual(render_storage("Review this", existing_storage=existing), existing + "\n")

    def test_rejects_table_width_mismatch(self) -> None:
        source = (
            '<!-- confluence:table: columns=20,30,50 -->\n\n'
            "| Option | Value |\n| --- | --- |\n| Mode | Example |\n"
        )
        with self.assertRaisesRegex(ConversionError, "column widths"):
            render_storage(source)


class StorageValidationTests(unittest.TestCase):
    def test_rejects_invalid_xml_without_markdown(self) -> None:
        with self.assertRaisesRegex(ConversionError, "not valid XML"):
            validate_storage("<p>Missing end tag")
