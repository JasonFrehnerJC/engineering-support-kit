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

## Offline Document Tools

Each tool works without the project contract, except the doc drift check, which
reads the contract's ownership rules; none holds credentials. Each is one
self-contained file except the downloader, which uses the converter beside it,
and the template conformance scan, which needs the heading-check library
beside it. Use them from the mounted kit, or copy a single
file and record the kit commit it came from.

| Tool | File | Needs | Guide |
| --- | --- | --- | --- |
| Confluence export → Markdown | `scripts/convert_confluence_export.py` | Standard library | [Guide](tools/confluence-export-converter.md) |
| Markdown → Confluence storage | `scripts/markdown_to_confluence_storage.py` | `Markdown==3.8.2` | [Guide](tools/confluence-storage-renderer.md) |
| Template heading checks | `scripts/template_heading_layout.py` | Standard library | [Guide](tools/template-heading-checks.md) |
| Template conformance scan | `scripts/template_conformance_check.py` (+ `template_heading_layout.py`) | Standard library | [Guide](tools/template-conformance-check.md) |
| Document style check | `scripts/doc_style_check.py` | Standard library | [Guide](tools/doc-style-check.md) |
| Config pack check | `scripts/config_pack_check.py` | Standard library | [Guide](tools/config-pack-check.md) |
| Cited paths check | `scripts/doc_cited_paths_check.py` | Standard library | [Guide](tools/doc-cited-paths-check.md) |
| Doc drift check | `scripts/doc_drift_check.py` | Standard library, `git`, the project contract | [Guide](tools/doc-drift-check.md) |
| Confluence page tree → Markdown | `scripts/download_confluence_children.py` (+ the converter) | Atlassian CLI `acli`, signed in | [Guide](tools/confluence-page-tree-downloader.md) |
| Markdown rollup | `scripts/markdown_rollup.py` | Standard library | [Guide](tools/markdown-rollup.md) |
| Mermaid ↔ Miro binding | `scripts/miro_mermaid_helper.py` | Standard library; an agent with Miro's connector | [Guide](tools/miro-mermaid-helper.md) |
| Mermaid diagram export | `scripts/diagram_export.py` | `mmdc` for rendering | [Guide](tools/diagram-export.md) |
| Review loop guard | `scripts/review_loop_guard.py` | Standard library, `git` | [Guide](tools/review-loop-guard.md) |
| Merge marker, branch name, diff scope | `scripts/merge_marker_check.py`, `branch_name_check.py`, `diff_scope_summary.py` | Standard library, `git` | [Guide](tools/git-helpers.md) |
| Branch cleanup advisor | `scripts/branch_cleanup_advisor.py` | Standard library, `git` | [Guide](tools/branch-cleanup-advisor.md) |
| Session prompt contract | `scripts/session_prompt_contract.py` | Standard library | [Guide](tools/session-prompt-contract.md) |

A runnable walkthrough that uses the Confluence and Miro tools together on
fixtures is in
[examples/confluence-miro-roundtrip](../examples/confluence-miro-roundtrip/README.md).
A step-by-step live flow (sign in, download, draft with Mermaid, Miro, render,
draft push) is in
[examples/confluence-tdd-flow](../examples/confluence-tdd-flow/README.md).

Keep project-specific values in the host that calls them: the converter's
table signatures and text-only link rules, the renderer's `TaskTableSpec`,
publishing and page IDs, the heading rules for each document type, style-check
families and marker vocabulary, template families and their required headings,
drift-check categories and rules, rollup configs and presets, branch-name
prefixes, diff bucket rules, diagram manifests, and root-relative path
prefixes. The downloader and Miro helper reach Confluence and Miro only through
the user's own `acli` sign-in or an agent's connector; the kit holds no
credentials. When adopting a tool, select a known kit revision and keep the
host's previous route until output parity and rollback have been verified.

## Governance Policy Hook And Session Support

Two larger, opt-in packages have their own guides. Neither is installed for you.

- **Governance policy hook** ([governance/README.md](../governance/README.md)):
  checks agent tool calls against a policy your project owns, for Claude Code
  and Codex. You review and add the hook to your client settings yourself, and
  it blocks every call until you give it a valid policy.
- **Session support** ([session_support/README.md](../session_support/README.md)):
  local monitoring, reports, and a window-over-window retrospective for Codex,
  Claude Code, Gemini CLI, and Junie, configured by a project file you copy.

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

Only skills listed under an enabled adapter's `skills` are checked or
installed. Skill names are relative names inside the kit's `skills/` folder
(letters, digits, `.`, `_`, `-`, and `/` between segments); validation rejects
anything that could leave that folder or the install destination. Every
command except `project.validate` refuses to run on a contract that fails
validation.

