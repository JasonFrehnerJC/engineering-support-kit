# Template Heading Checks

`scripts/template_heading_layout.py` checks a document's headings against a
template's rules. It is read-only: you pass in the headings, it returns what is
wrong, and the caller decides how to report or fix it. Reading the document,
choosing the rule for a document type, and formatting results stay with the
caller.

## Requirements

- Python 3.9 or later.
- Standard library only. No file access or network.

The script is one self-contained file. You can use it from a kit checkout or
copy it on its own; if you copy it, record the kit commit it came from.

## Usage

The checks are a Python library; there is no command line. Pass heading text in
document order, without the `#` markers:

```python
from template_heading_layout import check_heading_layout, check_heading_order

headings = ["Overview", "Status", "Items", "Item 1", "Item 2"]
```

## `check_heading_order`

Checks that required sections exist, appear in order, and that optional
closing sections come after them.

```python
missing, out_of_order, early_tail = check_heading_order(
    headings,
    required=("Overview", "Status", "Items"),
    optional_tail=("Appendix", "Notes"),
)
```

It returns three values:

| Value | Meaning |
| --- | --- |
| `missing` | Required headings that do not appear, in `required` order. |
| `out_of_order` | `True` when the present required headings are not in `required` order. Only each heading's first occurrence counts. |
| `early_tail` | Optional tail headings that appear before any present required heading. |

Tail headings are checked only when at least one required heading is present.

## `check_heading_layout`

Checks documents that hold repeated entries, either under one container
heading (such as `Items`) or as direct headings that match a pattern (such as
`Item 1`, `Item 2`).

```python
issues = check_heading_layout(
    headings,
    container_headings=("Items", "Entries"),
    direct_heading_patterns=(r"Item \d+",),
    preamble_headings=("Overview", "Status"),
)
```

| Parameter | Meaning |
| --- | --- |
| `container_headings` | Headings that hold the entries. At most one should appear. |
| `direct_heading_patterns` | Regular expressions matched at the start of a heading. Matches count as entries. |
| `preamble_headings` | Introductory headings that must come before the first container or entry. |

It returns a tuple of issue codes, empty when the layout is valid:

| Code | Meaning |
| --- | --- |
| `missing_content` | No container heading and no heading matching a pattern. |
| `multiple_containers` | More than one container heading. |
| `late_preamble` | A preamble heading appears after the first container or entry. |

The codes are stable, so callers can map them to their own messages.

## Example

```python
headings = ["Item 1", "Overview", "Items", "Entries", "Overview"]
check_heading_layout(
    headings,
    container_headings=("Items", "Entries"),
    direct_heading_patterns=(r"Item \d+",),
    preamble_headings=("Overview",),
)
# ("multiple_containers", "late_preamble")
```

## Related

- [Template conformance check](template-conformance-check.md): scans files and
  reports these checks per document family.
- Tests: `tests/test_template_heading_layout.py` in the kit.
