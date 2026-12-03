# Config Pack Check

`scripts/config_pack_check.py` confirms that a project's
[config pack](../consumer-config-pack.md) is complete and well formed. It reads
files only; it never runs the tools the files configure.

## Requirements

- Python 3.9 or later. Standard library only. No network access.
- The governance policy check runs the kit's `governance/governance_policy.py`.

## Usage

```bash
python3 config_pack_check.py --pack .engineering-support-kit
```

| Exit | Meaning |
| --- | --- |
| 0 | Every listed file exists and is well formed, and nothing is unlisted. |
| 1 | One or more problems, each printed on its own line. |
| 2 | The pack folder does not exist. |

## What It Checks

- `pack.manifest.json` exists, has `schema_version` 1, a non-empty `files` list,
  and the `retained_in_project` and `known_losses` lists.
- Each `files` entry has a `path` inside the pack, a known `kind`, a `restores`
  sentence, and a `parity` instruction.
- The kit tool for that kind is present.
- The file exists, parses as JSON, and has the fields its tool requires:
  regular expressions compile, names the config refers to exist, required
  lists are not empty.
- A `governance-policy` file passes the policy engine's own `--check`.
- No other JSON file in the pack is missing from the manifest.

## What It Cannot Prove

It checks shape, not meaning. A pack can pass while its prefixes, families, or
rules are wrong for the project. The `parity` instruction is how you check
meaning, and the check does not run it.

## Kinds

`doc-drift`, `cited-paths`, `doc-style`, `template-conformance`,
`branch-names`, `diff-buckets`, `rollup`, `project-contract`, `session-monitor`,
`session-project`, `session-categories`, `governance-policy`, `review-loop`,
`miro-boards`.

The review loop guard and Miro helper take every value as a command-line flag
and read no config file. Their pack files record the project's defaults for an
agent or hook wrapper to pass as flags; the check validates their shape only.
