# Branch Cleanup Advisor

`scripts/branch_cleanup_advisor.py` reviews local and remote branches against a
base branch and prints the commands that would clean them up. It never deletes
anything: it only reads the repository, and you run the printed commands
yourself.

## Requirements

- Python 3.9 or later and `git`. Standard library only. No network access,
  unless you pass `--fetch-prune`.

## Usage

```bash
python3 branch_cleanup_advisor.py                          # text report
python3 branch_cleanup_advisor.py --base origin/main --json
python3 branch_cleanup_advisor.py --owner alice --local-only
python3 branch_cleanup_advisor.py --prefix user/alice/ --remote-only
python3 branch_cleanup_advisor.py --fetch-prune --stale-days 120
```

Run it from inside the repository. Without `--fetch-prune` it judges the refs
you already have, so fetch first (`git fetch --prune origin`) before deleting
remote branches.

## What it reports

| Section | Meaning |
| --- | --- |
| Delete both local and remote | Merged into the base on both sides. Commands: `git branch -d` and `git push <remote> --delete`. |
| Delete local only | A merged local branch whose remote copy is gone or also merged. |
| Delete remote only | A merged remote branch with no local copy to worry about. |
| Review before delete | Needs a person: merged on one side but not the other, a local branch whose upstream is gone but still has commits, or an unmerged branch older than `--stale-days` (default 90). These use `git branch -D` where the branch is local. |

The current branch, the base branch, and protected branches are never suggested.
Protected by default: the names `main`, `master`, `develop`, and anything under
`release/`. Add your own with `--protect NAME` and `--protect-prefix PREFIX`
(both repeatable); they add to the defaults and cannot remove them.

## Base branch

`--base REF` wins. Otherwise the base is the remote's `HEAD`, then the first of
`<remote>/main`, `<remote>/master`, `<remote>/develop`, `main`, `master`,
`develop` that exists. If none does, it stops and asks for `--base`.

## Filters

- `--owner NAME` keeps branches whose name has NAME as a whole token between
  `/`, `_`, or `-` (so `alice` matches `feature/alice/report` but not
  `alicia`).
- `--prefix VALUE` keeps branches whose name starts with VALUE.
- `--local-only` and `--remote-only` limit the scope; they cannot be combined.

## What it cannot prove

"Merged" means the branch tip is an ancestor of the base, so squash-merged and
rebased branches look unmerged and land in Review. It does not check open pull
requests, protected-branch rules on the server, or whether someone else still
uses a branch. Read the reason shown for each entry before running a command.
