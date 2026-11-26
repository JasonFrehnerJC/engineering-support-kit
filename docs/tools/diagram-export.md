# Mermaid Diagram Export

`scripts/diagram_export.py` renders titled Mermaid diagrams from Markdown
documents to SVG and PNG files, using a manifest that says which diagrams to
export and where. Files are rewritten only when their bytes change, so a
refresh produces no diff when nothing changed.

## Requirements

- Python 3.9 or later; the manifest commands use the standard library only.
- `refresh` needs Mermaid's command-line renderer, `mmdc`, on `PATH`:

  ```bash
  npm install -g @mermaid-js/mermaid-cli
  ```

The script is one self-contained file. You can use it from a kit checkout or
copy it on its own; if you copy it, record the kit commit it came from.

## Marking Diagrams

Give each diagram a `title` in Mermaid front matter. The title is how the
manifest finds it:

````markdown
```mermaid
---
title: Runtime Flow
---
flowchart LR
    Client --> Service
```
````

## Manifest

```json
{
  "systems": {
    "Payments": {
      "overview": "Docs/Payments/Overview.md",
      "output_dir": "Docs/Payments/Diagrams",
      "diagrams": [
        {"title": "Runtime Flow", "output_base": "runtime_flow"}
      ]
    }
  }
}
```

Each system names one overview document, an output folder, and the diagrams
to export. `output_base` is the file name without extension. Relative paths
resolve from the manifest's folder; `--root-prefix` (repeatable) makes paths
starting with that prefix resolve from the current directory instead.

## Commands

All commands take `--manifest PATH` before the command name.

| Command | Effect |
| --- | --- |
| `list` | List systems with their overview, output folder, and diagram count. |
| `check SYSTEM` | Show one system's title-to-file mapping. |
| `scaffold SYSTEM --overview PATH --output-dir PATH --title T --output-base B [--write]` | Add a system. Repeat `--title`/`--output-base` in pairs. Prints the new manifest unless `--write`. |
| `refresh SYSTEM [--format svg] [--format png] [--check]` | Render the system's diagrams (both formats by default). `--check` validates that every title exists and lists the outputs without rendering. |

```bash
python3 diagram_export.py --manifest diagrams.json refresh Payments
python3 diagram_export.py --manifest diagrams.json refresh Payments --format svg --check
```

`refresh` reports which files changed and which were unchanged. It stops
without writing when the system is not in the manifest, the overview is
missing, a configured title is not found, `mmdc` is missing, or `mmdc` fails.

## Use From Python

`refresh_system(manifest, system, renderer=...)` accepts a function in place of
`mmdc` that renders one source file to one output file and returns
`(exit_status, error_text)`. Hosts can also set `mmdc_hint`, the setup advice
shown when `mmdc` is missing. `extract_mermaid_blocks(markdown)` returns every
Mermaid block with its title.

## Related

- [Miro Mermaid helper](miro-mermaid-helper.md) keeps a diagram in sync with a
  Miro board instead of exporting image files.
- Tests: `tests/test_diagram_export.py` in the kit.
