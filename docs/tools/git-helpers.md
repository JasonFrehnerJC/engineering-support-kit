# Git Helpers

Three small, read-only checks. Each is one standard-library file that needs
`git` where noted and never changes the repository.

## Requirements

- Python 3.9 or later and `git` (the merge-marker and diff-scope tools run `git`;
  the branch-name check does not). Standard library only. No network access.

## Merge marker check

`scripts/merge_marker_check.py` finds unresolved conflict markers.

```bash
python3 merge_marker_check.py                       # tracked + untracked files
python3 merge_marker_check.py --staged-only         # staged files
python3 merge_marker_check.py --worktree            # staged + unstaged changes
python3 merge_marker_check.py --base origin/main    # files changed in REF...HEAD
python3 merge_marker_check.py src docs/guide.md     # limit to paths
```

A `<<<<<<<`, `>>>>>>>`, or `|||||||` line at the start of a line is a marker; a
`=======` line counts only inside a conflict, so Markdown heading underlines
are not reported. Binary and non-UTF-8 files are skipped. Exit 0: none found.
Exit 1: markers found. Exit 2: bad usage, such as an unknown base ref.

## Branch name check

`scripts/branch_name_check.py` validates a branch name. The character rule
(lowercase letters, digits, `_`, `.`, `/`) always applies. Prefixes apply only
when you supply them:

```bash
python3 branch_name_check.py user/fix_cache --prefix user/ --prefix release/
python3 branch_name_check.py user/fix_cache --config branch-rules.json
```

`branch-rules.json` is `{"prefixes": ["user/", "release/"]}`. Exit 0: valid.
Exit 1: invalid, with each problem printed. Exit 2: unreadable config. Keep the
prefix list in the consuming project, for example beside its pre-push hook.

## Diff scope summary

`scripts/diff_scope_summary.py` sizes the diff `BASE...HEAD` by file bucket.

```bash
python3 diff_scope_summary.py origin/main [--json] [--config buckets.json]
```

Without a config it uses neutral buckets: `tests`, `docs`, `generated`,
`config`, and `source` for everything else. A config lists ordered rules, first
match wins, each a name and a regular expression over the path:

```json
{"default": "source", "buckets": [{"name": "tests", "regex": "(^|/)tests?/"}]}
```

Binary files count as one file with zero added and removed lines. The tool
reports size only; it does not say whether a diff is too large.

## What they cannot prove

The merge-marker check finds marker lines, not whether a resolution is correct.
The branch-name check enforces only the rules you give it. The diff-scope
summary reports size and mix, not whether a change is too large.
