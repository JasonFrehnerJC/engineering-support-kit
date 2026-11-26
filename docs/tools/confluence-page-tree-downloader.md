# Confluence Page-Tree Downloader

`scripts/download_confluence_children.py` downloads the child pages of a
Confluence page as Markdown files, plus an `index.md` that links them. Each
page is converted with the [Confluence export converter](confluence-export-converter.md).

## Requirements

- Python 3.9 or later.
- The Atlassian CLI, `acli`, on `PATH` and signed in to your Confluence site.
  The downloader runs `acli confluence page view` and never handles
  credentials or site addresses itself.
- `convert_confluence_export.py` in the same folder. To use the downloader
  outside a kit checkout, copy both files and record the kit commit.

## Usage

```bash
python3 download_confluence_children.py 123456789 --check
python3 download_confluence_children.py 123456789 --output docs/confluence-export
```

The argument is the numeric ID of the parent page. By default the downloader
fetches its direct children that are published, and writes them to
`./confluence-<parent-id>/`.

| Option | Effect |
| --- | --- |
| `--output DIR` | Destination folder. |
| `--recursive` | Include all descendants, not only direct children. |
| `--include-drafts` | Include draft pages you can access. |
| `--include-parent` | Also write the parent page itself. |
| `--profile NAME` | Converter cleanup profile: `tdd` (default), `generic`, or `system-doc`. |
| `--check` | Fetch and convert in memory; write nothing. |
| `--force` | Replace existing output files. Without it, any existing target stops the run. |

## Output

- One file per page named `<page id>-<title slug>.md`, for example
  `200-design-a.md`.
- Under each page's title, a line naming its Confluence source, page ID, and
  status.
- `index.md` with the parent's title, the download date and scope, and a link
  to every page, marking drafts and pages with conversion warnings.

The run ends with a summary:

```text
Parent: Design Docs (123456789)
Pages: 4 (1 draft)
Converted bodies: 4
Conversion warnings: 2
Output: docs/confluence-export
```

Warnings point at content to review by hand, such as Confluence macros with no
Markdown equivalent.

## Failure Behavior

The downloader exits with status 1 and writes nothing when `acli` is missing
or fails, a response is not valid JSON, a page has no storage body, or a target
file exists without `--force`. If Confluence reports more direct children than
the CLI returned, it stops instead of writing a partial tree, because
`acli page view` offers no way to fetch the rest.

## Use From Python

`main(argv, table_headers=..., text_only_link_markers=...)` passes a host's
table signatures and text-only link rules through to the converter.
`run_download(options, runner)` accepts a replacement for the `acli` call,
which is how the tests run without a network.

## Related

- [Confluence export converter](confluence-export-converter.md) does the
  page conversion and documents the profiles and output format.
- Tests: `tests/test_download_confluence_children.py` in the kit.
