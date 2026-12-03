# Confluence TDD Flow

An illustrative, non-authoritative walkthrough of a technical design document
(TDD) flow against a live Confluence site, modeled on a guarded draft sync:
sign in, download an existing TDD, draft a new one with Mermaid diagrams, move
the diagrams to Miro, render Confluence storage, and write the result to an
**existing draft page** for a person to review and publish.

Unlike [confluence-miro-roundtrip](../confluence-miro-roundtrip/README.md),
which runs offline, these steps are meant for real services. `flow.py` has one
subcommand per step and `tdd-dummy.md` is the dummy document.

```bash
python3 examples/confluence-tdd-flow/flow.py --help
```

Needs Python 3.9 or later, `Markdown==3.8.2` for `render` and `push`, `acli`
for steps 1 and 2 ([setup](#set-up-acli)), a scoped token in macOS Keychain
(`security`) for steps 4 and 8, and an agent with Miro's connector for step 5. Hosts, IDs, and
names below are placeholders. A test runs the whole flow with a fake `acli`, a
canned Miro reply, and a fake Confluence.

## What The Flow Never Does

- It never publishes. `push` writes the draft body, nothing else, and
  refuses a binding whose status is `current`.
- It never takes a token as an argument, an environment variable, or chat
  input, and never prints or saves it. It reads the Keychain entry inside each
  request.
- It never writes without a dry run first, and `--yes` is a separate decision.
- It never creates a Miro board itself: a script cannot call Miro's connector,
  so an agent does, after asking you. The script prepares everything the agent
  needs.

## Set Up acli

`acli` (the Atlassian CLI) does steps 1 and 2. It reads Confluence; it cannot
write pages (see step 8).

1. **Install it** with Homebrew, and check the version:

   ```bash
   brew tap atlassian/acli
   brew install acli
   acli --version
   ```

   To update an old install, run `brew upgrade acli`. If Homebrew refuses with
   "untrusted tap", it names the command to trust it
   (`brew trust atlassian/acli`); read what you are trusting first. Other
   platforms: the
   [Atlassian CLI install guide](https://developer.atlassian.com/cloud/acli/guides/install-acli/).

2. **Sign in to Confluence**, either way:

   ```bash
   # Browser (OAuth). Finish the sign-in in the browser window.
   acli confluence auth login --web

   # Or with an API token, read from standard input. Create the token at
   # https://id.atlassian.com/manage-profile/security/api-tokens
   acli confluence auth login --site "<site>.atlassian.net" --email "<you>" --token < token.txt
   ```

   `acli auth login` (no `confluence`) signs in once for every Atlassian
   product. Keep a token file readable only by you (`chmod 600 token.txt`) and
   delete it afterwards. Never paste a token into chat.

3. **Check it**, then read a page you can see:

   ```bash
   acli confluence auth status
   acli confluence page view --id <page-id> --json
   ```

   "unauthorized" means you are signed out: repeat step 2. With more than one
   account, `acli confluence auth switch` selects one.

`acli`'s sign-in and the scoped token in step 8 are separate credentials. The
scoped token is for the write only, is short-lived, and lives in Keychain.

## Steps

| Step | Command | What happens |
| --- | --- | --- |
| 1. Sign in | `flow.py login [--web]` | Checks `acli confluence auth status`; prints the sign-in commands, or runs the browser sign-in with `--web`. |
| 2. Download | `flow.py download PAGE_ID --output DIR` | Children of a page as Markdown, through the [page-tree downloader](../../docs/tools/confluence-page-tree-downloader.md). |
| 2b. Download one page | `flow.py download-page PAGE --output DIR [--draft]` | One page, not its children, as local Markdown. `PAGE` is an ID or a page URL. |
| 3. Draft | `flow.py draft --output tdd.md` | Writes the dummy TDD with three Mermaid diagrams and the Confluence directives. |
| 4. Create the draft | `flow.py create-draft tdd.md --parent-id ID` | Creates an empty throwaway draft under the parent and binds the file to it with a `confluence:page` directive. Dry run unless `--yes`. |
| 5. Prepare Miro | `flow.py miro-prepare tdd.md` | Prints a handoff: a board for the agent to create, and one create packet per diagram. |
| 6. Bind Miro | `flow.py miro-bind tdd.md --heading H --miro-url URL` | Records each returned widget and wraps the Mermaid source so it is not published. |
| 7. Render | `flow.py render tdd.md --output body.xml` | Storage XHTML, for inspection. `push` renders again itself. |
| 8. Sync the draft | `flow.py read-draft`, then `flow.py push` | Guarded read, dry run, then a draft-only write and a verify. |

### 1. Sign in

```bash
acli confluence auth login
acli confluence auth status
acli confluence auth switch    # when more than one account is configured
```

### 2. Download an existing TDD

```bash
python3 examples/confluence-tdd-flow/flow.py download 123456789 --output existing-tdds --check
python3 examples/confluence-tdd-flow/flow.py download 123456789 --output existing-tdds
```

`123456789` is the *parent* page: its children are downloaded, and
`--include-parent` also writes the parent. Run `--check` first; it fetches and
converts without writing. Add `--recursive` for all descendants. The files are
named `<page id>-<title>.md`, so refreshes and duplicate titles are
deterministic, and the run refuses to overwrite them without `--force`.

The download is a source artifact, not the document of record. If a page's
child list reports more results than `acli` returned, the downloader stops
rather than write a partial mirror.

### 2b. Download one page

`download` fetches a page's children. To get a local Markdown copy of one page
itself, use `download-page` with its ID or its URL:

```bash
python3 examples/confluence-tdd-flow/flow.py download-page \
  "https://<site>.atlassian.net/wiki/spaces/KEY/pages/123456789/Title" --output local-pages --check
python3 examples/confluence-tdd-flow/flow.py download-page 123456789 --output local-pages
python3 examples/confluence-tdd-flow/flow.py download-page 123456789 --output local-pages --draft
```

It writes `<page id>-<title>.md` with a line naming its Confluence source,
page ID, and status, and lists any conversion warnings (flattened panels,
dropped macros, unpinned page links). `--check` converts without writing;
without `--force` an existing file is not replaced. `--draft` reads the page's
draft version (`--status draft --get-draft`), so you can pull back the draft
you pushed in step 8 and compare it with your Markdown. It uses `acli`, so it
needs no token. `--page-ids` and `--profile` work as in `download`.

To read one page directly:

```bash
acli confluence page view --id 123456789 --json --body-format storage
acli confluence page view --id 123456789 --json --include-direct-children
```

Use `--include-direct-children` to find child pages; a children macro in the
body is not a reliable list. The body shows inline-comment markers
(`ac:inline-comment-marker`) but `acli` does not return the comment threads.

### 3. Draft the dummy TDD

`tdd-dummy.md` shows each Confluence feature the renderer supports:

| In the Markdown | On the Confluence page |
| --- | --- |
| `## Contents` with a list of `#anchor` links | Table of contents macro. |
| `<!-- confluence:table: layout=wide columns=30,50,20 -->` above a table | Wide table with column widths. |
| `> NOTE:` / `> INFO:` | A `note` (yellow) or `info` (blue) panel. |
| `> WARNING:` / `> ERROR:` | `note` and `warning` (red) panels, as the renderer maps them. |
| `<details><summary>…</summary>…</details>` | Expand macro. |
| `<!-- confluence:omit:start … -->` region | Kept in the repository, left out of the page. |
| `<!-- confluence:miro: … -->` (written by step 6) | Embedded Miro board. |

Use either the `## Contents` list or `<!-- confluence:TOC: heading=2,3 -->`,
not both. `confluence:inline-comment` re-anchors an existing comment and is
only useful against a page that has one. See the
[renderer guide](../../docs/tools/confluence-storage-renderer.md).

### 4. Create a throwaway draft and bind it

`create-draft` creates an empty draft page under the parent you give it, then
writes the binding into the Markdown. It needs the scoped token from step 8
(`write:page:confluence` covers creating a draft), so do that setup first.

```bash
# Dry run: reads the parent and prints what would be created.
python3 examples/confluence-tdd-flow/flow.py create-draft tdd.md \
  --site "<site>.atlassian.net" --email "<atlassian-email>" \
  --parent-id <parent-page-id> --parent-title "TDD Template"

# Create it. The draft stays unpublished.
python3 examples/confluence-tdd-flow/flow.py create-draft tdd.md \
  --site "<site>.atlassian.net" --email "<atlassian-email>" \
  --parent-id <parent-page-id> --parent-title "TDD Template" --yes
```

The parent must be a published page; `--parent-title` stops the run if the
page is not the one you meant. The draft gets a dated "throwaway" title unless
you pass `--title`, and the space comes from the parent. After creating, the
script reads the draft back and writes one line under the file's H1:

```markdown
<!-- confluence:page: id="123456789" title="TDD Flow Example (throwaway) 2026-12-02" status="draft" -->
```

It is repository metadata: it is removed before rendering, and it does not
authorize a write. Step 8 re-reads the live page and compares id, title,
status, and version against it before anything is sent. If the created draft
reports a version other than 1, the script says so; pass
`--expected-version N` to later steps.

The file refuses a second binding unless you pass `--force`. If you would
rather make the draft by hand in Confluence, create an empty page, copy its
numeric ID from the editor URL, and run
`flow.py bind-page tdd.md --page-id ID --title "<exact title>"`.

Delete the draft in Confluence when you are finished with it.

### 5–6. Convert the diagrams to Miro

The kit never calls Miro, and a script cannot call Miro's connector, so an
agent with the connector does the board work. `miro-prepare` makes that a
handoff:

```bash
python3 examples/confluence-tdd-flow/flow.py miro-prepare tdd.md
```

It prints JSON with a `board` to create (`--board-name`, default "TDD Flow
Example (throwaway)"), the agent's steps, and a create packet for every
diagram. The packets do not depend on the board, so they exist before it does.
To use a board you already have, pass `--board-url`. The agent then:

1. Asks you before creating anything, then creates the board with the
   connector's `board_create` (skipped when you gave `--board-url`).
2. Loads the composer skill (`canvas_get_canvas_composer_skill`).
3. Passes each packet's `svg` to `canvas_create_from_svg` for the board.
4. Records each returned URL, which has `focusWidget`:

   ```bash
   python3 examples/confluence-tdd-flow/flow.py miro-bind tdd.md \
     --heading "System Context" \
     --miro-url "https://miro.com/app/board/uXjVExample=/?focusWidget=3458764512345678901"
   ```

   Repeat for "Delivery Sequence" and "Message States". The bind stores a hash
   of each diagram, so a later check can tell whether the board still matches
   the Markdown. To refresh a changed diagram, read the live widget with
   `canvas_read_as_svg` (never a hand-written stub, which can move the
   widget), run `prepare --live-svg`, and follow the
   [Miro helper guide](../../docs/tools/miro-mermaid-helper.md).

Look at the diagrams at the width reviewers will see; successful conversion
proves structure, not that labels do not overlap. A board created this way is
yours to delete when you are done.

### 7. Render

```bash
python3 examples/confluence-tdd-flow/flow.py render tdd.md --output body.xml
```

Pass `--existing current.xml` (the page's current storage) to keep its inline
comments and native Miro macros. `push` does this for you from the draft it
reads.

### 8. Sync to the draft

Create a short-lived scoped token at
<https://id.atlassian.com/manage-profile/security/api-tokens>: app Confluence,
scopes `read:page:confluence` and `write:page:confluence`, about seven days.
Store it in Keychain without displaying it:

```zsh
read -s "ATLASSIAN_TOKEN_INPUT?Paste the Atlassian token, then press Return: "
echo
security add-generic-password -U -a "<atlassian-email>" \
  -s "Confluence TDD Flow API" -w "$ATLASSIAN_TOKEN_INPUT"
unset ATLASSIAN_TOKEN_INPUT
```

Never paste the token into chat, a file, or a command argument. Pass your
site and email (neither is secret) as options, or set `CONFLUENCE_SITE` and
`CONFLUENCE_EMAIL`:

```bash
# Read-only: confirm the exact draft, and save a pre-write backup.
python3 examples/confluence-tdd-flow/flow.py read-draft tdd.md \
  --site "<site>.atlassian.net" --email "<atlassian-email>"

# Dry run: render against the live draft and report what would be written.
python3 examples/confluence-tdd-flow/flow.py push tdd.md \
  --site "<site>.atlassian.net" --email "<atlassian-email>"

# Write the draft, after you have reviewed the dry run.
python3 examples/confluence-tdd-flow/flow.py push tdd.md \
  --site "<site>.atlassian.net" --email "<atlassian-email>" --yes
```

What `push` does, in order:

1. Resolves the cloud ID from `https://<site>/_edge/tenant_info`. Scoped
   tokens work only through `api.atlassian.com/ex/confluence/<cloud-id>/…`.
2. Reads the draft (`body-format=storage`, `get-draft=true`) and stops unless
   the page id, title, `draft` status, and version (`--expected-version`,
   default 1) match the binding.
3. Saves the read-back JSON and storage under `--backup-dir` (default: a
   `confluence-tdd-flow` folder in the system temp directory).
4. Renders the Markdown with the draft's storage as `existing_storage`, and
   prints the target, structure counts, and whether the Markdown changed since
   the last recorded push. **Stops here unless `--yes`.**
5. Re-reads immediately before the write and stops if anything, including the
   body, changed since the first read.
6. Sends `PUT /pages/<id>` with `status: "draft"` and `version.number: 1`
   (a standalone draft takes version 1) and the page's own `spaceId`.
7. Reads the draft back and checks identity, `draft` status, table, code-macro
   and `<h1>` counts, that every heading is present, and that no repo-local
   path or `.md` name is visible. Confluence normalizes storage, so it compares
   structure, not bytes.
8. Only after that passes, records a `lastPushedSha256` in the binding. It
   hashes the Markdown without the binding, so recording does not change it.

Then, as a person:

- Open the draft in the Confluence editor and confirm **every Miro embed shows
  the board, not a link**. Embed markers in storage do not prove it renders.
  Check task columns, assignees, and diagram labels too.
- Publish it there yourself, choosing whether to notify watchers.
- Revoke the token at the Atlassian page above (the authoritative cleanup),
  then remove the Keychain entry:

  ```zsh
  security delete-generic-password -a "<atlassian-email>" -s "Confluence TDD Flow API"
  ```

### When a write fails

| Result | Meaning and next step |
| --- | --- |
| Guard mismatch | Nothing was written. Fix the target or binding, or ask whoever edited the page. |
| HTTP 401 / 403 | Check token expiry, email, scopes, organization token policy, and page permissions. |
| HTTP 400 about draft versions | Nothing was written. Re-read the draft and use the version the server requires. Never switch to `status: "current"`; that would publish. |
| Storage rejected | Fix the local conversion. Do not fall back to raw Markdown or publish. |
| Verification failed | The draft was written but does not match. Do not publish; restore from the backup only with explicit approval. |

`acli` 1.3.18 can read pages but has no `page create` or `page update`
command, so the write goes through the REST API. If `acli confluence page
--help` in your version gains an update command, or an Atlassian connector
exposes draft writes, prefer those and keep the same guards.

## A Published Page

This example refuses a binding with `status="current"`. Updating a published
page as its draft is a separate, riskier flow: it needs a new entry in the
document's version history, a check that no unpublished draft would be
discarded, and a trial on a throwaway page first. Do not adapt this example to
it without that review.

## Confluence Flags

`acli confluence page view` (used by the downloader and for direct reads):

| Flag | Effect |
| --- | --- |
| `--id ID` | Page to view. |
| `--json` | Machine-readable output. |
| `--body-format storage` | Include the body in that format (`storage`, `atlas_doc_format`, `view`). |
| `--include-direct-children` | List child pages. |
| `--include-version`, `--include-versions` | Version object, or the version list. |
| `--include-labels` | Labels. |
| `--status current,draft,archived` | Filter by status. |
| `--get-draft` | Return the draft version when you can access one. |
| `--version N` | A specific version. |
| `--include-properties`, `--include-operations`, `--include-collaborators` | Extra metadata. |

Downloader flags (`flow.py download` passes these on):

| Flag | Effect |
| --- | --- |
| `--recursive` | All descendants, not only direct children. |
| `--include-drafts` | Include draft pages you can access. |
| `--include-parent` | Also write the parent page. |
| `--page-ids FILE` | Pin page links to exact IDs. |
| `--profile NAME` | Cleanup profile: `tdd` (default), `generic`, or `system-doc`. |
| `--check` | Write nothing. |
| `--force` | Replace files from an earlier run. |

`download-page` options: `--output`, `--draft`, `--check`, `--force`,
`--page-ids`, `--profile`.

`push` and `read-draft` options: `--site`, `--email`, `--keychain-service`,
`--expected-version`, `--backup-dir`, and for `push` `--message` and
`--yes`. `create-draft` takes the same API options plus `--parent-id`,
`--parent-title`, `--title`, `--force`, and `--yes`.

Other `acli confluence` groups: `space` (`list`, `view`, `create`, …), `blog`,
and `auth` (`login`, `logout`, `status`, `switch`). `acli rovodev` is a separate
sign-in and is for read-only questions across pages, not for this flow.
