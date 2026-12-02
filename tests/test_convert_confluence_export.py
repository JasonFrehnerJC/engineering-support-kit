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

    def test_body_text_that_looks_like_markdown_blocks_is_escaped(self) -> None:
        markdown = converter.convert_html_to_markdown(
            "<p># not a heading</p><p>1. not a list</p><p>- dash text</p>"
            "<p>&gt; not a quote</p><p>---</p><p>#hashtag stays</p>"
            "<ol><li>real item</li></ol>"
        )
        for expected in (
            "\\# not a heading", "1\\. not a list", "\\- dash text",
            "\\> not a quote", "\\---", "#hashtag stays", "1. real item",
        ):
            self.assertIn(expected, markdown)

    def test_code_containing_backticks_gets_a_longer_fence(self) -> None:
        with TemporaryDirectory() as directory:
            source = Path(directory) / "export.html"
            source.write_text(
                "<html><body><h1>Sample manual</h1>"
                "<pre>run ```x``` here\n\n\n# not a heading</pre>"
                "<p>Use <code>a`b</code> inline.</p></body></html>"
            )
            result = self.run_cli(str(source), "--stdout", "--profile", "tdd")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("````\nrun ```x``` here\n\n\n# not a heading\n````", result.stdout)
            self.assertIn("``a`b``", result.stdout)

    def test_lists_headings_and_code_inside_table_cells_stay_in_the_cell(self) -> None:
        markdown = converter.convert_html_to_markdown(
            "<table><tr><th>A</th><th>B</th></tr>"
            "<tr><td><ul><li>one</li><li>two</li></ul></td>"
            "<td><h3>Head</h3><p>para</p></td></tr>"
            "<tr><td>\n   spaced\n   text </td><td><pre>a\nb</pre></td></tr></table>"
        )
        self.assertEqual(
            markdown,
            "| A | B |\n| --- | --- |\n"
            "| - one<br>- two | Head<br>para |\n"
            "| spaced text | a<br>b |\n",
        )

    def test_link_wrapping_inline_code_keeps_its_url(self) -> None:
        markdown = converter.convert_html_to_markdown(
            '<p>See <a href="https://e.test/x"><code>cfg</code></a> now</p>'
        )
        self.assertEqual(markdown, "See `cfg` (https://e.test/x) now\n")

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

    MIRO_MACRO = (
        '<ac:adf-extension><ac:adf-node type="extension">'
        '<ac:adf-attribute key="extension-key">app/miro-macro-resizing</ac:adf-attribute>'
        '<ac:adf-parameter key="access-link">https://miro.com/app/live-embed/uXjVExample=/'
        '?boardAccessToken=EXAMPLETOKEN&amp;autoplay=true</ac:adf-parameter>'
        '<ac:adf-parameter key="embed-html">&lt;iframe src=&quot;x&quot; allowfullscreen&gt;&lt;/iframe&gt;</ac:adf-parameter>'
        '<ac:adf-parameter key="view-link">https://miro.com/app/board/uXjVExample=/</ac:adf-parameter>'
        '</ac:adf-node><ac:adf-fallback><ac:adf-node type="extension">'
        '<ac:adf-parameter key="view-link">https://miro.com/app/board/uXjVExample=/</ac:adf-parameter>'
        '</ac:adf-node></ac:adf-fallback></ac:adf-extension>'
    )

    def test_miro_macro_becomes_a_directive_without_its_token(self) -> None:
        markdown = converter.convert_html_to_markdown(
            f"<h2>Flow</h2><p>Before</p>{self.MIRO_MACRO}<h2>Next</h2>"
        )
        self.assertIn('<!-- confluence:miro: boardId="uXjVExample=" -->', markdown)
        self.assertEqual(markdown.count("confluence:miro"), 1)
        for leaked in ("EXAMPLETOKEN", "iframe", "autoplay", "miro-macro"):
            self.assertNotIn(leaked, markdown)
        self.assertIn("## Next", markdown)

    def test_other_app_macros_are_dropped_not_printed(self) -> None:
        source = (
            "<p>Keep</p><ac:adf-extension><ac:adf-node>"
            '<ac:adf-parameter key="name">secret-name</ac:adf-parameter>'
            "</ac:adf-node></ac:adf-extension>"
        )
        self.assertEqual(converter.convert_html_to_markdown(source), "Keep\n")

    def test_miro_directive_renders_as_an_embed(self) -> None:
        try:
            import markdown_to_confluence_storage as renderer
            import markdown  # noqa: F401
        except ImportError:
            self.skipTest("optional Markdown package is not installed")
        text = converter.convert_html_to_markdown(f"<h2>Flow</h2>{self.MIRO_MACRO}")
        storage = renderer.render_storage(text)
        self.assertIn("uXjVExample=", storage)
        self.assertIn('data-card-appearance="embed"', storage)

    def test_page_link_becomes_a_text_reference(self) -> None:
        source = (
            '<p>See <ac:link ac:anchor="Setup"><ri:page ri:space-key="DOC" ri:content-title="Guide &amp; Notes" />'
            "<ac:link-body>the guide</ac:link-body></ac:link>.</p>"
        )
        self.assertEqual(
            converter.convert_html_to_markdown(source),
            'See the guide (Confluence page "Guide & Notes", space DOC, section Setup) .\n'.replace(") .", ")."),
        )
        same = '<p><ac:link><ri:page ri:space-key="DOC" ri:content-title="Guide" /></ac:link></p>'
        self.assertEqual(converter.convert_html_to_markdown(same), "Guide (Confluence page, space DOC)\n")

    def test_page_link_gets_a_title_based_url_when_the_site_is_known(self) -> None:
        source = (
            '<p><ac:link ac:anchor="Setup"><ri:page ri:space-key="DOC" ri:content-title="Guide &amp; Notes" />'
            "<ac:link-body>the guide</ac:link-body></ac:link></p>"
        )
        self.assertEqual(
            converter.convert_html_to_markdown(source, page_link_base="https://example.test/wiki/"),
            "the guide (https://example.test/wiki/display/DOC/Guide+%26+Notes, section Setup)\n",
        )

    def test_resolved_page_id_gives_an_exact_page_url(self) -> None:
        source = (
            '<p><ac:link><ri:page ri:space-key="DOC" ri:content-title="Guide" />'
            "<ac:link-body>the guide</ac:link-body></ac:link></p>"
        )
        self.assertEqual(
            converter.convert_html_to_markdown(
                source, page_link_base="https://example.test/wiki", page_ids={"DOC/Guide": "123"}
            ),
            "the guide (https://example.test/wiki/spaces/DOC/pages/123/Guide)\n",
        )