Skills install to `--target` when given, else to the adapter's `install_path`
in the project contract, else to the client default:

| Client | Default install folder |
| --- | --- |
| `codex` | `~/.codex/skills` |
| `claude` | `~/.claude/skills` |
| `gemini` | `~/.gemini/skills` |
| `jetbrains` | `~/.jetbrains/engineering-support-kit/skills` |
| `shell` | `~/.local/share/engineering-support-kit/skills` |

## Pin and Update

Record the consumer's current kit commit and keep it available. Fetch the
intended upstream ref in the kit repository. Review `VERSION`, `CHANGELOG.md`,
schema changes, adapter changes, and dependency changes between the previous
and candidate revisions. Resolve the candidate to a full commit SHA and
evaluate it in a clean detached worktree. Record uncommitted overlays
separately when evaluating development snapshots.

From the candidate kit root, run the baseline suites:

```bash
python3 -B -m unittest discover -s tests -p 'test_*.py'
python3 -B -m unittest discover -s session_support/tests -p 'test_*.py'
```

The session HTTP tests need local loopback binding. For Markdown-to-Confluence
coverage, rerun the core suite in an isolated environment with
`scripts/requirements-confluence-storage.txt` installed. The renderer tests
that require Markdown are skipped without it.

Exercise the consumer's normal entry points using the candidate. Check the
project contract, routes, ownership and skill drift where the consumer uses
them. For directly imported tools, compare output and failure behavior and
confirm the candidate implementation was loaded. Keep project values,
fixtures, undo information, and credentials in their owning project.

For a symlink or mount, point the consumer at the validated worktree and
verify the resolved SHA. For an existing submodule, switch the clean submodule
checkout to the validated SHA, verify `git submodule status -- <path>`, and
record the gitlink separately from consumer configuration changes. Run the
consumer smoke tests again after selecting the pin.

## Session Support

Copy and edit the example configuration and its category rules, then select an
adapter explicitly when the project default is not sufficient:

```bash
cp tools/engineering-support-kit/session_support/project.example.json \
  .engineering-support-kit/session-monitor.json
cp tools/engineering-support-kit/session_support/categories.example.json \
  .engineering-support-kit/categories.json
```

Set `"category_config": "categories.json"` in the copied file; relative paths
resolve against the config file's folder. Omit `category_config` instead to use
the kit's own example rules. Then start the monitor:

```bash
python3 tools/engineering-support-kit/session_support/session-support \
  --project-config .engineering-support-kit/session-monitor.json \
  --agent codex monitor start
```

The same entry point supports `history`, `report`, and `split`. The optional
Rider plugin reads `state_root` and its own `monitor_scripts` key from this same
file; see `adapters/jetbrains/session-monitor-rider-plugin/README.md`.

Treat the state root as sensitive: parser state saved there includes each
turn's raw tool-call arguments, which can contain commands, paths, and secrets.
Keep it local, outside the repository, and out of backups you share. Do not
commit generated reports or session JSONL files.

Supported `--agent` values are `codex`, `claude`, `gemini`, and `junie`.
Gemini project discovery uses `.project_root` markers under `~/.gemini/tmp`;
Junie defaults to `~/.junie/sessions`. Configure `sessions_root` explicitly
when a client or IDE version stores artifacts elsewhere.

`labels.project` is optional. An omitted value derives from the current Git
repository. Recent-session results include only the repository basename,
derived from source metadata or project markers; absolute paths remain private.

Generate support reports with `report --scope current|last-30|all`. JSON is the
default; use `--format markdown` and `--output <path>` for a durable report.
The dashboard exposes the same scopes as local Markdown downloads.

Add `--include-content` only when prompts, responses, commands, and paths are
required. This option is intentionally Markdown-only and writes a visible
sensitive-content warning. The dashboard requires a matching explicit checkbox.
Current-session report names use the session ID and start timestamp; batch
reports use the scope and generation timestamp.

## Rollback

Repoint a symlink or mount to its previous validated worktree. For a submodule,
restore the prior gitlink and run `git submodule update --init -- <path>` to
align the checkout. Verify the prior full SHA and rerun the consumer smoke
tests. Check installed skill drift with `skills.check` before deciding whether
to reinstall. The project contract and installed skills have their own update
and rollback steps.

## Generated Files

Generated files belong under ignored
`.engineering-support-kit/generated/` and must begin with:

```text
GENERATED — DO NOT EDIT — source=<...> version=<...>
```

Generated output is not authoritative input unless the project contract
explicitly opts in.
