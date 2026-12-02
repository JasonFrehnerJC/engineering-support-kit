# Porting Candidates

## Purpose

Track which helpers from the private tooling this kit is extracted from are
still candidates for porting, and why. Ranking follows the
[engineering workflow](engineering-workflow.md): automate only what has shown
repetition, and keep project truth out of the core.

Usage counts come from real agent sessions between 2026-10-09 and 2026-11-30
(658 invocations across 61 helpers). They are aggregates only.

## Next To Port

| Helper | Invocations | Notes |
| --- | --- | --- |
| Worktree change dashboard | 96 | Buckets staged, unstaged, and untracked files; a snapshot mode replaces repeated `git status`, `git diff --stat`, and `git diff --check`. Check overlap with `diff_scope_summary.py` first. Category buckets move into config. |
| Rule discovery | 17 | Ranked search over documentation roots with an optional path boost. Check overlap with `routes.validate` and `seam.locate`. Roots come from `search.documentation_roots` in the project contract. |

## Needs A Design Decision

| Helper | Invocations | Open question |
| --- | --- | --- |
| Doc owner surface | 19 | Combines owner lookup, work plan, and related docs. The private ownership manifest uses first-match substring tiers, which resolve differently from contract `ownership_rules`; about 67% of paths resolve identically. It also embeds a ticket-id format that the core must not contain. A port should be a thin composition of `owner.lookup` and search. |
| Code seam locator | 15 | The kit already has `seam.locate`. Compare behavior for parity before deciding whether anything remains to port. |

## Leave In The Project Or Defer

- **Project-bound helpers:** engine build and test runners, platform preflight
  probes, analytics ownership diffs, local-model tooling, and ticket or roadmap
  lookups depend on project systems.
- **Pull request tooling and git hook runners:** five invocations in the
  measured window. Defer until repetition is shown and the decisions in the
  pull request tooling discussion are settled.
- **Export and conversion one-offs:** the reusable parts are already ported.

## Already Ported

See `contracts/capabilities.json` and the guides in [tools](tools/) for the
current set.

## Maintenance

Re-measure usage before porting from this list, and move an entry to
`CHANGELOG.md` when it lands.
