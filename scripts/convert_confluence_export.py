#!/usr/bin/env python3
from __future__ import annotations

import argparse
import email
from email import policy
from html.parser import HTMLParser
from dataclasses import dataclass, field
from pathlib import Path
import hashlib
import html
import mimetypes
import re
import sys
import urllib.parse
from typing import Iterable, List, Mapping, Optional, Sequence


FORMAT_MULTIPART = "confluence-multipart"
FORMAT_HTML_DOCUMENT = "html-document"
FORMAT_HTML_FRAGMENT = "html-fragment"

MERMAID_STARTERS = (
    "classDiagram",
    "flowchart",
    "sequenceDiagram",
    "stateDiagram",
    "erDiagram",
    "journey",
    "gantt",
    "pie",
    "gitGraph",
    "mindmap",
    "timeline",
    "quadrantChart",
)

@dataclass(frozen=True)
class Profile:
    name: str
    add_conversion_note: bool
    strip_anchor_toc: bool
    generate_contents: bool
    normalize_mermaid: bool
    repair_pseudo_tables: bool
    aggressive_list_cleanup: bool


PROFILES = {
    "generic": Profile(
        name="generic",
        add_conversion_note=True,
        strip_anchor_toc=True,
        generate_contents=False,
        normalize_mermaid=True,
        repair_pseudo_tables=True,
        aggressive_list_cleanup=True,
    ),
    "tdd": Profile(
        name="tdd",
        add_conversion_note=True,
        strip_anchor_toc=True,
        generate_contents=True,
        normalize_mermaid=True,
        repair_pseudo_tables=True,
        aggressive_list_cleanup=True,
    ),
    "system-doc": Profile(
        name="system-doc",
        add_conversion_note=False,
        strip_anchor_toc=True,
        generate_contents=False,
        normalize_mermaid=True,
        repair_pseudo_tables=True,
        aggressive_list_cleanup=True,
    ),
}


@dataclass
class ConversionOptions:
    profile: Profile
    input_path: Path
    output_path: Path
    write_output: bool
    overwrite: bool
    print_markdown: bool
    check_only: bool
    show_report: bool
    generate_contents_override: Optional[bool] = None
    table_headers: Sequence[tuple[str, ...]] = ()
    text_only_link_markers: Sequence[str] = ()

    @property
    def generate_contents(self) -> bool:
        if self.generate_contents_override is not None:
            return self.generate_contents_override
        return self.profile.generate_contents


@dataclass
class ConversionReport:
    input_path: Path
    output_path: Path
    detected_format: str
    profile: str
    headings: int
    tables: int
    mermaid_blocks: int
    extracted_images: int = 0
    rewritten_image_refs: int = 0
    unresolved_local_image_refs: int = 0
    warnings: List[str] = field(default_factory=list)

    def render(self) -> str:
        lines = [
            f"Input: {self.input_path}",
            f"Output: {self.output_path}",
            f"Detected format: {self.detected_format}",
            f"Profile: {self.profile}",
            f"Headings: {self.headings}",
            f"Tables: {self.tables}",
            f"Mermaid blocks: {self.mermaid_blocks}",
            f"Extracted images: {self.extracted_images}",
            f"Rewritten image refs: {self.rewritten_image_refs}",
            f"Unresolved local image refs: {self.unresolved_local_image_refs}",
        ]
        if self.warnings:
            lines.append("Warnings:")
            for warning in self.warnings:
                lines.append(f"- {warning}")
        else:
            lines.append("Warnings: none")
        return "\n".join(lines)


class ConversionError(RuntimeError):
    pass


@dataclass
class Attachment:
    data: bytes
    media_type: str
    source_keys: set[str]
    suggested_name: str


@dataclass
class ExtractedHtml:
    html: str
    attachments: dict[str, Attachment]


def fail(message: str) -> None:
    raise ConversionError(message)


def parse_args(
    argv: Sequence[str],
    *,
    table_headers: Sequence[tuple[str, ...]] = (),
    text_only_link_markers: Sequence[str] = (),
) -> ConversionOptions:
    parser = argparse.ArgumentParser(
        prog="convert_confluence_export.py",
        description="Convert Confluence exports, including fake .doc multipart exports, into first-pass markdown.",
    )
    parser.add_argument("input_path")
    parser.add_argument("--output")
    parser.add_argument("--stdout", action="store_true", help="Print markdown to stdout instead of writing a file.")
    parser.add_argument("--force", action="store_true", help="Overwrite the output file if it already exists.")
    parser.add_argument("--check", action="store_true", help="Dry run: detect, convert in memory, and report without writing output.")
    parser.add_argument("--report", action="store_true", help="Print a conversion report in addition to normal output.")
    parser.add_argument(
        "--profile",
        choices=sorted(PROFILES.keys()),
        default="generic",
        help="Cleanup profile. Use `tdd` for converted design docs that benefit from a generated contents section.",
    )
    parser.add_argument(
        "--generate-contents",
        action="store_true",
        help="Insert a generated `## Contents` section after cleanup when one is not already present.",
    )
    parser.add_argument(
        "--no-generate-contents",
        action="store_true",
        help="Disable generated contents insertion even if the selected profile would enable it.",
    )
    args = parser.parse_args(argv)

    if args.stdout and args.output:
        fail("Use either --stdout or --output, not both.")
    if args.check and args.stdout:
        fail("Use either --check or --stdout, not both.")
    if args.generate_contents and args.no_generate_contents:
        fail("Use either --generate-contents or --no-generate-contents, not both.")

    input_path = Path(args.input_path)
    output_path = Path(args.output) if args.output else input_path.with_suffix(".md")
    generate_contents_override: Optional[bool]
    if args.generate_contents:
        generate_contents_override = True
    elif args.no_generate_contents:
        generate_contents_override = False
    else:
        generate_contents_override = None

    return ConversionOptions(
        profile=PROFILES[args.profile],
        input_path=input_path,
        output_path=output_path,
        write_output=not args.stdout and not args.check,
        overwrite=args.force,
        print_markdown=args.stdout,
        check_only=args.check,
        show_report=args.report or args.check,
        generate_contents_override=generate_contents_override,
        table_headers=table_headers,
        text_only_link_markers=text_only_link_markers,
    )


