# Doc Drift Check

`scripts/doc_drift_check.py` warns when changed code probably needs a
documentation update that is not part of the same change, for example "runtime
code changed but its owner's changelog did not". It only reports; nothing is
edited. Standard library only, plus `git`.

It uses two inputs you own:

- the **project contract** (`--project`), whose `ownership_rules` decide which
  owner a changed code path belongs to, so there is one ownership model;
- a **drift config** (`--config`), which says how to categorize paths, where each
  owner's documents live, and which warnings to raise.

## Requirements

- Python 3.9 or later. Standard library only. No network access.
- `git`, and a valid project contract (see the project contract template).

## Usage

```bash
python3 doc_drift_check.py --project .engineering-support-kit/project.contract.json \
  --config .engineering-support-kit/drift.json            # staged changes
python3 doc_drift_check.py ... --worktree                  # staged plus unstaged
python3 doc_drift_check.py ... --base origin/main          # committed REF...HEAD
```

| Exit | Meaning |
| --- | --- |
| 0 | No likely drift, or nothing changed. |
| 1 | Warnings found. |
| 2 | Bad usage, an invalid contract or config, or a Git failure such as a missing base ref. |

Git runs in the contract's `repository_root`, and existence checks resolve
against it, so the tool behaves the same from any directory.

## How a change is read

1. The changed files come from `git diff --name-only --diff-filter=ACMR`:
   added, copied, modified, and renamed files. **Deleted files are ignored**, so
   deleting an owner's code does not raise a warning.
2. Each path gets a **category**: the first matching entry in `categories`
   (case-insensitive prefix, substring, or suffix), else `other`.
3. Paths in the docs category under `owner_docs.root/<folder>/…` count as that
   owner's documents. Files directly under the root, and folders listed in
   `owner_docs.exclude`, belong to no owner.
4. Paths in a code category get their owner from the contract. A path the
   contract excludes is skipped. A path with no owner is **unmapped**. A path
   with several owners is **ambiguous**: it is listed under its own heading and
   is not attributed to any owner.
5. Owner rules run for each owner that has changed code, in name order; then
   global rules; then the unmapped and ambiguous warnings.

Owners with only documentation changes are not checked.

## Owner names

The contract's owner id and the docs folder name are joined **by name, exactly**.
If your folders differ in case from your owner ids, set
`"case_insensitive": true` under `owner_docs`; otherwise every owner looks like
"docs did not change". Message and path templates use the contract's owner id.

## Config

```json
{
  "categories": [
    {"name": "docs", "path_prefixes": ["docs"]},
    {"name": "tooling", "path_prefixes": ["tools"]},
    {"name": "tests", "path_prefixes": ["tests"], "contains": ["/tests/"]},
    {"name": "runtime", "path_prefixes": ["src"]}
  ],
  "code_categories": ["runtime", "tests"],
  "owner_docs": {"root": "docs/systems", "exclude": ["common"], "case_insensitive": false},
  "doc_kinds": {"PLAN.md": "plan", "CHANGELOG.md": "changelog"},
  "list_categories": ["tooling"],
  "owner_rules": [
    {"id": "no-owner-docs", "when": {"docs_touched": false},
     "warn": "{owner} {categories} changed but {owner} docs did not",
     "recommend": ["{owner}: start with {owner}/PLAN.md and {owner}/CHANGELOG.md"]},
    {"id": "changelog", "when": {"docs_touched": true, "code_categories_any": ["runtime"],
                                "missing_doc_kind": "changelog"},
     "warn": "{owner} runtime changed, but {owner}/CHANGELOG.md was not touched",
     "recommend": ["{owner}: update docs/systems/{owner}/CHANGELOG.md"]}
  ],
  "global_rules": [
    {"id": "tooling-docs", "when": {"category_changed": "tooling", "none_touched": ["docs/tooling-guides/*"]},
     "warn": "Tooling changed, but tooling docs were not touched"}
  ],
  "unmapped": {"warn": "Could not infer an owner for some changed code paths", "recommend": []},
  "ambiguous": {"warn": "Some changed code paths match more than one owner"}
}
```

`docs_category` (default `docs`) names the category that holds owner documents.
`list_categories` prints the changed paths of those categories under
`Touched <category>:`. `unmapped` and `ambiguous` override the default messages.

### Rule conditions

All conditions in a rule's `when` must hold. Owner rules use:

| Condition | True when |
| --- | --- |
| `code_categories_any` | the owner's changed code falls in any of these categories |
| `categories_exactly` | the owner's changed code categories are exactly this set |
| `docs_touched` | the owner has (`true`) or has no (`false`) changed documents |
| `missing_doc_kind` | none of the owner's changed documents has this kind (by file name, via `doc_kinds`) |
| `untouched_if_exists` | this path exists on disk and is not among the owner's changed documents |

Global rules use `category_changed` (some changed path has this category) and
`none_touched` (no changed path matches any of these `fnmatch` patterns).

A rule needs `warn`, `recommend`, or both. `warn` text becomes a warning;
`recommend` lines are printed only when there is at least one warning, in
first-seen order with duplicates removed. `"stop": true` ends the owner rules for
that owner. Templates may use `{owner}`, `{categories}`, and `{path}` (the path
from `untouched_if_exists`); an unknown placeholder is a config error (exit 2).

## Differences from the project it came from

- Ownership comes from the contract, not a separate manifest. The contract
  matches whole words and reports every matching owner; the original took the
  first substring match in priority tiers. Translating those rules one for one
  changes results for a share of paths, so expect to rewrite some rules.
- A path owned by several owners is reported as ambiguous.
- Changes inside a nested Git repository are not seen; run the tool once per
  repository.
- The special case for a root plan file changed without an owner plan, which
  read Git history for commit references, is not included.
- With only documentation changes the tool omits the empty `Touched systems:`
  heading.

## What it cannot prove

Warnings are a heuristic about which documents usually change together. A clean
run does not mean the documentation is correct, and a warning does not mean it
is wrong.
