from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from markdown_to_confluence_storage import (
    ConversionError,
    TaskTableSpec,
    render_storage,
    strip_omit_regions,
    validate_storage,
)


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

    def test_miro_helper_binding_renders_board_without_mermaid_source(self) -> None:
        sys.path.insert(0, str(SCRIPTS))
        import miro_mermaid_helper as helper

        source = "## Flow\n\n```mermaid\nflowchart LR\n    A --> B\n```\n"
        selection = helper.select_mermaid_block(source, heading="Flow")
        bound = helper.bind_markdown(
            source, selection, "https://miro.com/app/board/uXjExample=/?focusWidget=42"
        )
        result = render_storage(bound, strip_leading_h1=False)
        self.assertIn('href="https://miro.com/app/board/uXjExample=/?focusWidget=42"', result)
        self.assertIn('data-card-appearance="embed"', result)
        self.assertNotIn("flowchart", result)
        self.assertNotIn("confluence:omit", result)

    def test_render_drops_omit_regions(self) -> None:
        result = render_storage(
            "Intro.\n\n<!-- confluence:omit:start -->\nprivate\n<!-- confluence:omit:end -->\n",
            strip_leading_h1=False,
        )
        self.assertIn("<p>Intro.</p>", result)
        self.assertNotIn("private", result)
        self.assertNotIn("confluence:omit", result)

    def test_raw_br_from_converted_tables_is_self_closed(self) -> None:
        result = render_storage("| A | B |\n| --- | --- |\n| x<br>y | z |\n")
        self.assertIn("<td>x<br />y</td>", result)

    def test_tag_like_prose_is_escaped_but_real_html_and_code_are_kept(self) -> None:
        source = (
            "Use List<Node> and <placeholder> and <color=#FF0000FF> here.\n\n"
            "| Type |\n| --- |\n| AbstractInstaller<IManager> |\n\n"
            "Inline `List<Widget>` and <b>bold</b> stay.\n\n"
            "```\nvar x = new List<Widget>();\n```\n"
        )
        result = render_storage(source)
        self.assertIn("List&lt;Node>", result)
        self.assertIn("&lt;placeholder>", result)
        self.assertIn("&lt;color=#FF0000FF>", result)
        self.assertIn("<td>AbstractInstaller&lt;IManager></td>", result)
        self.assertIn("<code>List&lt;Widget&gt;</code>", result)
        self.assertIn("<b>bold</b>", result)
        self.assertIn("new List<Widget>();", result)

    def test_task_tables_are_opt_in(self) -> None:
        source = "| Number | Description | Assignee | Status |\n| --- | --- | --- | --- |\n| 1 | Do it | | Open |\n"
        self.assertNotIn("data-table-width", render_storage(source))
        with self.assertRaisesRegex(ConversionError, "task_table spec"):
            render_storage("<!-- confluence:table: kind=tasks -->\n\n" + source)

        spec = TaskTableSpec(
            headers=("Number", "Description", "Assignee", "Status"),
            assignee_column=2,
            width=1000,
            columns=(10, 60, 15, 15),
        )
        result = render_storage(source, task_table=spec)
        self.assertIn('<table data-table-width="1000" data-layout="center">', result)
        self.assertIn('<col style="width: 60%;" />', result)

    def test_existing_assignees_follow_the_task_key_not_the_row(self) -> None:
        spec = TaskTableSpec(headers=("Number", "Task", "Assignee"), assignee_column=2)
        existing = (
            "<table><tbody><tr><th>Number</th><th>Task</th><th>Assignee</th></tr>"
            "<tr><td>1</td><td>First</td><td><p>Alex</p></td></tr>"
            "<tr><td>2</td><td>Second</td><td><p>Sam</p></td></tr>"
            "</tbody></table>"
        )
        # A new task 0 was inserted at the top.
        source = (
            "| Number | Task | Assignee |\n| --- | --- | --- |\n"
            "| 0 | New | |\n| 1 | First | |\n| 2 | Second | |\n"
        )
        result = render_storage(source, existing_storage=existing, task_table=spec)
        self.assertIn("<td>0</td>\n<td>New</td>\n<td></td>", result)
        self.assertIn("<td>1</td>\n<td>First</td>\n<td><p>Alex</p></td>", result)
        self.assertIn("<td>2</td>\n<td>Second</td>\n<td><p>Sam</p></td>", result)

    def test_directive_inside_a_list_item_stays_in_the_item(self) -> None:
        toc = '<ac:structured-macro ac:name="toc"'
        loose = render_storage(
            "- One\n\n    <!-- confluence:TOC: heading=1,2 -->\n\n- Two\n", strip_leading_h1=False
        )
        self.assertEqual(loose.count("<ul>"), 1)
        self.assertLess(loose.index(toc), loose.index("</li>"))
        tight = render_storage("- One\n    <!-- confluence:TOC: heading=1,2 -->\n- Two\n", strip_leading_h1=False)
        self.assertIn("<li>One" + toc, tight)
        top_level = render_storage("Intro.\n\n    <!-- confluence:TOC: heading=1,2 -->\n", strip_leading_h1=False)
        self.assertIn(toc, top_level)
        self.assertNotIn("CONFLUENCE_DIRECTIVE", top_level)
        self.assertNotIn('ac:name="code"', top_level)

    def test_mire_alias_and_focus_mode_on_new_embeds(self) -> None:
        # "mire" is a supported alias. New embed cards take no embed mode, so
        # focusMode is validated but not added to the URL.
        result = render_storage(
            '<!-- confluence:mire: boardId="uXjNew=" view:diagram focusWidget="42" focusMode:true -->\n'
        )
        self.assertIn('href="https://miro.com/app/board/uXjNew=/?focusWidget=42"', result)
        self.assertNotIn("embedMode", result)

    def test_miro_link_with_following_text_stays_a_link(self) -> None:
        result = render_storage(
            "[Board](https://miro.com/app/board/abc=/) and see [docs](https://e.test/d).\n"
        )
        self.assertNotIn("data-card-appearance", result)
        self.assertIn("and see", result)
        self.assertIn('<a href="https://e.test/d">docs</a>', result)