def read_source(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def detect_source_format(source: str) -> str:
    lowered = source.lower()
    if (
        "content-type: multipart/related" in lowered
        or "subject: exported from confluence" in lowered
        or "content-transfer-encoding: quoted-printable" in lowered
    ):
        return FORMAT_MULTIPART
    if re.search(r"<html\b.*</html>", source, flags=re.IGNORECASE | re.DOTALL):
        return FORMAT_HTML_DOCUMENT
    if "<html" in lowered or "<body" in lowered or "<div" in lowered:
        return FORMAT_HTML_FRAGMENT
    fail("Could not identify a supported Confluence export format in the input.")
    raise AssertionError


def normalize_attachment_key(value: str) -> str:
    key = html.unescape(value).strip()
    key = key.strip("<>")
    if key.startswith("cid:"):
        key = key[4:]
    if key.startswith("file:///C:/"):
        key = key[len("file:///C:/") :]
    return key


def infer_extension(media_type: str, data: bytes) -> str:
    signatures = [
        (b"\x89PNG\r\n\x1a\n", ".png"),
        (b"\xff\xd8\xff", ".jpg"),
        (b"GIF87a", ".gif"),
        (b"GIF89a", ".gif"),
        (b"RIFF", ".webp"),
        (b"BM", ".bmp"),
    ]
    for prefix, ext in signatures:
        if data.startswith(prefix):
            return ext
    guessed = mimetypes.guess_extension(media_type, strict=False)
    if guessed and guessed != ".bin":
        return guessed
    return ".bin"


def build_attachment(part) -> Optional[Attachment]:
    payload = part.get_payload(decode=True)
    if payload is None:
        return None
    media_type = part.get_content_type()
    if not media_type.startswith("image/") and media_type != "application/octet-stream":
        return None
    location = part.get("Content-Location")
    cid = part.get("Content-ID")
    filename = part.get_filename()
    keys: set[str] = set()
    for candidate in (location, cid, filename):
        if candidate:
            normalized = normalize_attachment_key(candidate)
            if normalized:
                keys.add(normalized)
                keys.add(Path(normalized).name)
    if not keys:
        digest = hashlib.sha1(payload).hexdigest()
        keys.add(digest)
    ext = infer_extension(media_type, payload)
    primary = sorted(keys, key=len)[0]
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(primary).stem or "image")
    suggested_name = safe_stem + ext
    return Attachment(data=payload, media_type=media_type, source_keys=keys, suggested_name=suggested_name)


def extract_html_payload(source: str, detected_format: str) -> ExtractedHtml:
    attachments: dict[str, Attachment] = {}
    if detected_format == FORMAT_MULTIPART:
        message = email.message_from_string(source, policy=policy.default)
        if message.is_multipart():
            html_body: Optional[str] = None
            for part in message.walk():
                if part.get_content_type() == "text/html":
                    if html_body is None:
                        payload = part.get_payload(decode=True)
                        if payload is None:
                            content = part.get_content()
                            if isinstance(content, str):
                                html_body = content
                        else:
                            charset = part.get_content_charset() or "utf-8"
                            html_body = payload.decode(charset, errors="replace")
                    continue
                attachment = build_attachment(part)
                if attachment:
                    for key in attachment.source_keys:
                        attachments[key] = attachment
            if html_body is not None:
                return ExtractedHtml(html=html_body, attachments=attachments)
        match = re.search(r"(<html\b.*?)(?=\n------=_Part_|\Z)", source, re.IGNORECASE | re.DOTALL)
        if match:
            return ExtractedHtml(html=match.group(1), attachments=attachments)
        fail("Detected multipart Confluence export, but could not extract the HTML body.")

    match = re.search(r"(<html\b.*</html>)", source, re.IGNORECASE | re.DOTALL)
    if match:
        return ExtractedHtml(html=match.group(1), attachments={})
    if "<html" in source.lower():
        return ExtractedHtml(html=source, attachments={})
    fail("Could not find an HTML payload in the input.")
    raise AssertionError


