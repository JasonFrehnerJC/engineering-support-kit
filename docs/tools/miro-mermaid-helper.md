# Miro Mermaid Helper

`scripts/miro_mermaid_helper.py` keeps a Mermaid diagram in repository
Markdown connected to its copy on a Miro board, so the published Confluence
page can show the Miro board while the Markdown keeps the editable source.

The helper never calls Miro. An agent with Miro's Canvas Composer connector
does the board work; the helper prepares what the agent sends and records what
comes back.

## Requirements

- Python 3.9 or later.
- Standard library only. No network access or credentials.
- To create or update boards: an agent with access to Miro's Canvas Composer
  connector (`create_from_svg`, `read_as_svg`, `update_from_svg`). Some
  clients expose them with a `canvas_` prefix, such as `canvas_create_from_svg`,
  and the connector asks the agent to load its composer skill
  (`canvas_get_canvas_composer_skill`) before the first create or update.

The script is one self-contained file. You can use it from a kit checkout or
copy it on its own; if you copy it, record the kit commit it came from.

## Workflow

1. **Pick a diagram.** Every command selects exactly one fenced `mermaid`
   block with one of `--title` (the block's front-matter `title`),
   `--heading` (the nearest Markdown heading), `--index` (1-based), or `--line`
   (the line of the opening fence).
2. **Prepare.** `prepare` prints a JSON packet. For a new diagram it holds an
   SVG wrapping the Mermaid source; the agent passes it to `create_from_svg` on
   the board given by `--board-url`.
3. **Bind.** The agent gets back a board URL with `focusWidget` (or
   `moveToWidget`). `bind --miro-url ...` records it in the Markdown. Without
   `--write` it prints a unified diff.
4. **Update later.** For a bound diagram, the agent reads the widget with
   `read_as_svg`, saves the snapshot, and runs `prepare --live-svg snapshot.svg`.
   The packet's SVG replaces only that widget's Mermaid source, keeping its
   position and frame, for `update_from_svg`.

```bash
python3 miro_mermaid_helper.py check design.md --heading "Runtime Flow"
python3 miro_mermaid_helper.py prepare design.md --heading "Runtime Flow" \
  --board-url "https://miro.com/app/board/uXjVExample=/"
python3 miro_mermaid_helper.py bind design.md --heading "Runtime Flow" \
  --miro-url "https://miro.com/app/board/uXjVExample=/?focusWidget=3458764512345678901" --write
```

## What `bind` Writes

````markdown
<!-- confluence:miro: boardId="uXjVExample=" view:diagram focusWidget="3458764512345678901" focusMode:true -->

<!-- confluence:omit:start reason="Editable Mermaid source for Miro diagram" -->
```mermaid
flowchart LR
    A --> B
```
<!-- confluence:omit:end -->
````

The [Confluence storage renderer](confluence-storage-renderer.md) turns the
directive into an embedded Miro board and drops the omit region, so the page
shows the board, not the source. Re-binding an already wrapped block only
updates the directive. Older `<details>` "Mermaid source" wrappers are
recognized and kept.

## Commands

| Command | Purpose | Key options |
| --- | --- | --- |
| `check FILE` | Show the selection and any existing binding as JSON; changes nothing. | Selector. |
| `prepare FILE` | Print the create or update packet. | Selector, `--board-url`, `--live-svg`, `--format json\|svg`, `--source-sha256`. |
| `bind FILE` | Record the returned widget in the Markdown. | Selector, `--miro-url`, `--write`, `--record-sync`, `--source-sha256`. |
| `inspect FILE` | Print every Mermaid block with its binding and sync status. | none |

`--source-sha256` makes a command fail if the selected diagram changed since
the packet was prepared. `bind --record-sync` (which requires it) stores that
hash in the directive as `sourceSha256`, so later checks can report whether
the board is `current` or `changed` relative to the Markdown.

Errors print a message and exit with status 2: an ambiguous or missing
selection, a URL that is not `https://miro.com/app/board/...`, a binding for a
different board, an incomplete omit wrapper, or a live SVG that does not hold
exactly one matching Mermaid widget.

## Example

[examples/confluence-miro-roundtrip](../../examples/confluence-miro-roundtrip/README.md)
runs this helper with the Confluence tools on fixtures, with the connector
calls marked as agent steps.

## Related

- [Confluence storage renderer](confluence-storage-renderer.md): renders the
  `confluence:miro` directive and drops `confluence:omit` regions.
- Tests: `tests/test_miro_mermaid_helper.py` in the kit.
