# Review Loop Guard

`scripts/review_loop_guard.py` keeps a staged review and fix cycle bounded. It
records one contract (scope, acceptance, validation, owner, and the Git state it
was made against), counts full review cycles, tracks findings, and reports
whether the slice is ready to commit. It never edits files or commits.

## Requirements

- Python 3.9 or later and `git`. Standard library only. No network access.

## Usage

Stage the slice you want reviewed, then:

```bash
python3 review_loop_guard.py start --state review.json --owner "Billing" \
  --acceptance "Refund totals match" --validation "unit tests"
python3 review_loop_guard.py review   --state review.json
python3 review_loop_guard.py finding  --state review.json --id R1-1 \
  --priority P1 --origin original --status open --summary "Rounds the wrong way"
python3 review_loop_guard.py evidence --state review.json --build passed --tests passed
python3 review_loop_guard.py check    --state review.json [--json]
```

`start` uses the staged files as scope unless you pass `--scope` (repeatable),
and binds the contract to the branch, `HEAD`, and a comparison base. The base
is `--base`, else the branch's upstream, else `origin/HEAD`, `origin/main`,
`origin/master`, `main`, `master`, or `HEAD^`, whichever exists first.

## Rules it enforces

- P0 and P1 findings are gates; P2 and P3 are polish and never block a commit.
- At most two full review cycles per contract. The second needs passing (or
  not-applicable) build and test evidence first.
- A scoped file with both staged and unstaged changes makes the review target
  ambiguous, so `review` and `check` stop until you pick one snapshot.
- If the branch, `HEAD`, or comparison base moved, the contract is stale and a
  new one is required.

`check` exits 0 only when the slice is ready to commit, so a pre-commit hook or
an agent can use the exit code.

## What it cannot prove

It records the statuses you give it. It does not run the build or tests and
does not judge whether a finding is real or correctly closed.
