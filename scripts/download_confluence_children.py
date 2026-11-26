#!/usr/bin/env python3
"""Download a Confluence page's child pages as Markdown through the Atlassian CLI.

The tool runs `acli confluence page view` with the user's own Atlassian CLI
sign-in, so it holds no credentials or site addresses. Each page's storage
body is converted with the kit's offline Confluence export converter, and an
`index.md` lists the pages. Reading stops rather than writing a partial tree
when Confluence reports more children than the CLI returned.
Standard library only; requires `acli` on PATH.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import html
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Callable, Sequence, Tuple


CONVERTER_PATH = Path(__file__).with_name("convert_confluence_export.py")
CONVERTER_SPEC = importlib.util.spec_from_file_location("convert_confluence_export", CONVERTER_PATH)
if CONVERTER_SPEC is None or CONVERTER_SPEC.loader is None:
    raise RuntimeError(f"Could not load Confluence converter: {CONVERTER_PATH}")
converter = importlib.util.module_from_spec(CONVERTER_SPEC)
sys.modules[CONVERTER_SPEC.name] = converter
CONVERTER_SPEC.loader.exec_module(converter)


class DownloadError(RuntimeError):
    pass


@dataclass(frozen=True)
class PageSummary:
    id: str
    title: str
    status: str
    parent_id: str | None = None


@dataclass(frozen=True)
class DownloadOptions:
    parent_id: str
    output_dir: Path
    recursive: bool
    include_drafts: bool
    include_parent: bool
    force: bool
    check_only: bool
    profile: str
    # Host rules passed through to the converter (see its guide).
    table_headers: Sequence[Tuple[str, ...]] = ()
    text_only_link_markers: Sequence[str] = ()


@dataclass
class DownloadResult:
    root: PageSummary
    pages: list[PageSummary]
    markdown_by_page: dict[str, str]
    warnings_by_page: dict[str, list[str]]


JsonRunner = Callable[[Sequence[str]], dict]


def fail(message: str) -> None:
    raise DownloadError(message)


def parse_args(
    argv: Sequence[str],
    *,
    table_headers: Sequence[Tuple[str, ...]] = (),
    text_only_link_markers: Sequence[str] = (),
) -> DownloadOptions:
    parser = argparse.ArgumentParser(
        description="Download a Confluence page's child pages as repo-friendly Markdown through Atlassian CLI."
    )
    parser.add_argument("parent_id", help="Confluence page ID whose children should be downloaded.")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Destination directory. Defaults to ./confluence-<parent-id>.",
    )
    parser.add_argument("--recursive", action="store_true", help="Include all descendant pages, not only direct children.")
    parser.add_argument("--include-drafts", action="store_true", help="Include draft child pages when accessible.")
    parser.add_argument("--include-parent", action="store_true", help="Also write the index/parent page as Markdown.")
    parser.add_argument("--force", action="store_true", help="Replace existing generated Markdown files.")
    parser.add_argument("--check", action="store_true", help="Fetch and convert in memory without writing files.")
    parser.add_argument(
        "--profile",
        choices=sorted(converter.PROFILES),
        default="tdd",
        help="Existing Confluence conversion cleanup profile (default: tdd).",
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(r"\d+", args.parent_id):
        fail(f"Expected a numeric Confluence page ID, got: {args.parent_id}")
    output_dir = args.output or Path(f"confluence-{args.parent_id}")
    return DownloadOptions(
        parent_id=args.parent_id,
        output_dir=output_dir,
        recursive=args.recursive,
        include_drafts=args.include_drafts,
        include_parent=args.include_parent,
        force=args.force,
        check_only=args.check,
        profile=args.profile,
        table_headers=tuple(table_headers),
        text_only_link_markers=tuple(text_only_link_markers),
    )


def run_acli_json(arguments: Sequence[str]) -> dict:
    if shutil.which("acli") is None:
        fail("Atlassian CLI (`acli`) is not installed or is not on PATH.")
    result = subprocess.run(["acli", *arguments], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "unknown Atlassian CLI error"
        fail(f"Atlassian CLI failed: {detail}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        fail(f"Atlassian CLI returned invalid JSON: {exc}")
    if not isinstance(payload, dict):
        fail("Atlassian CLI returned an unexpected non-object JSON payload.")
    return payload


def page_summary(payload: dict, parent_id: str | None = None) -> PageSummary:
    try:
        return PageSummary(
            id=str(payload["id"]),
            title=str(payload["title"]),
            status=str(payload.get("status", "current")),
            parent_id=str(payload.get("parentId") or parent_id) if payload.get("parentId") or parent_id else None,
        )
    except KeyError as exc:
        fail(f"Confluence page response is missing {exc.args[0]!r}.")
    raise AssertionError


def fetch_page(page_id: str, runner: JsonRunner, *, status: str = "current", include_children: bool = False) -> dict:
    command = ["confluence", "page", "view", "--id", page_id, "--json"]
    if include_children:
        command.append("--include-direct-children")
    else:
        command.extend(["--body-format", "storage"])
    if status == "draft":
        command.extend(["--status", "draft", "--get-draft"])
    return runner(command)


def direct_children(payload: dict, parent_id: str) -> list[PageSummary]:
    container = payload.get("directChildren", {})
    meta = container.get("meta", {})
    if meta.get("hasMore"):
        fail(
            f"Confluence reports more direct children for page {parent_id} than `acli page view` returned; "
            "this CLI command exposes no child cursor, so stopping to avoid a partial download."
        )
    children: list[PageSummary] = []
    for item in container.get("results", []):
        if item.get("type") != "page":
            continue
        children.append(page_summary(item, parent_id=parent_id))
    return children


def discover_pages(options: DownloadOptions, runner: JsonRunner) -> tuple[PageSummary, list[PageSummary]]:
    root_payload = fetch_page(options.parent_id, runner, include_children=True)
    root = page_summary(root_payload)
    discovered: list[PageSummary] = []
    queued = direct_children(root_payload, root.id)
    seen = {root.id}
    while queued:
        child = queued.pop(0)
        if child.id in seen:
            continue
        seen.add(child.id)
        if child.status != "draft" or options.include_drafts:
            discovered.append(child)
        if options.recursive and (child.status != "draft" or options.include_drafts):
            child_payload = fetch_page(child.id, runner, status=child.status, include_children=True)
            queued.extend(direct_children(child_payload, child.id))
    return root, discovered


def slugify_title(title: str) -> str:
    slug = html.unescape(title).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug or "untitled"


def output_name(page: PageSummary) -> str:
    return f"{page.id}-{slugify_title(page.title)}.md"


def storage_html(payload: dict) -> str:
    body = payload.get("body", {}).get("storage", {}).get("value")
    if not isinstance(body, str):
        fail(f"Confluence page {payload.get('id', '<unknown>')} has no storage-format body.")
    title = html.escape(str(payload.get("title", "Untitled")))
    return f"<html><head><title>{title}</title></head><body>{body}</body></html>"


def confluence_url(payload: dict) -> str | None:
    links = payload.get("_links", {})
    base = links.get("base")
    webui = links.get("webui")
    return f"{base}{webui}" if base and webui else None


def convert_page(payload: dict, options: DownloadOptions) -> tuple[str, list[str]]:
    page = page_summary(payload)
    output_path = options.output_dir / output_name(page)
    conversion_options = converter.ConversionOptions(
        profile=converter.PROFILES[options.profile],
        input_path=Path(f"confluence-page-{page.id}.html"),
        output_path=output_path,
        write_output=False,
        overwrite=options.force,
        print_markdown=False,
        check_only=options.check_only,
        show_report=False,
        table_headers=options.table_headers,
        text_only_link_markers=options.text_only_link_markers,
    )
    markdown = converter.convert_html_to_markdown(storage_html(payload), options.text_only_link_markers)
    markdown = converter.normalize_markdown(markdown, conversion_options)
    source_url = confluence_url(payload)
    source_note = f"> Confluence source: {source_url} (page `{page.id}`, status `{page.status}`)." if source_url else (
        f"> Confluence page `{page.id}`, status `{page.status}`."
    )
    lines = markdown.splitlines()
    insertion = 1 if lines and lines[0].startswith("# ") else 0
    lines[insertion:insertion] = ["", source_note]
    markdown = "\n".join(lines).strip() + "\n"
    warnings = converter.collect_warnings(markdown)
    if re.search(r"<(?:ac|ri):", storage_html(payload), flags=re.IGNORECASE):
        warnings.append("Confluence storage macros or resource references may require manual cleanup")
    return markdown, warnings


def build_index(root: PageSummary, pages: Sequence[PageSummary], options: DownloadOptions, warnings: dict[str, list[str]]) -> str:
    scope = "all descendants" if options.recursive else "direct children"
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [
        f"# {root.title}",
        "",
        f"> Downloaded from Confluence page `{root.id}` on {generated}; scope: {scope}.",
        "",
        "## Pages",
        "",
    ]
    for page in pages:
        draft = " — draft" if page.status == "draft" else ""
        warning = f" — {len(warnings.get(page.id, []))} conversion warning(s)" if warnings.get(page.id) else ""
        lines.append(f"- [{page.title}](./{output_name(page)}){draft}{warning}")
    if not pages:
        lines.append("- No matching child pages found.")
    return "\n".join(lines) + "\n"


def run_download(options: DownloadOptions, runner: JsonRunner = run_acli_json) -> DownloadResult:
    root, pages = discover_pages(options, runner)
    markdown_by_page: dict[str, str] = {}
    warnings_by_page: dict[str, list[str]] = {}
    selected = ([root] if options.include_parent else []) + pages
    for summary in selected:
        payload = fetch_page(summary.id, runner, status=summary.status)
        markdown, warnings = convert_page(payload, options)
        markdown_by_page[summary.id] = markdown
        warnings_by_page[summary.id] = warnings
    return DownloadResult(root=root, pages=pages, markdown_by_page=markdown_by_page, warnings_by_page=warnings_by_page)


def write_result(result: DownloadResult, options: DownloadOptions) -> None:
    targets = [options.output_dir / output_name(page) for page in result.pages]
    if options.include_parent:
        targets.append(options.output_dir / output_name(result.root))
    targets.append(options.output_dir / "index.md")
    existing = [path for path in targets if path.exists()]
    if existing and not options.force:
        preview = ", ".join(str(path) for path in existing[:3])
        suffix = " ..." if len(existing) > 3 else ""
        fail(f"Refusing to overwrite existing output: {preview}{suffix}. Use --force to replace generated files.")
    options.output_dir.mkdir(parents=True, exist_ok=True)
    summaries = ([result.root] if options.include_parent else []) + result.pages
    for summary in summaries:
        (options.output_dir / output_name(summary)).write_text(result.markdown_by_page[summary.id], encoding="utf-8")
    index = build_index(result.root, result.pages, options, result.warnings_by_page)
    (options.output_dir / "index.md").write_text(index, encoding="utf-8")


def render_report(result: DownloadResult, options: DownloadOptions) -> str:
    draft_count = sum(page.status == "draft" for page in result.pages)
    warning_count = sum(len(items) for items in result.warnings_by_page.values())
    mode = "Check only; wrote no files" if options.check_only else f"Output: {options.output_dir}"
    return "\n".join(
        [
            f"Parent: {result.root.title} ({result.root.id})",
            f"Pages: {len(result.pages)} ({draft_count} draft)",
            f"Converted bodies: {len(result.markdown_by_page)}",
            f"Conversion warnings: {warning_count}",
            mode,
        ]
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    table_headers: Sequence[Tuple[str, ...]] = (),
    text_only_link_markers: Sequence[str] = (),
) -> int:
    try:
        options = parse_args(
            argv if argv is not None else sys.argv[1:],
            table_headers=table_headers,
            text_only_link_markers=text_only_link_markers,
        )
        result = run_download(options)
        if not options.check_only:
            write_result(result, options)
        print(render_report(result, options))
        return 0
    except (DownloadError, converter.ConversionError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
