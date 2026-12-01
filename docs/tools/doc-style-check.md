# Document Style Check

`scripts/doc_style_check.py` runs three mechanical style checks on Markdown
task-list documents, such as work plans, roadmaps, or checklists. It reports
warnings with line numbers and never rewrites a file.

## Requirements

- Python 3.9 or later. Standard library only. No network access.

## Checks

| Check | Warns when |
| --- | --- |
| `status-marker-format` | a task line has a marker that is not a checkbox, a status emoji, or a checkbox plus a status emoji: a malformed checkbox such as `[~]`, or a marker you list in `disallowed_markers` |
| `mixed-status-marker-styles` | one file mixes checkbox (`- [ ]`), emoji (`- 🟡`), and checkbox-plus-emoji (`- [ ] 🟡`) styles |
| `duplicate-section-heading` | the same `##` heading appears twice, ignoring case and anything inside code fences |

## Usage

```bash
python3 doc_style_check.py docs/plans                       # every *.md below a folder
python3 doc_style_check.py 'docs/*/PLAN.md'                 # a glob (quote it)
python3 doc_style_check.py --config style.json             # use the config's default_scan_paths
python3 doc_style_check.py --rule duplicate-section-heading docs
python3 doc_style_check.py --report-md out/style.md docs
python3 doc_style_check.py --fail-on-warnings docs          # exit 1 on any warning, for CI
```

Exit 0 when the scan finishes, with or without warnings. Exit 1 only with
`--fail-on-warnings` and at least one warning. Exit 2 for a bad option, an
unreadable or invalid config, or no paths to scan.

## Config

Without a config, one built-in family matches every file you pass and runs all
three checks. A JSON config narrows that to the documents you mean and sets your
vocabulary:

```json
{
  "families": [
    {
      "id": "plan",
      "paths": ["docs/*/PLAN.md"],
      "rules": ["status-marker-format", "mixed-status-marker-styles", "duplicate-section-heading"],
      "fixability": "manual-review"
    }
  ],
  "default_scan_paths": ["docs/*/PLAN.md"],
  "status_emojis": "✅🟡🔴🟢⚪",
  "disallowed_markers": ["❌", "⏳", "🚧"]
}
```

| Field | Meaning |
| --- | --- |
| `families[].id` | Required, unique. `--family ID` limits a run to that family. |
| `families[].paths` | Required. Patterns matched with `fnmatch` against each path as you gave it, so `*` also crosses `/`. The first matching family decides which checks run. |
| `families[].rules` | Optional; default is all three checks. |
| `families[].fixability` | Optional label printed with each warning; default `manual-review`. |
| `default_scan_paths` | Paths scanned when you pass none. |
| `status_emojis` | The emoji that count as status markers. Default: `✅🟡🔴🟣🔵⚪🟢🟠🔶🔷`. |
| `disallowed_markers` | Leading symbols to flag as unrecognized. Default: none. |

Files that match no family are listed under "Informational" and skipped, as are
missing inputs. Keep the config in the consuming project; the kit ships no
families.

## What it cannot prove

These are formatting checks only. They do not tell you whether a plan is
accurate, complete, or current, and a file that passes can still be wrong.
