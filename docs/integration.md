# Project Integration

## Consumer Layout

```text
ProjectRepository/
├── AGENTS.md
├── .engineering-support-kit/
│   └── project.contract.json
├── project-owned docs, commands, and plans
└── tools/
    └── engineering-support-kit/
```

The recommended eventual submodule path is
`tools/engineering-support-kit`. Keeping the kit outside Unity-style asset
folders also avoids imported metadata and compilation side effects.

## Setup

1. Add or locally mount the kit at the approved path.
2. Copy `templates/project.contract.json` to
   `.engineering-support-kit/project.contract.json`.
3. Replace example routes and ownership rules with project-owned values.
4. Validate the contract.
5. Add the chosen client adapter route to the project's own entry point.
6. Run a real task-routing smoke test.

The project must remain understandable and buildable without the kit.

## Commands

```bash
python3 tools/engineering-support-kit/scripts/support-kit \
  --project .engineering-support-kit/project.contract.json \
  project.validate
```

```bash
python3 tools/engineering-support-kit/scripts/support-kit \
  --project .engineering-support-kit/project.contract.json \
  route.resolve --task "Investigate WidgetService ownership and tests"
```

```bash
python3 tools/engineering-support-kit/scripts/support-kit \
  --project .engineering-support-kit/project.contract.json \
  routes.validate --base origin/main
```

## Client Adapters

- Codex: `adapters/codex/AGENTS.fragment.md`
- Claude: `adapters/claude/CLAUDE.fragment.md`
- Gemini: `adapters/gemini/GEMINI.fragment.md`
- JetBrains: `adapters/jetbrains/README.md`
- Shell: `adapters/shell/support-kit.sh`

Adapters are replaceable. They must route to the canonical workflow, contract,
and skills rather than duplicate their content.

## Skill Installation

Check first:

```bash
python3 tools/engineering-support-kit/scripts/support-kit \
  --project .engineering-support-kit/project.contract.json \
  skills.check --client codex
```

Install explicitly:

```bash
python3 tools/engineering-support-kit/scripts/support-kit \
  --project .engineering-support-kit/project.contract.json \
  skills.install --client codex
```

Installation copies the approved canonical skill and writes provenance
containing the kit version and content hash. It does not remove unrelated
skills.

## Pin and Update

1. Pin an exact kit commit.
2. Review `CHANGELOG.md` and supported schema versions.
3. Run kit self-tests.
4. Run project, route, ownership, and skill drift validation.
5. Review generated diffs and human-decision boundaries.
6. Commit the submodule pointer separately from project configuration changes.

## Rollback

Revert the submodule pointer to the prior validated commit. Do not automatically
rewrite the project contract or delete installed skills. Run `skills.check`
after rollback and explicitly reinstall only if needed.

## Generated Files

Generated files belong under ignored
`.engineering-support-kit/generated/` and must begin with:

```text
GENERATED — DO NOT EDIT — source=<...> version=<...>
```

Generated output is not authoritative input unless the project contract
explicitly opts in.

