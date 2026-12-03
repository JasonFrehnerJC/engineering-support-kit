# Confluence Export Converter

`scripts/convert_confluence_export.py` turns a Confluence page export into a
first-pass Markdown file. It handles the multipart "Word" `.doc` export (which
is really MIME HTML with embedded images) as well as plain HTML documents and
fragments.

The output is a starting point for a project document, not a finished one:
review it before promoting it into project-owned docs.

## Requirements

- Python 3.9 or later.
- Standard library only. No network access, credentials, or project contract.

The script is one self-contained file. You can run it from a kit checkout or
copy it on its own; if you copy it, record the kit commit it came from.

## Usage

```bash
python3 convert_confluence_export.py export.doc
```

This writes `export.md` next to the input and, when the export embeds images,
an `export.assets/` folder beside it. It refuses to overwrite an existing
output file unless you pass `--force`.

Preview without writing anything:

```bash
python3 convert_confluence_export.py export.doc --check
```

Print the Markdown instead of writing a file:

```bash
python3 convert_confluence_export.py export.doc --stdout
```

## Options

| Option | Effect |
| --- | --- |
| `--output PATH` | Write to `PATH` instead of `<input>.md`. Images go to `<output stem>.assets/`. |
| `--stdout` | Print the Markdown to standard output; write no files. |
| `--force` | Replace an existing output file. |
| `--check` | Detect, convert in memory, and print the report; write nothing. |
| `--report` | Also print the conversion report (to standard error with `--stdout`). |
| `--profile NAME` | Cleanup profile: `generic` (default), `tdd`, or `system-doc`. |
| `--generate-contents` | Insert a `## Contents` section when one is missing. |
| `--no-generate-contents` | Never insert one, even if the profile would. |

### Profiles

| Profile | Conversion note | Contents section | Use for |
| --- | --- | --- | --- |
| `generic` | yes | no | Most pages. |
| `tdd` | yes | yes | Design documents that benefit from a contents list. |
| `system-doc` | no | no | Pages that become system documentation directly. |

All profiles remove Confluence's anchor-link table of contents, tidy list
spacing, convert fenced diagrams that start with a Mermaid keyword into
`mermaid` blocks, and rebuild tables that Confluence flattened into `|` lines.

### Report

`--check` and `--report` print:

```text
Input: export.doc
Output: export.md
Detected format: confluence-multipart
Profile: generic
Headings: 12
Tables: 3
Mermaid blocks: 1
Extracted images: 2
Rewritten image refs: 2
Unresolved local image refs: 0
Warnings: none
```

`Detected format` is `confluence-multipart`, `html-document`, or
`html-fragment`. Warnings flag leftovers worth a manual look, such as stray
bullet markers, anchor-link remnants, or a diagram-like block that was not
recognized as Mermaid.

## What the Output Looks Like

- Headings, paragraphs, lists (including nested lists), tables, links, inline
  code, and code blocks become their Markdown forms. The page's first heading
  is the only `#` heading; later top-level headings become `##`.
- Code keeps its indentation. A code block that contains backticks gets a
  longer fence, so it cannot end early.
- Body text that Markdown would misread is escaped. A paragraph that starts
  with `# `, `1. `, `- `, or `>`, or a line of `---`, stays plain text.
- Table cells cannot hold Markdown blocks. Lists, headings, paragraphs, and
  code inside a cell become lines joined with `<br>`, and a literal `|` is
  escaped as `\|`.
- Links render as `text (url)`. Links to the page's own anchors (`#id-...`)
  render as their text only.
- A Miro for Confluence embed becomes `<!-- confluence:miro: boardId="..." -->`,
  which the [storage renderer](confluence-storage-renderer.md) turns back into
  an embed. Only the board id is kept; the embed's access token and HTML are
  never copied. Other app macros are dropped.
- A link to another Confluence page, as storage format writes it, names the
  page by space and title. Without a site address it becomes text such as
  `Label (Confluence page, space KEY, section Anchor)`. With
  `convert_html_to_markdown(..., page_link_base="https://example.atlassian.net/wiki")`,
  which the page-tree downloader passes from the page's own site, it becomes
  `Label (https://example.atlassian.net/wiki/display/KEY/Title, section Anchor)`.
  That is Confluence's legacy title-based address; it is built from the title
  and not checked against the site. Pass `page_ids={"KEY/Title": "123"}` to use
  the exact `/spaces/KEY/pages/123/Title` address for pages you have resolved.
- Embedded images are saved to the assets folder and linked relatively. Remote
  images stay as Markdown image links and are not downloaded.
- With a conversion-note profile, a `> NOTE:` line under the title says the
  file is a first-pass conversion.

## Use From Python

A host tool can call the converter with its own rules, keeping
project-specific values out of the kit:

```python
from convert_confluence_export import main

exit_code = main(
    ["export.doc", "--stdout"],
    # Header rows that identify flattened tables when columns are ambiguous.
    table_headers=[("Name", "Value"), ("Number", "Description", "Assignee", "Status")],
    # URL substrings whose links should render as their text only.
    text_only_link_markers=["wiki.example.test/spaces/"],
)
```

`main` returns `0` on success and `1` on a conversion error (the message is
printed to standard error). For lower-level use,
`convert_html_to_markdown(html, text_only_link_markers=())` converts an HTML
string without the cleanup profiles or file handling.

## Limits

- The output is first-pass Markdown. Expect to review lists that Confluence
  exported as plain paragraphs, complex tables, and macros with no Markdown
  equivalent.
- A code block inside a table cell loses its indentation, because a Markdown
  cell cannot hold a code block.
- The converter never fetches anything. Remote images and linked pages are
  left as links.

## Related

- [Confluence storage renderer](confluence-storage-renderer.md) turns Markdown
  back into Confluence storage format.
- Tests: `tests/test_convert_confluence_export.py` in the kit.
