# Template Conformance Check

`scripts/template_conformance_check.py` checks Markdown documents against the
heading rules of their templates. It reads a JSON config that declares document
families, scans the files you point it at, and reports warnings. It is
read-only: it never rewrites a file and never reads prose, only filenames,
top-level (`##`) headings, and their order.

It is the file-reading front end for the heading checks in
`template_heading_layout.py` (see [Template heading checks](template-heading-checks.md)),
which must sit beside it. Use both files together, or copy them as a pair.

## Requirements

- Python 3.9 or later. Standard library only. No network access.

## Usage

```bash
python3 template_conformance_check.py --config conformance.json              # config's default_scan_paths
python3 template_conformance_check.py --config conformance.json docs         # a folder, file, or quoted glob
python3 template_conformance_check.py --config conformance.json --templates-only
python3 template_conformance_check.py --config conformance.json --instances-only
python3 template_conformance_check.py --config conformance.json --family review
python3 template_conformance_check.py --config conformance.json --strict docs
python3 template_conformance_check.py --config conformance.json --report-md out/report.md \
  --report-title "Nightly Template Report"
```

Exit 0: no warnings. Exit 1: warnings found. Exit 2: invalid usage, a bad or
missing config, no paths to scan, or a report that could not be written.

## What it checks

For a **template** file of a family:

- the template's required `##` headings all exist, in the declared order;
- optional closing headings (such as `Examples`) come after the required ones;
- inside `template_dir`, the filename matches `template_filename_regex`, if set.

For a **document written from the template** (an "instance"), one of two modes:

| Mode | Warns when |
| --- | --- |
| `ordered_required` | a required heading is missing or the required headings are out of order |
| `entry_layout` | there is no container heading and no direct entry heading, there is more than one container heading, or an introductory (`preamble`) heading comes after the first entry |

`--strict` also reports files that match no family and inputs that match
nothing as warnings; otherwise they are listed as informational.

## Config

```json
{
  "template_dir": "docs/templates",
  "template_filename_regex": "^[A-Z][A-Za-z0-9]*_Template\\.md$",
  "template_filename_message": "expected Name_Template.md in docs/templates/",
  "skip_patterns": ["docs/templates/README.md"],
  "default_scan_paths": ["docs/templates", "docs/*/QUESTIONS.md"],
  "families": [
    {
      "id": "guide",
      "template_paths": ["docs/templates/Guide_Template.md"],
      "template_required": ["Purpose", "When To Use It", "Template", "Guidance"],
      "template_optional_tail": ["Examples"]
    },
    {
      "id": "questions",
      "template_paths": ["docs/templates/Questions_Template.md"],
      "template_required": ["Purpose", "When To Use It", "Template", "Guidance"],
      "instance": {
        "mode": "entry_layout",
        "paths": ["docs/*/QUESTIONS.md"],
        "preamble": ["Purpose"],
        "container": ["Open Questions", "Questions"],
        "entry_patterns": ["^Q-", "^\\d+\\)"],
        "labels": {"layout": "Questions", "entry": "question"}
      }
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `template_dir` | Folder of templates. A file under it that matches no family is reported as an unknown file family. Optional. |
| `template_filename_regex`, `template_filename_message` | Filename rule for files under `template_dir`, and the text appended to the warning. Optional. |
| `skip_patterns` | `fnmatch` patterns for helper files such as a README; they are listed as skipped. |
| `default_scan_paths` | Scanned when you pass no paths. |
| `families[].id` | Required and unique. `--family ID` limits a run. |
| `families[].template_paths` | `fnmatch` patterns for this family's template files. Matched against each path as you gave it, so `*` also crosses `/`. |
| `families[].template_required`, `template_optional_tail` | Required headings in order, and headings that may close the document. |
| `families[].instance` | Omit when there are no documents to check. `mode` is `ordered_required` (needs `required`) or `entry_layout` (needs `container` or `entry_patterns`). `paths` are the patterns for those documents. |
| `instance.labels` | Words used in `entry_layout` messages: `layout` names the document type, `entry` names one entry. Both default to `entry`. |

Keep the config in the consuming project. The kit ships no families.

## Not included

The source project also has a fixer that rewrites headings. That writes to a
consuming project's documents and its renames are specific to that project, so
it is not part of the kit.

## What it cannot prove

A document can have exactly the right headings and still be empty, stale, or
wrong. These checks catch structural drift only.
