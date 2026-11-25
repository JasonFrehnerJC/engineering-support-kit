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

## Offline Confluence Export Converter

Python 3.9 or later can convert local HTML or multipart Confluence exports to
Markdown. The converter uses the standard library and
works without a project contract, network connection, or credentials.

```bash
python3 tools/engineering-support-kit/scripts/convert_confluence_export.py export.doc --check
python3 tools/engineering-support-kit/scripts/convert_confluence_export.py export.doc
```

The file-writing form creates a sibling `.md` and, for embedded images, an
`.assets` directory. Use `--output` to choose the destination, `--stdout` to
print Markdown, or `--force` to replace the destination. Use `--profile tdd`
to generate a contents section or `--profile system-doc` to omit the
conversion note. Remote images stay as Markdown image links and are not
downloaded.

A host adapter can pass an ordered sequence of header tuples to
`main(argv, table_headers=...)` to resolve ambiguous tables. The optional
`text_only_link_markers` argument accepts URL substrings whose matching links
should render as labels. Keep those signatures and link rules in the host.
Select a known kit revision when adopting the
converter and retain the prior converter route until host command parity and
rollback have been verified.

## Offline Markdown to Confluence Storage

The optional renderer in `scripts/markdown_to_confluence_storage.py` produces
Confluence storage XHTML from prepared Markdown. Install
`scripts/requirements-confluence-storage.txt` in an isolated environment for
this tool. The kit's core commands still use the standard library.

```python
# With the kit's scripts directory on the Python import path
from markdown_to_confluence_storage import render_storage

body = render_storage("# Page title\n\n## Overview\n\nText.")
```

The renderer supports Confluence macros, formatting directives,
and preservation of supported native elements from an optional
`existing_storage` XHTML string. Hosts resolve page IDs, strip their
page directives and omit regions, and handle draft tracking and publishing.
The renderer returns XHTML and performs no file or network operations.

Task tables are opt-in. A host that keeps them passes a `TaskTableSpec`
naming the headers that mark a task table, the assignee and key columns, and
optional width and column widths:

```python
from markdown_to_confluence_storage import TaskTableSpec, render_storage

spec = TaskTableSpec(
    headers=("Number", "Description", "Assignee", "Status"),
    assignee_column=2,
    key_column=0,
    width=1262,
    columns=(8, 64, 14, 14),
)
body = render_storage(markdown, existing_storage=current, task_table=spec)
```

Without a spec, no table is treated as a task table and a
`confluence:table: kind=tasks` directive is an error. Existing assignees are
carried over by matching the key cell (for example the task number), so
inserting or reordering rows keeps each assignee with its task.

## Read-Only Template Heading Checks

With the kit's `scripts` directory on the Python import path, the
`template_heading_layout` module offers two checks. Both take ordered heading
text, use the standard library, and perform no file writes. The caller reads
the document, selects the rule, and formats the result.

- `check_heading_layout(headings, ...)` takes allowed container headings,
  patterns for direct headings, and optional preamble headings. It returns
  stable issue codes for missing content, multiple containers, or a preamble
  that follows content.
- `check_heading_order(headings, required, optional_tail=())` returns three
  values: the required headings that are missing, whether the present required
  headings are out of order (by first occurrence), and the optional tail
  headings that appear before any present required heading.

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