class MarkdownBuilder(HTMLParser):
    BLOCK_TAGS = {"html", "body", "div", "section", "article", "header", "footer", "aside"}

    def __init__(self, text_only_link_markers: Sequence[str]) -> None:
        super().__init__(convert_charrefs=True)
        self.text_only_link_markers = text_only_link_markers
        self.out: List[str] = []
        self.list_stack: List[dict[str, int | str]] = []
        self.skip_depth = 0
        self.in_title = False
        self.title_parts: List[str] = []
        self.in_pre = False
        self.pre_parts: List[str] = []
        self.in_inline_code = False
        self.inline_code_parts: List[str] = []
        self.pending_href: Optional[str] = None
        self.anchor_text_parts: List[str] = []
        self.table_depth = 0
        self.current_table: List[List[str]] = []
        self.current_row: List[str] = []
        self.current_cell_parts: Optional[List[str]] = None
        self.image_refs: List[str] = []

    def emit(self, text: str) -> None:
        if text:
            self.out.append(text)

    @property
    def in_cell(self) -> bool:
        return bool(self.table_depth) and self.current_cell_parts is not None

    def cell_break(self) -> None:
        """Mark a block boundary inside a table cell; cells render it as <br>."""
        self.current_cell_parts.append("\n")

    def at_line_start(self) -> bool:
        return not self.out or self.out[-1].endswith("\n")

    def emit_text(self, text: str) -> None:
        """Emit body text, escaping it when it would start a Markdown block."""
        if self.at_line_start():
            text = escape_line_start(text.lstrip())
        self.emit(text)

    def ensure_paragraph_break(self) -> None:
        if not self.out:
            return
        joined = "".join(self.out)
        if joined.endswith("\n\n"):
            return
        self.out.append("\n\n" if not joined.endswith("\n") else "\n")

    def ensure_line_break(self) -> None:
        if self.out and not "".join(self.out).endswith("\n"):
            self.out.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag in {"script", "style"}:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag == "title":
            self.in_title = True
            return
        if tag == "miro-board":
            board_id = dict(attrs).get("data-id")
            if board_id:
                self.ensure_paragraph_break()
                self.emit(f'<!-- confluence:miro: boardId="{board_id}" -->\n\n')
            return
        if tag == "br":
            target = self.pre_parts if self.in_pre else self.current_cell_parts
            if target is not None:
                target.append("\n")
            else:
                self.emit("\n")
            return
        if tag in self.BLOCK_TAGS or tag == "p":
            if self.in_cell:
                self.cell_break()
            else:
                self.ensure_paragraph_break()
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            # Markdown cells cannot hold headings; keep the text on its own line.
            if self.in_cell:
                self.cell_break()
                return
            self.ensure_paragraph_break()
            self.emit("#" * min(int(tag[1]), 6) + " ")
            return
        if tag in {"ul", "ol"}:
            self.list_stack.append({"tag": tag, "count": 0})
            if self.in_cell:
                self.cell_break()
            else:
                self.ensure_line_break()
            return
        if tag == "li":
            indent = "  " * max(len(self.list_stack) - 1, 0)
            if self.list_stack and self.list_stack[-1]["tag"] == "ol":
                self.list_stack[-1]["count"] = int(self.list_stack[-1]["count"]) + 1
                marker = f"{self.list_stack[-1]['count']}. "
            else:
                marker = "- "
            if self.in_cell:
                # Cells cannot hold Markdown lists; keep one item per line.
                self.cell_break()
                self.current_cell_parts.append(marker)
            else:
                self.emit(indent + marker)
            return
        if tag == "pre":
            if not self.in_cell:
                self.ensure_paragraph_break()
            self.in_pre = True
            self.pre_parts = []
            return
        if tag == "code":
            if not self.in_pre:
                self.in_inline_code = True
                self.inline_code_parts = []
            return
        if tag == "a":
            self.pending_href = next((value for key, value in attrs if key == "href" and value), None)
            self.anchor_text_parts = []
            return
        if tag == "img":
            src = next((value for key, value in attrs if key == "src" and value), None)
            alt = next((value for key, value in attrs if key == "alt" and value), None) or "image"
            if src:
                src = html.unescape(src.strip())
                self.image_refs.append(src)
                rendered = f"![{alt}]({src})"
                if self.table_depth and self.current_cell_parts is not None:
                    self.current_cell_parts.append(rendered)
                else:
                    self.ensure_paragraph_break()
                    self.emit(rendered + "\n\n")
            return
        if tag == "table":
            self.table_depth += 1
            if self.table_depth == 1:
                self.ensure_paragraph_break()
                self.current_table = []
            return
        if tag == "tr" and self.table_depth:
            self.current_row = []
            return
        if tag in {"th", "td"} and self.table_depth:
            self.current_cell_parts = []
            return

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        if tag == "title":
            self.in_title = False
            return
        if tag in {"p", "div", "section", "article", "header", "footer", "aside"}:
            if self.in_cell:
                self.cell_break()
            else:
                self.ensure_paragraph_break()
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            if self.in_cell:
                self.cell_break()
            else:
                self.ensure_paragraph_break()
            return
        if tag in {"ul", "ol"}:
            if self.list_stack:
                self.list_stack.pop()
            if self.in_cell:
                self.cell_break()
            else:
                self.ensure_line_break()
            return
        if tag == "li":
            if self.in_cell:
                self.cell_break()
            else:
                self.emit("\n")
            return
        if tag == "pre":
            content = "".join(self.pre_parts).strip("\n")
            if self.in_cell:
                # A fence cannot live in a table cell; keep the lines as text.
                self.cell_break()
                self.current_cell_parts.append(content)
                self.cell_break()
            else:
                fence = code_fence(content)
                self.emit(f"{fence}\n{content}\n{fence}\n\n")
            self.in_pre = False
            self.pre_parts = []
            return
        if tag == "code" and self.in_inline_code:
            rendered = inline_code(''.join(self.inline_code_parts).strip())
            if self.pending_href is not None:
                # Code inside a link is the link's text, not a separate span.
                self.anchor_text_parts.append(rendered)
            elif self.in_cell:
                self.current_cell_parts.append(rendered)
            else:
                self.emit(rendered)
            self.in_inline_code = False
            self.inline_code_parts = []
            return
        if tag == "a":
            anchor_text = "".join(self.anchor_text_parts).strip()
            href = (self.pending_href or "").strip()
            if anchor_text:
                if href.startswith("#id-") or any(
                    marker in href for marker in self.text_only_link_markers
                ):
                    rendered = anchor_text
                elif href and href != anchor_text:
                    rendered = f"{anchor_text} ({href})"
                else:
                    rendered = anchor_text
                if self.in_cell:
                    self.current_cell_parts.append(rendered)
                else:
                    self.emit_text(rendered)
            self.pending_href = None
            self.anchor_text_parts = []
            return
        if tag in {"th", "td"} and self.table_depth and self.current_cell_parts is not None:
            cell = "".join(self.current_cell_parts).strip()
            # A literal pipe would end the Markdown cell early and add a column.
            cell = cell.replace("|", "\\|")
            cell = re.sub(r"\s*\n\s*", "<br>", cell)
            self.current_row.append(cell)
            self.current_cell_parts = None
            return
        if tag == "tr" and self.table_depth:
            if self.current_row:
                self.current_table.append(self.current_row)
            self.current_row = []
            return
        if tag == "table" and self.table_depth:
            self.table_depth -= 1
            if self.table_depth == 0 and self.current_table:
                self.emit(render_markdown_table(self.current_table) + "\n\n")
                self.current_table = []
            return

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        if self.in_title:
            self.title_parts.append(data)
            return
        if self.in_pre:
            self.pre_parts.append(data)
            return
        if self.in_inline_code:
            self.inline_code_parts.append(data)
            return
        if self.pending_href is not None:
            self.anchor_text_parts.append(data)
            return
        text = re.sub(r"\s+", " ", data)
        if self.in_cell:
            # Source whitespace is layout, not content; tags supply cell breaks.
            self.current_cell_parts.append(text)
            return
        if text.strip():
            self.emit_text(text)

    def markdown(self) -> str:
        title = " ".join(part.strip() for part in self.title_parts if part.strip())
        body = "".join(self.out)
        body = body.replace("\xa0", " ")
        body, fences = protect_fences(body)
        body = re.sub(r"[ \t]+\n", "\n", body)
        body = re.sub(r"\n{3,}", "\n\n", body)
        # Drop whitespace left at line starts by collapsed inline text, but keep
        # the indentation the builder emits for nested list items.
        body = re.sub(r"(?m)^[ \t]+(?![ \t]|(?:[-*]|\d+\.) )", "", body)
        body = restore_fences(body.strip(), fences) + "\n"
        if title and not body.startswith("# "):
            body = f"# {title}\n\n{body}"
        return body


