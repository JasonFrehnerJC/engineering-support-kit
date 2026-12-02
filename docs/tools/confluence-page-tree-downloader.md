# Confluence Page-Tree Downloader

`scripts/download_confluence_children.py` downloads the child pages of a
Confluence page as Markdown files, plus an `index.md` that links them. Each
page is converted with the [Confluence export converter](confluence-export-converter.md).

## Requirements

- Python 3.9 or later.
- The Atlassian CLI, `acli`, on `PATH` and signed in to your Confluence site.
  The downloader runs `acli confluence page view` and never handles
  credentials or site addresses itself. Install and sign-in steps are in the
  [TDD flow example](../../examples/confluence-tdd-flow/README.md#set-up-acli).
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
| `--page-ids FILE` | JSON object mapping `"SPACE/Title"` to a numeric page id, such as `{"DOC/Guide": "123456789"}`. Links to those pages get exact `/spaces/KEY/pages/ID/Title` URLs. |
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
  Design A (200): 1 linked page(s) use title-based URLs; add them to --page-ids to pin: DOC/Guide
  Design A (200): 1 panel macro(s) lost their panel styling
Output: docs/confluence-export
```

Each warning names its page and what was flattened or dropped: page links
(text when the response gives no site address, title-based URLs until you
supply `--page-ids`), panel macros, other macros that may not have converted, attachment or user
references, and app macros that were dropped. Review those by hand.

## Pinning Page Links

Storage format names a linked page by space key and title. The downloader builds
Confluence's title-based `/display/KEY/Title` address from them, and lists each
unresolved pair in the warnings. `acli` cannot look a page up by title, so the
lookup is yours or your agent's: use an approved Atlassian connector or the
Confluence search to find each page's numeric id (it is in the page URL), write
them to a JSON file, and pass it with `--page-ids`. The kit holds no
credentials and makes no lookup itself.

## Failure Behavior

The downloader exits with status 1 and writes nothing when `acli` is missing
or fails, a response is not valid JSON, a page has no storage body, the `--page-ids` file is not a valid object of
`"SPACE/Title": numeric id`, or a target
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
