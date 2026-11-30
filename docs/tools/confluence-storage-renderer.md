# Confluence Storage Renderer

`scripts/markdown_to_confluence_storage.py` renders Markdown as Confluence
storage format, the XHTML that Confluence's API stores for a page. It runs
offline and returns a string: it never reads or writes files and never talks
to Confluence. Publishing, page IDs, and draft tracking stay with the caller.

## Requirements

- Python 3.9 or later.
- The `Markdown` package, pinned in `scripts/requirements-confluence-storage.txt`:

  ```bash
  python3 -m pip install Markdown==3.8.2
  ```

  Install it in an isolated environment. It is imported only when rendering,
  so `validate_storage` works without it.

The script is one self-contained file. You can use it from a kit checkout or
copy it on its own; if you copy it, record the kit commit it came from.

## Usage

The renderer is a Python library; it has no command line.

```python
from markdown_to_confluence_storage import ConversionError, render_storage

try:
    body = render_storage(markdown_text, existing_storage=current_page_storage)
except ConversionError as error:
    print(f"Cannot render: {error}")
```

`render_storage` validates its own output and raises `ConversionError` for bad
directives or output that is not well-formed XML.

### `render_storage` parameters

| Parameter | Default | Effect |
| --- | --- | --- |
| `filtered` | required | Markdown, after the caller removed its own workflow metadata. |
| `strip_leading_h1` | `True` | Drop a leading `# Title` line, since Confluence shows the page title separately. |
| `existing_storage` | `None` | The page's current storage. Lets the renderer keep native elements (see below). |
| `promote_headings` | `False` | Shift headings up one level (`##` → `<h1>`). |
| `task_table` | `None` | A `TaskTableSpec` that turns on task-table handling. |
| `default_assignee_account_id` | `None` | Atlassian account id to put in empty task-table assignee cells. |
| `replace_task_assignees` | `False` | Replace every task assignee with the default (requires the id above). |

`validate_storage(body)` checks that storage is well-formed XML, accepting
HTML named entities such as `&nbsp;`. It raises `ConversionError` otherwise.

## Markdown Features

Standard Markdown plus tables, fenced code, and Markdown inside HTML blocks.
Some constructs become Confluence macros:

| Markdown | Confluence result |
| --- | --- |
| Fenced code block (```` ```python ````) | `code` macro with that language (`text` when none). Code is never altered by later steps. |
| `> NOTE: text` (also `INFO:`, `WARNING:`, `ERROR:`) | `note`, `info`, `note`, or `warning` panel. Every paragraph in the quote needs a label. |
| `<details><summary>Title</summary>…</details>` | `expand` macro with that title. |
| A `## Contents` heading followed by a list of `#anchor` links | `toc` macro (replaces the hand-written list). |
| A paragraph that holds only a Miro board link | Embedded Miro board (Confluence embed card). |
| Raw `<br>` or `<hr>` | Self-closed `<br />` / `<hr />`. |
| Tag-like prose such as `List<Node>` or `<placeholder>` outside code | Escaped to `&lt;`; names that are not HTML or `ac:`/`ri:` elements are never treated as markup. |

## Directives

Directives are HTML comments on their own line, so they stay invisible in
other Markdown viewers. Attribute values use `key=value` or `key:value`, with
or without quotes. A directive indented under a list item stays in that item.
Directives inside fenced code are ignored.

### Table of contents

```markdown
<!-- confluence:TOC: heading=2,3 -->
```

`heading=<min>,<max>` limits the levels (1–6; default `1,6`).

### Miro board

```markdown
<!-- confluence:miro: boardId="uXjVExample=" view:diagram focusWidget="3458764" -->
```

| Attribute | Values |
| --- | --- |
| `boardId` | Required. The board id from its URL. |
| `view` | `board` (default) or `diagram`. `diagram` requires `focusWidget`. |
| `focusWidget` | Widget id to open on. Only with `view=diagram`. |
| `focusMode` | `true` or `false`. Requires `focusWidget`. Applies only to an existing Miro macro kept from `existing_storage`; new boards render as embed cards, which take no embed mode. |
| `sourceSha256` | Ignored. Lets a sync tool record what it exported. |

`confluence:mire:` is accepted as an alias for `confluence:miro:`.

### Table layout

Place the directive directly above a Markdown table:

```markdown
<!-- confluence:table: layout=wide width=1200 columns=20,50,30 -->

| Option | Meaning | Default |
| --- | --- | --- |
| mode | Run mode | fast |
```

| Attribute | Values |
| --- | --- |
| `kind` | `general` (default) or `tasks` (needs a `task_table` spec). |
| `layout` | `default`, `center` (default), `wide`, or `full-width`. |
| `width` | Table width in pixels (positive integer). |
| `columns` | Comma-separated column widths in percent; must total 100 and match the column count. |
| `preserveAssignees` | `true` (default) or `false`; `kind=tasks` only. |

### Omit region

Keep repository-only content out of the published page:

```markdown
<!-- confluence:omit:start reason="Editable Mermaid source for Miro diagram" -->
…content kept in the repository only…
<!-- confluence:omit:end -->
```

Everything between the markers is removed before rendering. `reason` is
optional. Markers inside fenced code are left alone; nested, unmatched, or
unclosed markers raise `ConversionError`. `strip_omit_regions(markdown)`
returns the stripped Markdown with the number of regions and their reasons, for
hosts that report them. The [Miro Mermaid helper](miro-mermaid-helper.md)
writes these regions around the source of each bound diagram.

### Inline comment

Re-anchor a Confluence inline comment to text in the new body:

```markdown
<!-- confluence:inline-comment: ref="a1b2c3" target="retry budget" -->
```

`ref` is the comment's marker id from the page; `target` is text that must
appear exactly once in the rendered body. Add `occurrence=2` (or any positive
number) to anchor a repeated phrase. Each `ref` may appear once.

## Keeping Existing Page Content

Pass the page's current storage as `existing_storage` to keep what Markdown
cannot express:

- inline-comment markers whose target text is still present;
- existing Miro macros and the layout and width of existing embed cards;
- task-table assignees (with a `task_table` spec).

## Task Tables

Task tables are off unless the caller passes a spec:

```python
from markdown_to_confluence_storage import TaskTableSpec, render_storage

spec = TaskTableSpec(
    headers=("Number", "Description", "Assignee", "Status"),
    assignee_column=2,
    key_column=0,
    width=1262,
    columns=(8, 64, 14, 14),
)
body = render_storage(markdown_text, existing_storage=current, task_table=spec)
```

A table whose leading headers equal `headers` gets the spec's layout. Each
row's assignee is carried over from the existing page by matching its
`key_column` cell (for example the task number), so inserting or reordering
rows keeps each assignee with its task. An empty assignee cell with nothing to
carry over gets `default_assignee_account_id` when one is given; an assignee
already written in the Markdown is kept. Without a spec, no table is a task
table and a `kind=tasks` directive is an error.

## Limits

- The renderer covers the Markdown and macros listed here. Other Confluence
  macros are kept only if they arrive through `existing_storage` handling.
- An inline-comment target must be plain text in the output; text that spans
  formatting or appears inside a link address cannot be anchored.
- Source containing the private-use characters U+E000 or U+E001 is rejected;
  the renderer uses them internally.

## Related

- [Confluence export converter](confluence-export-converter.md) goes the other
  way, from a Confluence export to Markdown.
- Tests: `tests/test_markdown_to_confluence_storage.py` in the kit.