LINE_START_MARKER_RE = re.compile(
    r"^(?:(?P<prefix>#{1,6}(?=\s|$)|>|[-+*](?=\s)|`{3,}|~{3,}|[-=*_]{3,}\s*$)"
    r"|(?P<number>\d{1,9})(?P<delimiter>[.)])(?=\s))"
)


def escape_line_start(text: str) -> str:
    """Escape text that Markdown would otherwise read as a heading, list, quote, or rule."""
    match = LINE_START_MARKER_RE.match(text)
    if not match:
        return text
    if match.group("number"):
        end = match.end("number")
        return text[:end] + "\\" + text[end:]
    return "\\" + text


def code_fence(content: str) -> str:
    """Return a backtick fence longer than any backtick run inside the content."""
    longest = max((len(run) for run in re.findall(r"`+", content)), default=0)
    return "`" * max(3, longest + 1)


def inline_code(content: str) -> str:
    """Wrap content in a backtick span that its own backticks cannot close."""
    longest = max((len(run) for run in re.findall(r"`+", content)), default=0)
    ticks = "`" * (longest + 1)
    padding = " " if content.startswith("`") or content.endswith("`") else ""
    return f"{ticks}{padding}{content}{padding}{ticks}"


FENCE_PLACEHOLDER_RE = re.compile("\ue000fence:(\\d+)\ue001")
# Groups: the fence, its info string, and the body. Fences may be longer than
# three backticks when the body itself contains a backtick run.
FENCE_PARTS_PATTERN = r"^(`{3,})([^\n`]*)\n(.*?)\n\1[ \t]*$"
FENCED_BLOCK_RE = re.compile(r"(?ms)^(`{3,})[^\n`]*\n.*?^\1[ \t]*$")


