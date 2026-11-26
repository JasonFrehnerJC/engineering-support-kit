from __future__ import annotations

import contextlib
import html
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "miro_mermaid_helper.py"


def load_module():
    spec = importlib.util.spec_from_file_location("miro_mermaid_helper", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mod = load_module()


SAMPLE = """# Demo TDD

## Architecture

### Runtime Flow

```mermaid
flowchart LR
    Client[Client & UI] --> Service[Service]
```
"""

WIDGET_URL = "https://miro.com/app/board/uXjExample=/?focusWidget=3458764512345678901"
LIVE_SOURCE = "flowchart LR\n    A --&gt; B"
LIVE_WIDGET = (
    '<foreignObject id="original" data-miro-id="3458764512345678901" data-type="diagram" '
    'data-title="Board title" x="-177" y="431.5" width="1560" height="880" '
    f'data-rendered-bounds="0 0 1560 880">{LIVE_SOURCE}</foreignObject>'
)


class MiroMermaidHelperTests(unittest.TestCase):
    def test_prepare_selects_by_heading_and_escapes_canvas_svg(self) -> None:
        selection = mod.select_mermaid_block(SAMPLE, heading="Runtime Flow")

        packet = mod.prepare_packet(selection, source_path="Demo.md")

        self.assertEqual(packet["operation"], "create")
        self.assertEqual(packet["diagramTitle"], "Runtime Flow")
        self.assertIsNone(packet["miroUrl"])
        self.assertIn('data-type="diagram"', packet["svg"])
        self.assertIn('data-title="Runtime Flow"', packet["svg"])
        self.assertIn("Client &amp; UI", packet["svg"])
        self.assertIn("--&gt;", packet["svg"])

    def test_bind_adds_directive_and_hides_mermaid_source_from_confluence(self) -> None:
        selection = mod.select_mermaid_block(SAMPLE, heading="Runtime Flow")

        updated = mod.bind_markdown(
            SAMPLE,
            selection,
            "https://miro.com/app/board/uXjExample=/?moveToWidget=3458764512345678901",
        )

        self.assertIn(
            '<!-- confluence:miro: boardId="uXjExample=" view:diagram '
            'focusWidget="3458764512345678901" focusMode:true -->',
            updated,
        )
        self.assertIn('<!-- confluence:omit:start reason="Editable Mermaid source for Miro diagram" -->', updated)
        self.assertIn("```mermaid", updated)
        self.assertEqual(updated.count("confluence:miro"), 1)
        self.assertEqual(updated.count("confluence:omit:start"), 1)
        self.assertEqual(updated.count("confluence:omit:end"), 1)

    def test_bind_is_idempotent_and_prepare_refreshes_existing_widget(self) -> None:
        first_selection = mod.select_mermaid_block(SAMPLE, heading="Runtime Flow")
        bound = mod.bind_markdown(
            SAMPLE,
            first_selection,
            "https://miro.com/app/board/uXjExample=/?focusWidget=3458764512345678901",
        )
        second_selection = mod.select_mermaid_block(bound, heading="Runtime Flow")

        rebound = mod.bind_markdown(
            bound,
            second_selection,
            "https://miro.com/app/board/uXjExample=/?focusWidget=3458764512345678901",
        )
        packet = mod.prepare_packet(second_selection, source_path="Demo.md", live_svg=f"<svg>{LIVE_WIDGET}</svg>")

        self.assertEqual(rebound, bound)
        self.assertEqual(packet["operation"], "update")
        self.assertEqual(packet["boardId"], "uXjExample=")
        self.assertEqual(packet["widgetId"], "3458764512345678901")
        self.assertEqual(packet["miroUrl"], "https://miro.com/app/board/uXjExample=/")
        widget = ET.fromstring(packet["svg"])[0]
        self.assertEqual(widget.get("data-miro-id"), "3458764512345678901")
        self.assertEqual(widget.get("x"), "-177")
        self.assertEqual(widget.get("y"), "431.5")
        self.assertEqual(widget.get("width"), "1560")
        self.assertEqual(widget.get("height"), "880")
        self.assertEqual(widget.get("data-title"), "Board title")
        self.assertNotIn("data-rendered-bounds", widget.attrib)
        self.assertEqual(widget.text, second_selection.source)
        self.assertIs(packet["sourceMatchesLive"], False)

    def test_prepare_keeps_the_ancestor_frame_and_removes_unrelated_widgets(self) -> None:
        bound = mod.bind_markdown(SAMPLE, mod.select_mermaid_block(SAMPLE, index=1), WIDGET_URL)
        selection = mod.select_mermaid_block(bound, index=1)
        matching_widget = LIVE_WIDGET.replace(LIVE_SOURCE, f"\n{html.escape(selection.source)}\n")
        live = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 3840 2160">'
            '<g data-frame="Architecture" data-miro-id="987" transform="translate(420,600)">'
            '<rect data-type="frame" x="0" y="0" width="3000" height="1300" fill="#fff"/>'
            '<text data-miro-id="unrelated">Keep on the board</text>' + matching_widget + '</g>'
            '<rect data-miro-id="outside"/></svg>'
        )

        packet = mod.prepare_packet(selection, source_path="Demo.md", live_svg=live)
        root = ET.fromstring(packet["svg"])
        frame, = root
        background, widget = frame
        self.assertEqual(root.get("viewBox"), "0 0 3840 2160")
        self.assertEqual(frame.get("data-miro-id"), "987")
        self.assertEqual(frame.get("transform"), "translate(420,600)")
        self.assertEqual(background.get("data-type"), "frame")
        self.assertEqual(widget.get("x"), "-177")
        self.assertIs(packet["sourceMatchesLive"], True)

    def test_prepare_cli_fails_for_missing_or_wrong_live_widget(self) -> None:
        bound = mod.bind_markdown(SAMPLE, mod.select_mermaid_block(SAMPLE, index=1), WIDGET_URL)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "Demo.md"
            source.write_text(bound, encoding="utf-8")
            snapshot = Path(folder) / "canvas.svg"
            snapshot.write_text('<svg><rect data-miro-id="wrong"/></svg>', encoding="utf-8")
            args = ["prepare", str(source), "--index", "1"]
            for extra, expected in [([], "--live-svg"), (["--live-svg", str(snapshot)], "contains 0 items")]:
                with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit):
                    mod.main([*args, *extra])
                self.assertIn(expected, stderr.getvalue())

            snapshot.write_text(f"<svg>{LIVE_WIDGET.replace(LIVE_SOURCE, '')}</svg>", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit):
                mod.main([*args, "--live-svg", str(snapshot)])
            self.assertIn("missing its Mermaid source", stderr.getvalue())

            snapshot.write_text(f"<svg>{LIVE_WIDGET}</svg>", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(mod.main([*args, "--live-svg", str(snapshot), "--format", "svg"]), 0)
            self.assertEqual(ET.fromstring(stdout.getvalue())[0].get("x"), "-177")

    def test_select_by_front_matter_title(self) -> None:
        markdown = """```mermaid
---
title: Purchase Flow
---
sequenceDiagram
    A->>B: Purchase
```
"""

        selection = mod.select_mermaid_block(markdown, title="Purchase Flow")

        self.assertEqual(selection.title, "Purchase Flow")
        self.assertEqual(selection.index, 1)

    def test_bind_requires_a_focused_widget_url(self) -> None:
        selection = mod.select_mermaid_block(SAMPLE, heading="Runtime Flow")

        with self.assertRaisesRegex(ValueError, "focusWidget or moveToWidget"):
            mod.bind_markdown(SAMPLE, selection, "https://miro.com/app/board/uXjExample=/")

    def test_prepare_accepts_an_explicit_destination_board(self) -> None:
        selection = mod.select_mermaid_block(SAMPLE, heading="Runtime Flow")

        packet = mod.prepare_packet(
            selection,
            source_path="Demo.md",
            board_url="https://miro.com/app/board/uXjDestination=/",
        )

        self.assertEqual(packet["operation"], "create")
        self.assertEqual(packet["boardId"], "uXjDestination=")
        self.assertEqual(packet["miroUrl"], "https://miro.com/app/board/uXjDestination=/")

    def test_mermaid_inside_an_unrelated_omit_region_fails_closed(self) -> None:
        markdown = SAMPLE.replace(
            "```mermaid",
            '<!-- confluence:omit:start reason="Other private content" -->\n```mermaid',
        ).replace("```\n", "```\n<!-- confluence:omit:end -->\n", 1)

        with self.assertRaisesRegex(ValueError, "already inside a different Confluence omit region"):
            mod.select_mermaid_block(markdown, heading="Runtime Flow")

    def test_ambiguous_heading_fails_closed(self) -> None:
        markdown = SAMPLE + "\n" + SAMPLE

        with self.assertRaisesRegex(ValueError, "matched 2 Mermaid blocks"):
            mod.select_mermaid_block(markdown, heading="Runtime Flow")

    def test_line_and_hash_scope_the_handoff_to_one_diagram(self) -> None:
        second = SAMPLE.replace("Client & UI", "Second client")
        markdown = SAMPLE + "\n" + second
        line = markdown[:markdown.rindex("```mermaid")].count("\n") + 1
        selection = mod.select_mermaid_block(markdown, line=line)
        packet = mod.prepare_packet(selection, source_path="Demo.md")
        self.assertEqual(selection.index, 2)
        self.assertIn("Second client", selection.source)

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "Demo.md"
            source.write_text(markdown, encoding="utf-8")
            args = [str(source), "--line", str(line), "--source-sha256", packet["sourceSha256"]]
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(mod.main(["check", *args]), 0)
            self.assertIn(packet["sourceSha256"], stdout.getvalue())

            edited = markdown.replace("Second client", "Changed client")
            source.write_text(edited, encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as error:
                mod.main([
                    "bind", *args, "--write",
                    "--miro-url", "https://miro.com/app/board/uXjExample=/?focusWidget=3458764512345678901",
                ])
            self.assertEqual(error.exception.code, 2)
            self.assertIn("Selected Mermaid source has changed", stderr.getvalue())
            self.assertEqual(source.read_text(encoding="utf-8"), edited)

    def test_inspect_and_update_recognize_details_wrapped_binding(self) -> None:
        directive = (
            '<!-- confluence:miro: boardId="uXjExample=" view:diagram '
            'focusWidget="3458764512345678901" focusMode:true -->'
        )
        markdown = SAMPLE.replace(
            "```mermaid",
            f"{directive}\n\n<details>\n<summary>Mermaid source — runtime flow</summary>\n\n```mermaid",
        ) + "\n</details>\n\n" + SAMPLE
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Demo.md"
            path.write_text(markdown, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(mod.main(["inspect", str(path)]), 0)
        inspected = json.loads(stdout.getvalue())
        self.assertIsNone(inspected["bindingError"])
        self.assertEqual(inspected["markdown"], markdown)
        line = markdown[:markdown.index("```mermaid")].count("\n") + 1
        selection = mod.select_mermaid_block(markdown, line=line)
        self.assertEqual(inspected["bindings"][str(line)], {
            "boardId": "uXjExample=", "widgetId": "3458764512345678901", "syncStatus": "unknown",
            "sourceSha256": selection.source_sha256,
        })
        unlinked_line = markdown[:markdown.rindex("```mermaid")].count("\n") + 1
        self.assertEqual(inspected["unlinked"], {str(unlinked_line): selection.source_sha256})

        packet = mod.prepare_packet(selection, source_path="Demo.md")
        self.assertEqual(packet["operation"], "update")
        updated = mod.bind_markdown(
            markdown, selection, "https://miro.com/app/board/uXjExample=/?focusWidget=3458764512345678902",
        )
        self.assertEqual(updated, markdown.replace("3458764512345678901", "3458764512345678902"))

    def test_sync_status_tracks_verified_source_through_local_edits_and_resync(self) -> None:
        url = "https://miro.com/app/board/uXjExample=/?focusWidget=3458764512345678901"
        selection = mod.select_mermaid_block(SAMPLE, index=1)
        markdown = mod.bind_markdown(SAMPLE, selection, url)

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Demo.md"
            path.write_text(markdown, encoding="utf-8")
            args = ["bind", str(path), "--index", "1", "--miro-url", url, "--write"]

            def status() -> str:
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(mod.main(["inspect", str(path)]), 0)
                return next(iter(json.loads(stdout.getvalue())["bindings"].values()))["syncStatus"]

            self.assertEqual(status(), "unknown")
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                mod.main([*args, "--record-sync"])
            self.assertEqual(path.read_text(encoding="utf-8"), markdown)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mod.main([*args, "--record-sync", "--source-sha256", selection.source_sha256]), 0)
            self.assertEqual(status(), "current")

            synced = path.read_text(encoding="utf-8")
            edited = synced.replace("Client & UI", "Updated client")
            path.write_text(edited, encoding="utf-8")
            self.assertEqual(status(), "changed")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mod.main(args), 0)
            self.assertEqual(status(), "changed")

            changed = mod.select_mermaid_block(edited, index=1)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mod.main([*args, "--record-sync", "--source-sha256", changed.source_sha256]), 0)
            self.assertEqual(status(), "current")
            self.assertEqual(path.read_text(encoding="utf-8"), edited.replace(selection.source_sha256, changed.source_sha256))


if __name__ == "__main__":
    unittest.main()
