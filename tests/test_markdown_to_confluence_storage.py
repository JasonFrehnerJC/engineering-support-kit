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


    def test_later_passes_leave_code_block_contents_alone(self) -> None:
        source = (
            "## Doc\n\n```html\n"
            "<details><summary>S</summary>body</details>\n"
            "<blockquote><p>NOTE: hi</p></blockquote>\n"
            "<h2>x</h2>\n"
            "<table><tr><td>a</td></tr></table>\n"
            "```\n"
        )
        result = render_storage(source, strip_leading_h1=False, promote_headings=True)
        self.assertIn("<h1>Doc</h1>", result)
        self.assertIn(
            "<![CDATA[<details><summary>S</summary>body</details>\n"
            "<blockquote><p>NOTE: hi</p></blockquote>\n"
            "<h2>x</h2>\n"
            "<table><tr><td>a</td></tr></table>\n]]>",
            result,
        )
        self.assertNotIn('ac:name="expand"', result)
        self.assertNotIn('ac:name="note"', result)

    def test_miro_link_with_following_text_stays_a_link(self) -> None:
        result = render_storage(
            "[Board](https://miro.com/app/board/abc=/) and see [docs](https://e.test/d).\n"
        )
        self.assertNotIn("data-card-appearance", result)
        self.assertIn("and see", result)
        self.assertIn('<a href="https://e.test/d">docs</a>', result)


class StorageValidationTests(unittest.TestCase):
    def test_miro_directive_renders_embed_card_anchor(self) -> None:
        source = '<!-- confluence:miro: boardId="uXjNew=" view:diagram focusWidget="42" focusMode:true -->\n'
        result = render_storage(source)
        self.assertIn(
            '<a href="https://miro.com/app/board/uXjNew=/?focusWidget=42" data-layout="center" '
            'data-width="100.00" data-card-appearance="embed">'
            "https://miro.com/app/board/uXjNew=/?focusWidget=42</a>",
            result,
        )
        self.assertNotIn("ac:card-appearance", result)
        self.assertNotIn("<ri:url", result)
        validate_storage(result)

    def test_standalone_miro_link_renders_embed_card_anchor(self) -> None:
        result = render_storage("[Board](https://miro.com/app/board/uXjNew=/?share_link_id=1)\n")
        self.assertIn('data-card-appearance="embed"', result)
        self.assertNotIn("<ac:link", result)

    def test_miro_embed_keeps_existing_layout_and_width(self) -> None:
        existing = (
            '<a href="https://miro.com/app/board/uXjNew=/?focusWidget=1" data-layout="wide" '
            'data-width="80.50" data-card-appearance="embed">x</a>'
        )
        source = '<!-- confluence:miro: boardId="uXjNew=" view:diagram focusWidget="42" -->\n'
        result = render_storage(source, existing_storage=existing)
        self.assertIn('data-layout="wide" data-width="80.50" data-card-appearance="embed"', result)
        self.assertIn("focusWidget=42", result)

    def test_rejects_invalid_xml_without_markdown(self) -> None:
        with self.assertRaisesRegex(ConversionError, "not valid XML"):
            validate_storage("<p>Missing end tag")
