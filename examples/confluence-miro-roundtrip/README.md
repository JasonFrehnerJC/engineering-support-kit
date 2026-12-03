# Confluence And Miro Round Trip

An illustrative, non-authoritative walkthrough that uses every Confluence and
Miro tool in the kit on fixtures. It runs offline, writes only to a temporary
folder, and never contacts Confluence, Miro, or `acli`.

```bash
python3 examples/confluence-miro-roundtrip/run_example.py
```

Needs Python 3.9 or later. Step 4 also needs `Markdown==3.8.2` and is skipped
with a message when it is missing.

## Steps

| Step | Tool | Fixture | Result |
| --- | --- | --- | --- |
| 1 | [Export converter](../../docs/tools/confluence-export-converter.md) | `fixtures/sample-export.html` | First-pass Markdown with a table and a Mermaid block. |
| 2 | [Page-tree downloader](../../docs/tools/confluence-page-tree-downloader.md) | `fixtures/pages.json` | One page plus `index.md`; the draft child is skipped. A fake runner stands in for `acli`. |
| 3 | [Miro helper](../../docs/tools/miro-mermaid-helper.md) | `fixtures/design.md`, `fixtures/live-snapshot.svg` | `check`, `prepare` (create), `bind`, `prepare --live-svg` (update), `inspect`. |
| 4 | [Storage renderer](../../docs/tools/confluence-storage-renderer.md) | the bound `design.md` | Storage XHTML with a contents macro, a wide table, and an embedded Miro board; the Mermaid source is dropped. |

## Agent Steps

The Miro helper never calls Miro. In step 3 an agent with the Miro connector
does three things; the example replaces them with canned answers.

1. Send the create packet's `svg` to `canvas_create_from_svg` for the board in
   `--board-url`. Load the connector's composer skill first.
2. Pass the returned board URL, which has `focusWidget`, to `bind --miro-url`.
3. Later, read the widget with `canvas_read_as_svg`, save the snapshot, run
   `prepare --live-svg`, and send the packet to `canvas_update_from_svg`.

## Real Use

Replace the fake runner with `acli` (signed in), the canned URL with the
connector's reply, and the fixtures with project documents. Publishing the
storage output to Confluence is the caller's job, and it needs human review
first. Hosts and IDs here are placeholders.
