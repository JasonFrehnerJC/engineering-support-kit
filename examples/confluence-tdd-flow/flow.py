#!/usr/bin/env python3
"""Step-by-step Confluence TDD flow, modeled on a guarded draft sync.

Each subcommand is one step of the flow in README.md. The flow:

* reads Confluence through `acli` (sign-in stays in `acli`);
* prepares Miro packets for an agent with Miro's connector (it never calls Miro);
* renders repository Markdown to Confluence storage with the kit;
* creates an empty throwaway *draft* under a parent page, and writes only to a
  draft, through the scoped-token gateway, after guards on page id, title,
  status and version, and verifies the result.

It never publishes. `push` is a dry run unless given --yes. The API token is
read from the macOS Keychain inside the command and is never printed, stored,
or taken from a command argument.

    python3 examples/confluence-tdd-flow/flow.py --help
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Sequence

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "scripts"))

import download_confluence_children as downloader  # noqa: E402
import markdown_to_confluence_storage as renderer  # noqa: E402  (needs Markdown at render time)
import miro_mermaid_helper as miro  # noqa: E402

DRAFT = HERE / "tdd-dummy.md"
GATEWAY = "https://api.atlassian.com/ex/confluence"
KEYCHAIN_SERVICE = "Confluence TDD Flow API"
PAGE_RE = re.compile(r"(?m)^<!--[ \t]+confluence:page:[ \t]*(.*?)[ \t]+-->[ \t]*\n?")
ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


class FlowError(Exception):
    pass


# Services (injectable for tests) --------------------------------------------

def real_acli(arguments: Sequence[str]) -> "tuple[int, str]":
    if shutil.which("acli") is None:
        raise FlowError("Atlassian CLI (`acli`) is not on PATH.")
    result = subprocess.run(["acli", *arguments], capture_output=True, text=True, check=False)
    return result.returncode, (result.stdout if result.returncode == 0 else result.stdout + result.stderr)


def real_sender(method: str, url: str, headers: dict, body: Optional[bytes]) -> "tuple[int, str]":
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https hosts
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def keychain_token(email: str, service: str) -> str:
    result = subprocess.run(["security", "find-generic-password", "-a", email, "-s", service, "-w"],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0 or not result.stdout.strip():
        raise FlowError(f"No Keychain entry '{service}' for that email. Store a scoped token first (see README).")
    return result.stdout.strip()


@dataclass
class Services:
    acli: Callable = real_acli
    sender: Callable = real_sender
    token_source: Callable = keychain_token
    env: dict = field(default_factory=lambda: dict(os.environ))
    out: Callable = print


# Page binding: <!-- confluence:page: id="…" title="…" status="draft" -------

def parse_binding(markdown: str) -> dict:
    matches = list(PAGE_RE.finditer(markdown))
    if len(matches) != 1:
        raise FlowError(f"Expected exactly one confluence:page directive, found {len(matches)}. Run bind-page.")
    attrs = dict(ATTR_RE.findall(matches[0].group(1)))
    for key in ("id", "title", "status"):
        if not attrs.get(key):
            raise FlowError(f"confluence:page directive needs {key}.")
    if attrs["status"] not in ("draft", "current"):
        raise FlowError("confluence:page status must be draft or current.")
    if attrs.get("draftShareId") and attrs["status"] != "draft":
        raise FlowError("draftShareId is valid only for drafts.")
    return attrs


def strip_binding(markdown: str) -> str:
    return PAGE_RE.sub("", markdown, count=1)


def write_binding(markdown: str, attrs: dict) -> str:
    directive = "<!-- confluence:page: " + " ".join(f'{k}="{v}"' for k, v in attrs.items()) + " -->\n"
    body = strip_binding(markdown)
    lines = body.split("\n")
    if not lines or not lines[0].startswith("# "):
        raise FlowError("The document must start with a '# Title' line.")
    rest = "\n".join(lines[1:]).lstrip("\n")
    return f"{lines[0]}\n\n{directive}\n{rest}"


def source_sha(markdown: str) -> str:
    """Fingerprint of the Markdown without the binding, so recording a push does not change it."""
    return hashlib.sha256(strip_binding(markdown).encode("utf-8")).hexdigest()


# Step 1: login ---------------------------------------------------------------

def step_login(args, svc: Services) -> int:
    code, text = svc.acli(["confluence", "auth", "status"])
    svc.out(text.strip())
    if code == 0:
        svc.out("Signed in.")
        return 0
    if args.web:
        svc.out("Opening the browser sign-in; finish it there.")
        return svc.acli(["confluence", "auth", "login", "--web"])[0]
    svc.out("Not signed in. Run one of these yourself:\n  acli confluence auth login\n  acli confluence auth switch   # if more than one account")
    return 1


# Step 2: download ------------------------------------------------------------

def step_download(args, svc: Services) -> int:
    command = [args.parent_id, "--output", str(args.output)]
    for flag, enabled in (("--recursive", args.recursive), ("--include-drafts", args.include_drafts),
                          ("--include-parent", args.include_parent), ("--check", args.check),
                          ("--force", args.force)):
        if enabled:
            command.append(flag)
    if args.page_ids:
        command += ["--page-ids", str(args.page_ids)]
    command += ["--profile", args.profile]
    return downloader.main(command)


# Step 2b: download one page --------------------------------------------------

def page_id_from(value: str) -> str:
    """Accept a numeric page ID or a Confluence page URL."""
    if re.fullmatch(r"\d+", value):
        return value
    match = re.search(r"/pages/(\d+)", value)
    if not match:
        raise FlowError(f"Expected a numeric page ID or a Confluence page URL, got: {value}")
    return match.group(1)


def step_download_page(args, svc: Services) -> int:
    """Download one page, not its children, as local Markdown. Read-only against Confluence."""
    page_id = page_id_from(args.page)

    def runner(arguments):
        code, text = svc.acli(list(arguments))
        if code != 0:
            raise FlowError(f"Atlassian CLI failed: {text.strip()[:300]}")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise FlowError(f"Atlassian CLI returned invalid JSON: {exc}")

    output = args.output or Path(f"confluence-{page_id}")
    options = downloader.DownloadOptions(
        parent_id=page_id, output_dir=output, recursive=False, include_drafts=args.draft, include_parent=True,
        force=args.force, check_only=args.check, profile=args.profile,
        page_ids=downloader.load_page_ids(args.page_ids) if args.page_ids else {})
    try:
        payload = downloader.fetch_page(page_id, runner, status="draft" if args.draft else "current")
        markdown, warnings = downloader.convert_page(payload, options)
        summary = downloader.page_summary(payload)
    except (downloader.DownloadError, downloader.converter.ConversionError) as exc:
        raise FlowError(str(exc))
    path = output / downloader.output_name(summary)
    svc.out(f"Page: {summary.title} ({summary.id}, status {summary.status})\n"
            f"Conversion warnings: {len(warnings)}" + "".join(f"\n  {w}" for w in warnings))
    if args.check:
        svc.out("Check only; wrote no files.")
        return 0
    if path.exists() and not args.force:
        raise FlowError(f"Refusing to overwrite {path}. Use --force to replace it.")
    output.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")
    svc.out(f"Wrote {path}")
    return 0


# Step 3: draft, and bind-page for a draft you made by hand ---------------

def step_draft(args, svc: Services) -> int:
    if args.output.exists() and not args.force:
        raise FlowError(f"{args.output} exists; pass --force to replace it.")
    args.output.write_text(DRAFT.read_text(encoding="utf-8"), encoding="utf-8")
    svc.out(f"Wrote the dummy TDD to {args.output}")
    return 0


def step_bind_page(args, svc: Services) -> int:
    """Bind the Markdown to an existing empty Confluence draft."""
    if '"' in args.title:
        raise FlowError('The title cannot contain a double quote (")')
    attrs = {"id": args.page_id, "title": args.title, "status": "draft"}
    if args.draft_share_id:
        attrs["draftShareId"] = args.draft_share_id
    text = args.file.read_text(encoding="utf-8")
    try:
        previous = parse_binding(text)
    except FlowError:
        previous = {}
    for key in ("lastPushedSha256",):  # keep push history only for the same page
        if previous.get("id") == args.page_id and key in previous:
            attrs[key] = previous[key]
    args.file.write_text(write_binding(text, attrs), encoding="utf-8")
    svc.out(f"Bound {args.file} to draft {args.page_id}.")
    return 0


# Steps 5-6: Miro -------------------------------------------------------------

def _helper(argv: list) -> dict:
    import contextlib
    import io
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = miro.main(argv)
    if code != 0:
        raise FlowError(f"miro_mermaid_helper {argv[0]} failed.")
    text = buffer.getvalue().strip()
    return json.loads(text) if text.startswith(("{", "[")) else {}


def step_miro_prepare(args, svc: Services) -> int:
    """Print the Miro handoff: a board to create, then one create packet per diagram.

    The packets do not depend on the board, so they are ready before it exists.
    An agent with Miro's connector creates the board, sends each packet, and
    returns the URLs for miro-bind. A script cannot call the connector.
    """
    count = len(miro.MERMAID_BLOCK_RE.findall(args.file.read_text(encoding="utf-8")))
    packets = []
    for index in range(1, count + 1):
        argv = ["prepare", str(args.file), "--index", str(index)]
        if args.board_url:
            argv += ["--board-url", args.board_url]
        packet = _helper(argv)
        packets.append({"index": index, "heading": packet["selection"]["heading"],
                        "sourceSha256": packet["sourceSha256"], "packet": packet})
    board = ({"existing": args.board_url} if args.board_url
             else {"create": {"name": args.board_name[:60], "tool": "board_create"}})
    svc.out(json.dumps({
        "board": board,
        "agentSteps": [
            "Confirm with the person before creating a board or writing to one.",
            "Create the board with the connector's board_create (skip when board.existing is set).",
            "Load the composer skill (canvas_get_canvas_composer_skill).",
            "For each packet, call canvas_create_from_svg with the board URL and the packet's svg.",
            "Run miro-bind with each returned URL (it has focusWidget).",
        ],
        "packets": packets,
    }, indent=2))
    return 0


def step_miro_bind(args, svc: Services) -> int:
    check = _helper(["check", str(args.file), "--heading", args.heading])
    _helper(["bind", str(args.file), "--heading", args.heading, "--miro-url", args.miro_url, "--write",
             "--record-sync", "--source-sha256", check["sourceSha256"]])
    svc.out(f"Bound '{args.heading}'.")
    return 0


# Step 7: render --------------------------------------------------------------

def render(markdown: str, existing: Optional[str]) -> str:
    try:
        return renderer.render_storage(strip_binding(markdown), existing_storage=existing)
    except ImportError:
        raise FlowError("Rendering needs the Markdown package: python3 -m pip install Markdown==3.8.2")
    except renderer.ConversionError as exc:
        raise FlowError(f"Cannot render: {exc}")


def step_render(args, svc: Services) -> int:
    existing = args.existing.read_text(encoding="utf-8") if args.existing else None
    body = render(args.file.read_text(encoding="utf-8"), existing)
    args.output.write_text(body, encoding="utf-8")
    svc.out(f"Wrote {args.output} ({len(body)} characters)")
    return 0


# Confluence gateway ----------------------------------------------------------

def describe_call(method: str, url: str) -> str:
    """Name a request without the host or any query, so errors say which call failed."""
    path = url.split("?")[0]
    if path.endswith("/_edge/tenant_info"):
        return f"{method} tenant_info"
    return f"{method} {path.split('/wiki/api/v2/')[-1]}"


def hint_for(status: int) -> str:
    if status == 404:
        return ("\n  404 on a page usually means the page id is wrong, this account cannot view it, "
                "or the Keychain token belongs to a different account or site.")
    if status in (401, 403):
        return "\n  Check token expiry, the email, the token's scopes, and the page's permissions."
    return ""


class Gateway:
    def __init__(self, svc: Services, args) -> None:
        self.svc = svc
        site = args.site or svc.env.get("CONFLUENCE_SITE")
        self.email = args.email or svc.env.get("CONFLUENCE_EMAIL")
        if not site or not self.email:
            raise FlowError("Pass --site and --email (or set CONFLUENCE_SITE and CONFLUENCE_EMAIL). Neither is secret.")
        self.site, self.service = site, args.keychain_service
        cloud = self._call("GET", f"https://{self.site}/_edge/tenant_info", authenticated=False)
        self.base = f"{GATEWAY}/{cloud['cloudId']}/wiki/api/v2"

    def _call(self, method: str, url: str, payload: Optional[dict] = None, *, authenticated: bool = True) -> dict:
        headers = {"Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if authenticated:
            token = self.svc.token_source(self.email, self.service)  # read per call, never kept
            headers["Authorization"] = "Basic " + base64.b64encode(f"{self.email}:{token}".encode()).decode()
            del token
        status, text = self.svc.sender(method, url, headers, json.dumps(payload).encode() if payload is not None else None)
        if status not in (200, 201):
            raise FlowError(f"{describe_call(method, url)} returned HTTP {status}: {text[:300]}{hint_for(status)}")
        return json.loads(text)

    def read_draft(self, page_id: str) -> dict:
        return self._call("GET", f"{self.base}/pages/{page_id}?body-format=storage&get-draft=true")

    def read_page(self, page_id: str) -> dict:
        return self._call("GET", f"{self.base}/pages/{page_id}")

    def create_draft(self, payload: dict) -> dict:
        return self._call("POST", f"{self.base}/pages", payload)

    def write_draft(self, page_id: str, payload: dict) -> dict:
        return self._call("PUT", f"{self.base}/pages/{page_id}", payload)


def storage_of(page: dict) -> str:
    return page.get("body", {}).get("storage", {}).get("value", "")


def check_guards(page: dict, binding: dict, expected_version: int) -> None:
    problems = []
    if str(page.get("id")) != binding["id"]:
        problems.append(f"id {page.get('id')} != {binding['id']}")
    if page.get("title") != binding["title"]:
        problems.append(f"title {page.get('title')!r} != {binding['title']!r}")
    if page.get("status") != "draft":
        problems.append(f"status is {page.get('status')!r}, not 'draft'")
    version = page.get("version", {}).get("number")
    if version != expected_version:
        problems.append(f"version {version} != expected {expected_version}")
    if problems:
        raise FlowError("Stopping without writing. Guard mismatch: " + "; ".join(problems))


def visible_text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def structure(storage: str) -> dict:
    return {
        "tables": storage.count("<table"),
        "code macros": len(re.findall(r'ac:name="code"', storage)),
        "h1": len(re.findall(r"<h1[ >]", storage)),
        "miro embeds": storage.count('data-card-appearance="embed"') + len(re.findall(r'ac:name="miro"', storage)),
        "headings": [visible_text(m) for m in re.findall(r"<h[1-6][^>]*>(.*?)</h[1-6]>", storage, re.S)],
    }


def verify(expected: str, live: str) -> "tuple[list, list]":
    """Compare structure, not bytes: Confluence normalizes storage XHTML."""
    want, have = structure(expected), structure(live)
    failures = []
    for key in ("tables", "code macros", "h1"):
        if want[key] != have[key]:
            failures.append(f"{key}: expected {want[key]}, found {have[key]}")
    missing = [h for h in want["headings"] if h not in have["headings"]]
    if missing:
        failures.append(f"missing headings: {missing}")
    if not live.strip():
        failures.append("body is empty")
    leaked = re.findall(r"[\w./-]+\.md\b|confluence:(?:omit|page)", visible_text(live))
    if leaked:
        failures.append(f"repo-local names visible on the page: {sorted(set(leaked))}")
    notes = []
    if want["miro embeds"] != have["miro embeds"]:
        notes.append(f"miro embeds: expected {want['miro embeds']}, found {have['miro embeds']}")
    return failures, notes


# Step 4: create the throwaway draft -------------------------------------------

def step_create_draft(args, svc: Services) -> int:
    """Create an empty draft under a parent page and bind the Markdown to it. Dry run unless --yes."""
    text = args.file.read_text(encoding="utf-8")
    try:
        existing = parse_binding(text)
    except FlowError:
        existing = None
    if existing and not args.force:
        raise FlowError(f"{args.file} is already bound to page {existing['id']}; pass --force to bind a new draft.")
    api = Gateway(svc, args)
    parent = api.read_page(args.parent_id)
    if args.parent_title and parent.get("title") != args.parent_title:
        raise FlowError(f"Parent title {parent.get('title')!r} != expected {args.parent_title!r}. Stopping.")
    if parent.get("status") != "current":
        raise FlowError(f"Parent page status is {parent.get('status')!r}; it must be a published page.")
    title = args.title or f"TDD Flow Example (throwaway) {datetime.date.today().isoformat()}"
    if '"' in title:
        raise FlowError('The title cannot contain a double quote (")')
    payload = {"spaceId": parent["spaceId"], "status": "draft", "title": title, "parentId": args.parent_id,
               "body": {"representation": "storage",
                        "value": "<p>Throwaway draft created by the TDD flow example. Safe to delete.</p>"}}
    svc.out(f"Parent: {parent['id']} '{parent['title']}' (space {parent['spaceId']})\n"
            f"Would create: DRAFT '{title}' under that parent, then bind {args.file} to it.")
    if not args.yes:
        svc.out("Dry run. Add --yes to create the draft. It stays unpublished.")
        return 0
    created = api.create_draft(payload)
    page = api.read_draft(str(created["id"]))
    if page.get("status") != "draft" or page.get("title") != title:
        raise FlowError(f"Created page {created.get('id')} did not read back as the expected draft; check Confluence.")
    attrs = {"id": str(page["id"]), "title": title, "status": "draft"}
    args.file.write_text(write_binding(text, attrs), encoding="utf-8")
    version = page.get("version", {}).get("number")
    svc.out(f"Created draft {page['id']} '{title}' (version {version}) and bound {args.file}.")
    if version != args.expected_version:
        svc.out(f"Note: its version is {version}; pass --expected-version {version} to read-draft and push.")
    svc.out("Delete it from Confluence when you are finished (drafts appear under your drafts; discard it there).")
    return 0


# Step 8: read-draft and push ---------------------------------------------

def _prepare(args, svc: Services):
    markdown = args.file.read_text(encoding="utf-8")
    binding = parse_binding(markdown)
    if binding["status"] != "draft":
        raise FlowError("This example writes only to drafts. A published page (status=\"current\") needs the "
                        "reviewed, version-checked flow described in the README; it is not implemented here.")
    api = Gateway(svc, args)
    before = api.read_draft(binding["id"])
    check_guards(before, binding, args.expected_version)
    return markdown, binding, api, before


def _backup(before: dict, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"confluence-draft-{before['id']}-before.json"
    path.write_text(json.dumps(before, indent=2), encoding="utf-8")
    path.chmod(0o600)
    xml = folder / f"confluence-draft-{before['id']}-before.xml"
    xml.write_text(storage_of(before), encoding="utf-8")
    xml.chmod(0o600)
    return path


def step_read_draft(args, svc: Services) -> int:
    """Read-only: confirm the exact draft the Markdown is bound to, and save a backup."""
    markdown, binding, api, before = _prepare(args, svc)
    path = _backup(before, args.backup_dir)
    svc.out(f"Draft {before['id']} '{before['title']}' status={before['status']} "
            f"version={before['version']['number']} space={before.get('spaceId')} "
            f"bodyLength={len(storage_of(before))}\nGuards passed. Backup: {path}")
    return 0


def step_push(args, svc: Services) -> int:
    markdown, binding, api, before = _prepare(args, svc)
    backup = _backup(before, args.backup_dir)
    body = render(markdown, storage_of(before))
    report = structure(body)
    pushed = binding.get("lastPushedSha256")
    changed = "unknown (no earlier push recorded)" if not pushed else ("no" if pushed == source_sha(markdown) else "yes")
    payload = {"id": binding["id"], "status": "draft", "title": binding["title"], "spaceId": before["spaceId"],
               "body": {"representation": "storage", "value": body},
               "version": {"number": 1, "message": args.message}}  # a standalone draft takes version 1
    svc.out(f"Target: draft {binding['id']} '{binding['title']}' (space {before['spaceId']}, version "
            f"{before['version']['number']})\nWould send: PUT /pages/{binding['id']} status=draft version=1 "
            f"body={len(body)} characters\nStructure: tables={report['tables']} code={report['code macros']} "
            f"miro embeds={report['miro embeds']} headings={len(report['headings'])}\n"
            f"Markdown changed since last push: {changed}\nPre-write backup: {backup}")
    if not args.yes:
        svc.out("Dry run. Review the above, then add --yes to write the draft. This never publishes.")
        return 0

    again = api.read_draft(binding["id"])  # re-read immediately before the write
    check_guards(again, binding, args.expected_version)
    if storage_of(again) != storage_of(before):
        raise FlowError("The draft changed since it was read. Stopping without writing; review and rerun.")
    api.write_draft(binding["id"], payload)

    after = api.read_draft(binding["id"])
    if str(after.get("id")) != binding["id"] or after.get("title") != binding["title"] or after.get("status") != "draft":
        raise FlowError("Read-back identity or draft status changed. Do not publish; restore from the backup if needed.")
    failures, notes = verify(body, storage_of(after))
    if failures:
        raise FlowError("Verification failed. Do not publish; the backup is " + str(backup) + ".\n  " + "\n  ".join(failures))
    args.file.write_text(write_binding(markdown, {**binding, "lastPushedSha256": source_sha(markdown)}), encoding="utf-8")
    svc.out("Draft written and verified (id, title, status draft, tables, code macros, headings, no repo paths).")
    for note in notes:
        svc.out(f"Note: {note}")
    svc.out(f"Published: no.\nBackup: {backup}\n"
            "Next: open the draft in the Confluence editor and confirm every Miro embed shows the board, not a link; "
            "publish there yourself. Then revoke the short-lived token and delete the Keychain entry (see README).")
    return 0


# CLI -------------------------------------------------------------------------

def add_api_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("file", type=Path, help="Markdown bound with bind-page.")
    parser.add_argument("--site", help="<site>.atlassian.net (or CONFLUENCE_SITE).")
    parser.add_argument("--email", help="Atlassian account email (or CONFLUENCE_EMAIL).")
    parser.add_argument("--keychain-service", default=KEYCHAIN_SERVICE)
    parser.add_argument("--expected-version", type=int, default=1, help="Version the draft must be at (default 1).")
    parser.add_argument("--backup-dir", type=Path, default=Path(tempfile.gettempdir()) / "confluence-tdd-flow")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    steps = parser.add_subparsers(dest="step", required=True)

    s = steps.add_parser("login", help="Check the acli sign-in; print how to sign in if needed.")
    s.add_argument("--web", action="store_true", help="Run `acli confluence auth login --web` when signed out.")

    s = steps.add_parser("download", help="Download a page's children as Markdown (wraps the downloader).")
    s.add_argument("parent_id")
    s.add_argument("--output", type=Path, required=True)
    for flag in ("recursive", "include-drafts", "include-parent", "check", "force"):
        s.add_argument(f"--{flag}", action="store_true")
    s.add_argument("--page-ids", type=Path)
    s.add_argument("--profile", choices=("tdd", "generic", "system-doc"), default="tdd")

    s = steps.add_parser("download-page", help="Download one page (not its children) as local Markdown.")
    s.add_argument("page", help="Numeric page ID or a Confluence page URL.")
    s.add_argument("--output", type=Path, help="Destination folder (default: ./confluence-<page id>).")
    s.add_argument("--draft", action="store_true", help="Read the page's draft version instead of the published one.")
    s.add_argument("--check", action="store_true", help="Fetch and convert; write nothing.")
    s.add_argument("--force", action="store_true")
    s.add_argument("--page-ids", type=Path)
    s.add_argument("--profile", choices=("tdd", "generic", "system-doc"), default="tdd")

    s = steps.add_parser("draft", help="Write the dummy TDD with Mermaid diagrams.")
    s.add_argument("--output", type=Path, default=Path("tdd.md"))
    s.add_argument("--force", action="store_true")

    s = steps.add_parser("bind-page", help="Bind the Markdown to an existing empty Confluence draft.")
    s.add_argument("file", type=Path)
    s.add_argument("--page-id", required=True)
    s.add_argument("--title", required=True, help="Exact title of the draft in Confluence.")
    s.add_argument("--draft-share-id")

    s = steps.add_parser("create-draft", help="Create an empty draft under a parent page and bind the Markdown to it.")
    add_api_options(s)
    s.add_argument("--parent-id", required=True, help="Published page the draft is created under.")
    s.add_argument("--parent-title", help="Expected parent title; stops if it differs.")
    s.add_argument("--title", help="Draft title (default: a dated throwaway title).")
    s.add_argument("--force", action="store_true", help="Bind a new draft even if the file is already bound.")
    s.add_argument("--yes", action="store_true", help="Actually create the draft (it stays unpublished).")

    s = steps.add_parser("miro-prepare", help="Print the Miro handoff: board to create plus a packet per diagram.")
    s.add_argument("file", type=Path)
    s.add_argument("--board-url", help="Use this existing board instead of creating one.")
    s.add_argument("--board-name", default="TDD Flow Example (throwaway)")

    s = steps.add_parser("miro-bind", help="Record the widget URL Miro returned for one diagram.")
    s.add_argument("file", type=Path)
    s.add_argument("--heading", required=True)
    s.add_argument("--miro-url", required=True)

    s = steps.add_parser("render", help="Render Markdown to Confluence storage XHTML.")
    s.add_argument("file", type=Path)
    s.add_argument("--output", type=Path, required=True)
    s.add_argument("--existing", type=Path, help="Current page storage, to keep comments and Miro macros.")

    s = steps.add_parser("read-draft", help="Read-only: confirm the bound draft and save a backup.")
    add_api_options(s)

    s = steps.add_parser("push", help="Write the Markdown to the bound DRAFT (never publishes). Dry run unless --yes.")
    add_api_options(s)
    s.add_argument("--message", default="Sync from repo-local Markdown")
    s.add_argument("--yes", action="store_true", help="Actually write the draft (never publishes).")
    return parser


HANDLERS = {"login": step_login, "download": step_download, "download-page": step_download_page, "draft": step_draft, "bind-page": step_bind_page, "create-draft": step_create_draft,
            "miro-prepare": step_miro_prepare, "miro-bind": step_miro_bind, "render": step_render,
            "read-draft": step_read_draft, "push": step_push}


def main(argv: Optional[Sequence[str]] = None, services: Optional[Services] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return HANDLERS[args.step](args, services or Services())
    except FlowError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
