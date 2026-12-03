# Consumer Config Pack

## Purpose

The kit ships no project values. Branch prefixes, document families, status
emoji, diff buckets, ownership, governance rules, and ticket patterns all belong
to the project that uses the kit. A **config pack** is the folder where a
project keeps them, so that:

- the kit stays generic and can be applied to any repository;
- a project's behavior can be rebuilt from its pack and a kit revision alone,
  even if the private tooling it came from is removed;
- the pack records what could not be carried over.

## Layout

Keep the pack in the consuming project, normally `.engineering-support-kit/`
(the folder the session monitor already reads). Copy the starter files from
`templates/consumer-config/` and edit them.

| File | Kind | Read by |
| --- | --- | --- |
| `pack.manifest.json` | the index | [config pack check](tools/config-pack-check.md) |
| `project.contract.json` | `project-contract` | project, route, owner, and seam commands; the drift check |
| `session-monitor.json` | `session-monitor` | session monitor start scripts and state root |
| `session/project.json` | `session-project` | session monitor, retrospective |
| `session/categories.json` | `session-categories` | session monitor |
| `governance/policy.json` | `governance-policy` | governance hooks |
| `docs/drift.json` | `doc-drift` | [doc drift check](tools/doc-drift-check.md) |
| `docs/cited-paths.json` | `cited-paths` | [cited paths check](tools/doc-cited-paths-check.md) |
| `docs/style.json` | `doc-style` | [document style check](tools/doc-style-check.md) |
| `docs/templates.json` | `template-conformance` | [template conformance scan](tools/template-conformance-check.md) |
| `docs/rollups/*.json` | `rollup` | [Markdown rollup](tools/markdown-rollup.md), one file per rollup |
| `review/loop-guard.json` | `review-loop` | [review loop guard](tools/review-loop-guard.md), passed as flags |
| `miro/boards.json` | `miro-boards` | [Miro Mermaid helper](tools/miro-mermaid-helper.md), passed as flags |
| `git/branch-names.json` | `branch-names` | [git helpers](tools/git-helpers.md) |
| `git/diff-buckets.json` | `diff-buckets` | [git helpers](tools/git-helpers.md) |

The starter pack in `templates/consumer-config/` covers the document and git
files. For the rest, start from the kit's own examples and add a manifest entry
for each:

| Kind | Start from |
| --- | --- |
| `project-contract` | `templates/project.contract.json` |
| `session-project` | `session_support/project.example.json` |
| `session-categories` | `session_support/categories.example.json` |
| `governance-policy` | `governance/policy.example.json` (the policy is always yours; there is no default) |

## The manifest

`pack.manifest.json` has three lists.

- `files`: one entry per config file with `path`, `kind`, `restores` (the
  behavior this file brings back, in plain words), and `parity` (the command, or
  the comparison against recorded output, that shows it works).
- `retained_in_project`: helpers that stay with the project because they depend
  on its systems, each with a `note` saying why.
- `known_losses`: behavior that did not carry over, each with a `note` saying
  what to do about it.

Write the last two lists even when short. They are what makes a removed source
project recoverable: nothing is lost silently.

## Using it

Run the check from the project, naming the kit checkout:

```bash
python3 <kit>/scripts/config_pack_check.py --pack .engineering-support-kit
```

Pass each config to its tool with the flag the tool's guide names, for example
`--config .engineering-support-kit/docs/style.json`. Run the `parity` command
for a file after you change it.

## Rules For Pack Contents

- Project names, ticket formats, private paths, and company domains belong in
  the pack, never in the kit.
- Do not store secrets or tokens in the pack; it is committed with the project.
- A pack file changes behavior only when its tool is run with it. The check never
  runs a tool and never writes.
- When a tool gains a new config field, add it to the starter file and the tool's
  guide in the same change.
