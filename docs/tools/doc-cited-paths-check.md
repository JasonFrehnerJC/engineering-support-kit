# Cited Paths Check

`scripts/doc_cited_paths_check.py` checks that files cited in Markdown
documents still exist. It is read-only and standard library only.

You supply a regular expression that matches a cited path. The tool finds every
match in each document, resolves it against the repository root, and reports the
ones that are missing. There is no default pattern, because a guess would flag
URLs and prose.

## Requirements

- Python 3.9 or later. Standard library only. No network access.

## Usage

```bash
python3 doc_cited_paths_check.py \
  --pattern 'src/[A-Za-z0-9_./-]+\.(?:py|json)\b' docs
python3 doc_cited_paths_check.py --config cited.json          # uses default_docs
python3 doc_cited_paths_check.py --pattern PATTERN --root /path/to/repo docs/guide.md
```

Documents can be files, folders (every `*.md` below), or globs (quote them).
Citations resolve against `--root`, which defaults to the Git top level, so the
result does not depend on where you run it.

| Exit | Meaning |
| --- | --- |
| 0 | No missing citations. |
| 1 | Missing citations, listed as `document:line: path`. |
| 2 | Bad usage: no pattern, a bad regular expression, a document that does not exist or cannot be read, an invalid config. |

## Skipping on purpose

A citation is counted as skipped, not missing, when:

- its line, or the nearest heading above it, contains a skip term. The defaults
  are `branch`, `deleted`, and `removed`; `--skip-term` replaces them. Terms are
  matched as lowercase substrings, so `undeleted` also matches `deleted`;
- or the document contains the skip marker, `<!-- cited-paths-check: skip -->`
  by default (`--skip-marker` changes it).

Two behaviors to know:

- any line that starts with `#` counts as a heading, even inside a code fence;
- a path repeated on one line counts once.

## Config

```json
{
  "citation_pattern": "src/[A-Za-z0-9_./-]+\\.(?:py|json)\\b",
  "default_docs": ["docs/*.md"],
  "skip_terms": ["branch", "deleted", "removed", "legacy"],
  "skip_marker": "<!-- cited-paths-check: skip -->"
}
```

Command-line options override the config. A pattern with capture groups is fine:
the whole match is the path.

## What it cannot prove

It checks that a file exists, not that the document describes it correctly. A
renamed file that was replaced by another with the old name still passes.