@unittest.skipUnless(importlib.util.find_spec("markdown"), "requires the optional Markdown package")
class MiroRenderingTests(unittest.TestCase):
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



class StorageValidationTests(unittest.TestCase):
    def test_rejects_invalid_xml_without_markdown(self) -> None:
        with self.assertRaisesRegex(ConversionError, "not valid XML"):
            validate_storage("<p>Missing end tag")

    def test_accepts_html_named_entities_but_not_unknown_ones(self) -> None:
        validate_storage("<p>a&nbsp;b &copy; &amp;</p>")
        with self.assertRaisesRegex(ConversionError, "not valid XML"):
            validate_storage("<p>&bogus;</p>")

    def test_omit_regions_are_removed_and_counted(self) -> None:
        source = (
            "keep\n"
            '<!-- confluence:omit:start reason="Editable Mermaid source" -->\n'
            "```mermaid\nflowchart LR\n```\n"
            "<!-- confluence:omit:end -->\n"
            "```text\n<!-- confluence:omit:start -->\n```\n"
        )
        result = strip_omit_regions(source)
        self.assertEqual((result.regions, result.reasons), (1, ("Editable Mermaid source",)))
        self.assertNotIn("flowchart", result.markdown)
        # A marker inside fenced code is content, not a region.
        self.assertIn("```text\n<!-- confluence:omit:start -->\n```", result.markdown)

    def test_malformed_omit_markers_are_rejected(self) -> None:
        cases = {
            "<!-- confluence:omit:end -->\n": "Unmatched",
            "<!-- confluence:omit:start -->\nx\n": "Unclosed",
            "<!-- confluence:omit:start -->\n<!-- confluence:omit:start -->\n": "Nested",
        }
        for source, message in cases.items():
            with self.subTest(message), self.assertRaisesRegex(ConversionError, message):
                strip_omit_regions(source)

    def test_task_table_spec_rejects_bad_indexes(self) -> None:
        with self.assertRaisesRegex(ConversionError, "assignee_column"):
            TaskTableSpec(headers=("Number", "Task"), assignee_column=5)