def protect_fences(markdown: str) -> tuple[str, List[str]]:
    """Swap fenced code blocks for placeholders so cleanup regexes leave them alone."""
    fences: List[str] = []

    def park(match: re.Match[str]) -> str:
        fences.append(match.group(0))
        return f"\ue000fence:{len(fences) - 1}\ue001"

    return FENCED_BLOCK_RE.sub(park, markdown), fences


def restore_fences(markdown: str, fences: Sequence[str]) -> str:
    return FENCE_PLACEHOLDER_RE.sub(lambda match: fences[int(match.group(1))], markdown)


def render_markdown_table(rows: Sequence[Sequence[str]]) -> str:
    width = max(len(row) for row in rows)
    normalized = [list(row) + [""] * (width - len(row)) for row in rows]
    header = normalized[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    for row in normalized[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def add_conversion_note(markdown: str) -> str:
    lines = markdown.splitlines()
    if not lines or not lines[0].startswith("# "):
        return markdown
    heading = lines[0]
    remainder = "\n".join(lines[1:]).lstrip("\n")
    note = (
        "> NOTE: This file is a first-pass markdown conversion of a Confluence export. "
        "It may still need manual cleanup before promotion into owning system docs."
    )
    return heading + "\n\n" + note + "\n\n" + remainder + ("\n" if remainder and not remainder.endswith("\n") else "")


def strip_confluence_anchor_toc(markdown: str) -> str:
    lines = markdown.splitlines()
    first_heading_index = None
    for index, line in enumerate(lines):
        if index == 0:
            continue
        if line.startswith("## "):
            first_heading_index = index
            break
    if first_heading_index is None or first_heading_index < 3:
        return markdown

    candidate = lines[:first_heading_index]
    anchor_lines = [line for line in candidate if "(#id-" in line]
    content_lines = [line for line in candidate if line.strip() and not line.startswith("# ") and not line.startswith("> NOTE:")]
    if not content_lines or len(anchor_lines) < max(4, int(len(content_lines) * 0.6)):
        return markdown

    preserved: List[str] = []
    for line in candidate:
        stripped = line.strip()
        if "(#id-" in stripped:
            continue
        if stripped == "-" and preserved and preserved[-1] == "":
            continue
        preserved.append(line)
    preserved.extend(lines[first_heading_index:])
    return "\n".join(preserved)


def slugify_heading(text: str) -> str:
    slug = text.strip().lower()
    slug = re.sub(r"[`*_]", "", slug)
    slug = re.sub(r"[^a-z0-9\s-]", "", slug)
    slug = re.sub(r"\s+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug)
    return slug.strip("-")


def generate_contents_section(markdown: str) -> str:
    if re.search(r"^## Contents$", markdown, re.MULTILINE):
        return markdown
    heading_matches = re.findall(r"^(##|###)\s+(.+)$", markdown, re.MULTILINE)
    if len(heading_matches) < 4:
        return markdown
    items = ["## Contents"]
    for level, heading in heading_matches:
        anchor = slugify_heading(heading)
        indent = "  " if level == "###" else ""
        items.append(f"{indent}- [{heading}](#{anchor})")
    section = "\n".join(items) + "\n\n"
    lines = markdown.splitlines(keepends=True)
    insert_index = 1 if lines and lines[0].startswith("# ") else 0
    while insert_index < len(lines) and (not lines[insert_index].strip() or lines[insert_index].startswith("> NOTE:")):
        insert_index += 1
    return "".join(lines[:insert_index]) + ("\n" if insert_index and not lines[insert_index - 1].endswith("\n\n") else "") + section + "".join(lines[insert_index:])


def collapse_orphan_bullets(markdown: str) -> str:
    markdown = re.sub(r"(?m)^-\s*\n+([^\n#\-\|][^\n]*)", r"- \1", markdown)
    markdown = re.sub(r"(?m)^(\s*[-*]\s+[^\n:]+):\s+\*\s+([^\n]+)$", r"\1:\n  - \2", markdown)
    markdown = re.sub(r"(?m)^(\s*[-*]\s+[^\n:]+):\s+`([^`]+)`\s*/\s*`([^`]+)`$", r"\1:\n  - `\2`\n  - `\3`", markdown)
    markdown = re.sub(r"(?m)^([^\n-][^\n:]+):\s+\*\s+([^\n]+)$", r"\1:\n- \2", markdown)
    markdown = re.sub(r"(?m)^-\s+\n", "", markdown)
    return markdown


def normalize_list_spacing(markdown: str) -> str:
    markdown = re.sub(r"\n{2,}(- )", r"\n\1", markdown)
    markdown = re.sub(r"(?m)^-\s+([A-Z][^:\n]+):\s*$", r"- \1:", markdown)
    markdown = re.sub(r"(?m)^-\s*$\n(?=\| )", "", markdown)
    return markdown


def remove_lone_bullet_lines(markdown: str) -> str:
    return re.sub(r"(?m)^\s*-\s*$\n?", "", markdown)


def normalize_heading_hierarchy(markdown: str) -> str:
    seen_first_h1 = False
    normalized_lines: List[str] = []
    for line in markdown.splitlines():
        if line.startswith("# "):
            if seen_first_h1:
                normalized_lines.append("## " + line[2:])
            else:
                seen_first_h1 = True
                normalized_lines.append(line)
            continue
        normalized_lines.append(line)
    return "\n".join(normalized_lines)


def strip_named_toc_section(markdown: str) -> str:
    lines = markdown.splitlines()
    result: List[str] = []
    index = 0
    while index < len(lines):
        if lines[index].strip().lower() == "table of contents":
            cursor = index + 1
            toc_lines = 0
            while cursor < len(lines):
                stripped = lines[cursor].strip()
                if not stripped:
                    cursor += 1
                    continue
                if stripped.startswith("- ") and "(#" in stripped:
                    toc_lines += 1
                    cursor += 1
                    continue
                break
            if toc_lines >= 3:
                index = cursor
                continue
        result.append(lines[index])
        index += 1
    return "\n".join(result)


def infer_table_width(
    cells: Sequence[str], table_headers: Sequence[tuple[str, ...]]
) -> Optional[int]:
    if len(cells) < 4:
        return None
    for headers in table_headers:
        if tuple(cells[: len(headers)]) == headers:
            return len(headers)
    plausible: List[int] = []
    for width in range(2, 6):
        if len(cells) % width != 0:
            continue
        header = cells[:width]
        if all(len(cell) <= 40 and "\n" not in cell for cell in header):
            plausible.append(width)
    return plausible[0] if len(plausible) == 1 else None


def repair_pseudo_tables(
    markdown: str, table_headers: Sequence[tuple[str, ...]] = ()
) -> str:
    lines = markdown.splitlines()
    repaired: List[str] = []
    index = 0
    while index < len(lines):
        if lines[index].strip() != "|":
            repaired.append(lines[index])
            index += 1
            continue
        block_cells: List[str] = []
        cursor = index
        while cursor < len(lines) and lines[cursor].strip() == "|":
            if cursor + 1 >= len(lines):
                break
            cell = lines[cursor + 1].strip()
            if not cell or cell.startswith("#"):
                break
            block_cells.append(cell)
            cursor += 2
            while cursor < len(lines) and not lines[cursor].strip():
                cursor += 1
        width = infer_table_width(block_cells, table_headers)
        if not width:
            repaired.append(lines[index])
            index += 1
            continue
        rows = [block_cells[n : n + width] for n in range(0, len(block_cells), width)]
        repaired.extend(render_markdown_table(rows).splitlines())
        repaired.append("")
        index = cursor
    return "\n".join(repaired)


def normalize_mermaid_block(block: str) -> str:
    lines = block.splitlines()
    if not lines:
        return block
    if lines[0].strip().startswith("classDiagram"):
        lines = normalize_mermaid_class_diagram(lines)
    return "\n".join(lines)


def normalize_mermaid_class_diagram(lines: Sequence[str]) -> List[str]:
    output: List[str] = []
    current_class: Optional[str] = None
    for line in lines:
        stripped = line.strip()
        class_match = re.match(r"class\s+([^\s{]+)\s*\{", stripped)
        if class_match:
            current_class = class_match.group(1)
            output.append(line)
            continue
        if stripped == "}":
            current_class = None
            output.append(line)
            continue
        if stripped == ">":
            stereotype = None
            if current_class:
                if current_class.startswith("I"):
                    stereotype = "<<interface>>"
                elif current_class.endswith("Type"):
                    stereotype = "<<enumeration>>"
            output.append(line.replace(">", stereotype or "<<interface>>"))
            continue
        output.append(line)
    return output


def convert_diagram_fences(markdown: str) -> str:
    pattern = re.compile(FENCE_PARTS_PATTERN, re.DOTALL | re.MULTILINE)

    def replace(match: re.Match[str]) -> str:
        fence = match.group(1)
        body = match.group(3)
        stripped_body = body.lstrip()
        if any(stripped_body.startswith(starter) for starter in MERMAID_STARTERS):
            normalized_body = normalize_mermaid_block(body)
            return f"{fence}mermaid\n{normalized_body}\n{fence}"
        return match.group(0)

    return pattern.sub(replace, markdown)


def count_tables(markdown: str) -> int:
    return len(re.findall(r"(?m)^\|\s*---(?:\s*\|\s*---)*\s*\|$", markdown))


def count_mermaid_blocks(markdown: str) -> int:
    return len(re.findall(r"(?m)^`{3,}mermaid$", markdown))


def collect_warnings(markdown: str) -> List[str]:
    warnings: List[str] = []
    if re.search(r"(?m)^-\s*$", markdown):
        warnings.append("orphan bullet markers remain")
    if re.search(r"(?m)^\|\s*$", markdown):
        warnings.append("standalone pipe lines remain; pseudo-table repair may be incomplete")
    if "(#id-" in markdown:
        warnings.append("Confluence anchor-link remnants remain")
    if re.search(r"(?m)^[^\n]+:\s+\*", markdown):
        warnings.append("mixed label/list formatting remains")
    if re.search(r"\n{4,}", markdown):
        warnings.append("large blank-line gaps remain")
    for _fence, fence_info, content in re.findall(
        FENCE_PARTS_PATTERN, markdown, re.DOTALL | re.MULTILINE
    ):
        if fence_info.strip():
            continue
        stripped_content = content.lstrip()
        if any(stripped_content.startswith(starter) for starter in MERMAID_STARTERS):
            warnings.append("plain fenced Mermaid-like block remains")
            break
    return warnings


ADF_EXTENSION_RE = re.compile(r"<ac:adf-extension>.*?</ac:adf-extension>", re.DOTALL)
MIRO_VIEW_LINK_RE = re.compile(
    r'<ac:adf-parameter key="view-link">https://miro\.com/app/board/([^/?<"]+)', re.IGNORECASE
)


PAGE_LINK_RE = re.compile(r"<ac:link\b([^>]*)>\s*<ri:page\b([^>]*?)/?>(.*?)</ac:link>", re.DOTALL)
STORAGE_ATTRIBUTE_RE = re.compile(r'(?:ac|ri):([a-z-]+)="([^"]*)"')


def replace_page_links(
    source: str, page_link_base: str = "", page_ids: Optional[Mapping[str, str]] = None
) -> str:
    """Turn Confluence page links into text that names the target page.

    Storage format identifies a page by space key and title, not by URL. With
    `page_link_base` (the site's wiki address, such as
    `https://example.atlassian.net/wiki`), the result is `Label (URL)` using
    Confluence's title-based `/display/KEY/Title` address, which Confluence
    resolves to the page. Without it, the result is a readable reference such
    as `Label (Confluence page "Title", space KEY, section Anchor)`.

    `page_ids` maps `"KEY/Title"` to a numeric page id, for pages the caller has
    resolved; those links use the exact `/spaces/KEY/pages/ID/Title` address.
    """
    base = page_link_base.rstrip("/")
    page_ids = page_ids or {}

    def replace(match: re.Match[str]) -> str:
        link = dict(STORAGE_ATTRIBUTE_RE.findall(match.group(1)))
        page = dict(STORAGE_ATTRIBUTE_RE.findall(match.group(2)))
        title = html.unescape(page.get("content-title", "")).strip()
        body = re.search(r"<ac:link-body>(.*?)</ac:link-body>", match.group(3), re.DOTALL)
        label = re.sub(r"<[^>]+>", "", body.group(1)) if body else ""
        label = html.unescape(label).strip() or title
        if not title:
            return label
        space = html.unescape(page.get("space-key", ""))
        if base and space:
            page_id = page_ids.get(f"{space}/{title}")
            if page_id:
                url = f"{base}/spaces/{urllib.parse.quote(space)}/pages/{page_id}/{urllib.parse.quote_plus(title)}"
            else:
                url = f"{base}/display/{urllib.parse.quote(space)}/{urllib.parse.quote_plus(title)}"
            section = f", section {html.unescape(link['anchor'])}" if link.get("anchor") else ""
            return html.escape(f"{label} ({url}{section})", quote=False)
        parts = ["Confluence page" if label == title else f'Confluence page "{title}"']
        if page.get("space-key"):
            parts.append(f"space {html.unescape(page['space-key'])}")
        if link.get("anchor"):
            parts.append(f"section {html.unescape(link['anchor'])}")
        return html.escape(f"{label} ({', '.join(parts)})", quote=False)

    return PAGE_LINK_RE.sub(replace, source)


def replace_adf_extensions(source: str) -> str:
    """Swap Confluence app-macro (ADF extension) blocks for something safe.

    A Miro embed becomes a `confluence:miro` directive that holds only the
    board id; its access token and embed HTML are never copied. Other app
    macros have no Markdown form and are dropped instead of leaking their
    parameters into the text.
    """

    def replace(match: re.Match[str]) -> str:
        block = match.group(0)
        board = MIRO_VIEW_LINK_RE.search(block) if "miro-macro" in block else None
        if board is None:
            return ""
        return f'<p><miro-board data-id="{html.escape(board.group(1), quote=True)}"></miro-board></p>'

    return ADF_EXTENSION_RE.sub(replace, source)


def convert_html_to_markdown(
    html: str,
    text_only_link_markers: Sequence[str] = (),
    page_link_base: str = "",
    page_ids: Optional[Mapping[str, str]] = None,
) -> str:
    html = replace_page_links(replace_adf_extensions(html), page_link_base, page_ids)
    parser = MarkdownBuilder(text_only_link_markers)
    parser.feed(html)
    parser.close()
    return parser.markdown()


def asset_folder_for_output(output_path: Path) -> Path:
    return output_path.with_name(f"{output_path.stem}.assets")


def rewrite_image_refs(markdown: str, attachments: dict[str, Attachment], output_path: Path) -> tuple[str, dict[str, bytes], int, int]:
    if not attachments:
        return markdown, {}, 0, 0
    asset_folder = asset_folder_for_output(output_path)
    written_assets: dict[str, bytes] = {}
    ref_to_local: dict[str, str] = {}
    for attachment in {id(v): v for v in attachments.values()}.values():
        name = attachment.suggested_name
        stem = Path(name).stem
        suffix = Path(name).suffix
        counter = 2
        while name in written_assets:
            name = f"{stem}_{counter}{suffix}"
            counter += 1
        written_assets[name] = attachment.data
        local_rel = f"./{asset_folder.name}/{name}"
        for key in attachment.source_keys:
            ref_to_local[key] = local_rel

    rewritten = 0
    unresolved = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal rewritten, unresolved
        alt = match.group(1)
        ref = html.unescape(match.group(2).strip())
        normalized = normalize_attachment_key(ref)
        local = ref_to_local.get(normalized) or ref_to_local.get(Path(normalized).name)
        if local:
            rewritten += 1
            return f"![{alt}]({local})"
        if ref.startswith("http://") or ref.startswith("https://"):
            return match.group(0)
        unresolved += 1
        return match.group(0)

    markdown = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", replace, markdown)
    return markdown, written_assets, rewritten, unresolved


def normalize_markdown(markdown: str, options: ConversionOptions) -> str:
    # Every pass below is line-oriented cleanup for prose; none may touch code.
    markdown, fences = protect_fences(markdown)
    if options.profile.add_conversion_note:
        markdown = add_conversion_note(markdown)
    markdown = normalize_heading_hierarchy(markdown)
    if options.profile.strip_anchor_toc:
        markdown = strip_confluence_anchor_toc(markdown)
        markdown = strip_named_toc_section(markdown)
    markdown = collapse_orphan_bullets(markdown)
    markdown = normalize_list_spacing(markdown)
    markdown = remove_lone_bullet_lines(markdown)
    if options.profile.normalize_mermaid:
        fences = [convert_diagram_fences(fence) for fence in fences]
    if options.profile.repair_pseudo_tables:
        markdown = repair_pseudo_tables(markdown, options.table_headers)
    if options.generate_contents:
        markdown = generate_contents_section(markdown)
    markdown = re.sub(r"[ \t]+\n", "\n", markdown)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip() + "\n"
    return restore_fences(markdown, fences)


def run_conversion(options: ConversionOptions) -> tuple[str, ConversionReport, dict[str, bytes]]:
    if not options.input_path.exists():
        fail(f"Input file not found: {options.input_path}")
    if options.write_output and options.output_path.exists() and not options.overwrite:
        fail(f"Output file already exists: {options.output_path}. Use --force to overwrite.")

    source = read_source(options.input_path)
    detected_format = detect_source_format(source)
    extracted = extract_html_payload(source, detected_format)
    markdown = convert_html_to_markdown(extracted.html, options.text_only_link_markers)
    markdown = normalize_markdown(markdown, options)
    markdown, assets, rewritten_image_refs, unresolved_local_image_refs = rewrite_image_refs(
        markdown, extracted.attachments, options.output_path
    )
    report = ConversionReport(
        input_path=options.input_path,
        output_path=options.output_path,
        detected_format=detected_format,
        profile=options.profile.name,
        headings=len(re.findall(r"(?m)^#{1,6}\s", markdown)),
        tables=count_tables(markdown),
        mermaid_blocks=count_mermaid_blocks(markdown),
        extracted_images=len(assets),
        rewritten_image_refs=rewritten_image_refs,
        unresolved_local_image_refs=unresolved_local_image_refs,
        warnings=collect_warnings(markdown),
    )
    return markdown, report, assets


def write_output(options: ConversionOptions, markdown: str, assets: dict[str, bytes]) -> None:
    options.output_path.write_text(markdown, encoding="utf-8")
    if assets:
        asset_folder = asset_folder_for_output(options.output_path)
        asset_folder.mkdir(parents=True, exist_ok=True)
        for name, data in assets.items():
            (asset_folder / name).write_bytes(data)


def main(
    argv: Sequence[str] | None = None,
    *,
    table_headers: Sequence[tuple[str, ...]] = (),
    text_only_link_markers: Sequence[str] = (),
) -> int:
    try:
        options = parse_args(
            argv if argv is not None else sys.argv[1:],
            table_headers=table_headers,
            text_only_link_markers=text_only_link_markers,
        )
        markdown, report, assets = run_conversion(options)
        if options.show_report:
            print(report.render(), file=sys.stderr if options.print_markdown else sys.stdout)
        if options.check_only:
            return 0
        if options.print_markdown:
            sys.stdout.write(markdown)
            return 0
        write_output(options, markdown, assets)
        print(f"Wrote {options.output_path}")
        return 0
    except ConversionError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
