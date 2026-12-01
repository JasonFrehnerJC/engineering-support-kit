# Session Prompt Contract

`scripts/session_prompt_contract.py` builds and checks a one-session scope
contract, then renders it as a prompt. It exists so a session states its mode,
owner, observable deliverables, constraints, verification, and a real stopping
point before work starts, which makes a later split a deliberate choice.

## Requirements

- Python 3.9 or later. Standard library only. No network access.

## Usage

```bash
python3 session_prompt_contract.py new                       # starter contract JSON
python3 session_prompt_contract.py from-text "Fix the refund rounding" --owner Billing
python3 session_prompt_contract.py validate contract.json
python3 session_prompt_contract.py render contract.json      # the prompt text
```

`from-text` guesses the mode from the wording (Debugger, Reviewer, Builder, or
Planner), fills mode defaults, and prints `{"contract", "errors"}`. Override the
guess with `--mode`. Pass `--owner`; without it the owner is `unknown` and the
contract says to resolve it first. The tool never looks ownership up itself, so
use the project's `owner.lookup` or your own helper to find it.

## What validation requires

- `schema_version` 1, a known `mode`, an `owner`, a `goal`, at least one
  observable deliverable, and a `stopping_point` that is not just "when done".
- Builder: a verification level. Reviewer: a statement on whether fixes are
  allowed. `unknown` owner: a constraint saying how it will be resolved.
  `cross-system` owner: the decision that will narrow it.

The four modes and their defaults are constants at the top of the file. Change
them in your copy if your team uses other modes.

## What it cannot prove

Validation checks that a contract is complete and specific, not that the goal is
right, the owner is correct, or the stopping point is achievable. Mode guessing
in `from-text` is a convenience; review the draft before using it.
