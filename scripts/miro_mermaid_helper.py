#!/usr/bin/env python3
"""Move Mermaid diagrams between repository Markdown and Miro boards.

The helper never calls Miro. `prepare` emits the SVG packet an agent passes to
Miro's Canvas Composer connector to create or update a diagram; `bind` records
the returned widget in the Markdown as a `confluence:miro` directive and wraps
the editable Mermaid source in a `confluence:omit` region so it is not
published. `check` and `inspect` report selections and existing bindings.
Standard library only.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import html
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse
from xml.etree import ElementTree as ET

MERMAID_BLOCK_RE = re.compile(r"(?ms)^```mermaid[ \t]*\n(.*?)^```[ \t]*(?:\n|$)")
HEADING_RE = re.compile(r"(?m)^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
FRONT_MATTER_RE = re.compile(r"(?s)\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)")
TITLE_RE = re.compile(r"(?m)^title:[ \t]*(.+?)[ \t]*$")
MIRO_DIRECTIVE_RE = re.compile(r"<!--[ \t]+confluence:miro:[ \t]*(.*?)[ \t]+-->")
MIRO_BOARD_PATH_RE = re.compile(r"^/app/(?:board|live-embed)/([^/]+)")
OMIT_START = '<!-- confluence:omit:start reason="Editable Mermaid source for Miro diagram" -->'
OMIT_END = "<!-- confluence:omit:end -->"
LEGACY_SOURCE_OPEN_RE = re.compile(r"<details>[ \t]*\n[ \t]*<summary>Mermaid source[^\n]*</summary>\s*\Z")
LEGACY_SOURCE_CLOSE_RE = re.compile(r"\s*</details>[ \t]*(?:\n|$)")
SYNC_HASH_RE = re.compile(r'[ \t]+sourceSha256=(?:"[^"]*"|[^\s]+)')
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NAMESPACE)


@dataclass(frozen=True)
class MiroBinding:
    board_id: str
    widget_id: str
    directive_start: int
    directive_end: int
    legacy_details: bool = False
    synced_source_sha256: Optional[str] = None


@dataclass(frozen=True)
class MermaidSelection:
    index: int
    source: str
    title: Optional[str]
    heading: Optional[str]
    block_start: int
    block_end: int
    binding: Optional[MiroBinding]
    wrapped_for_confluence: bool
    omit_start_start: Optional[int]
    omit_end_end: Optional[int]

    @property
    def source_sha256(self) -> str:
        return hashlib.sha256(self.source.encode("utf-8")).hexdigest()

    @property
    def sync_status(self) -> str:
        synced_hash = self.binding.synced_source_sha256 if self.binding else None
        if not synced_hash:
            return "unknown"
        return "current" if synced_hash == self.source_sha256 else "changed"


def _attribute_map(raw: str) -> dict[str, str]:
    attributes: dict[str, str] = {}
    for match in re.finditer(r'(\w+)=(?:"([^"]*)"|(\S+))', raw):
        attributes[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
    return attributes


def _heading_before(markdown: str, offset: int) -> Optional[str]:
    headings = list(HEADING_RE.finditer(markdown, 0, offset))
    return headings[-1].group(2).strip() if headings else None


def _front_matter_title(source: str) -> Optional[str]:
    front_matter = FRONT_MATTER_RE.match(source)
    if not front_matter:
        return None
    title = TITLE_RE.search(front_matter.group(1))
    return title.group(1).strip().strip('"\'') if title else None


def _binding_context(markdown: str, block_start: int, block_end: int) -> tuple[
    Optional[MiroBinding], bool, Optional[int], Optional[int]
]:
    prefix = markdown[:block_start]
    suffix = markdown[block_end:]

    omit_start_match = re.search(re.escape(OMIT_START) + r"\s*\Z", prefix)
    omit_end_match = re.match(r"\s*" + re.escape(OMIT_END), suffix)
    active_omit_start = prefix.rfind("<!-- confluence:omit:start")
    active_omit_end = prefix.rfind(OMIT_END)
    if active_omit_start > active_omit_end and omit_start_match is None:
        raise ValueError("Mermaid block is already inside a different Confluence omit region.")
    if bool(omit_start_match) != bool(omit_end_match):
        raise ValueError("Mermaid block has an incomplete Confluence omit wrapper.")

    wrapped = omit_start_match is not None
    legacy_source = None
    directive_search_end = len(prefix)
    if omit_start_match:
        directive_search_end = omit_start_match.start()
    elif LEGACY_SOURCE_CLOSE_RE.match(suffix):
        legacy_source = LEGACY_SOURCE_OPEN_RE.search(prefix)
        if legacy_source:
            directive_search_end = legacy_source.start()
    before_wrapper = prefix[:directive_search_end]
    directive_match = re.search(r"<!--[ \t]+confluence:miro:[^\n]*-->\s*\Z", before_wrapper)

    binding: Optional[MiroBinding] = None
    if directive_match:
        parsed = MIRO_DIRECTIVE_RE.search(directive_match.group(0))
        attributes = _attribute_map(parsed.group(1) if parsed else "")
        board_id = attributes.get("boardId", "")
        widget_id = attributes.get("focusWidget", "")
        if not board_id or not widget_id:
            raise ValueError("Adjacent confluence:miro directive requires boardId and focusWidget.")
        synced_hash = attributes.get("sourceSha256", "").lower()
        binding = MiroBinding(
            board_id=board_id,
            widget_id=widget_id,
            directive_start=directive_match.start() + (parsed.start() if parsed else 0),
            directive_end=directive_match.start() + (parsed.end() if parsed else len(directive_match.group(0).rstrip())),
            legacy_details=legacy_source is not None,
            synced_source_sha256=synced_hash if re.fullmatch(r"[0-9a-f]{64}", synced_hash) else None,
        )

    return (
        binding,
        wrapped,
        omit_start_match.start() if omit_start_match else None,
        block_end + omit_end_match.end() if omit_end_match else None,
    )


def mermaid_blocks(markdown: str) -> list[MermaidSelection]:
    selections: list[MermaidSelection] = []
    for index, match in enumerate(MERMAID_BLOCK_RE.finditer(markdown), start=1):
        binding, wrapped, omit_start_start, omit_end_end = _binding_context(markdown, match.start(), match.end())
        source = match.group(1).rstrip()
        selections.append(
            MermaidSelection(
                index=index,
                source=source,
                title=_front_matter_title(source),
                heading=_heading_before(markdown, match.start()),
                block_start=match.start(),
                block_end=match.end(),
                binding=binding,
                wrapped_for_confluence=wrapped,
                omit_start_start=omit_start_start,
                omit_end_end=omit_end_end,
            )
        )
    return selections


def select_mermaid_block(
    markdown: str,
    *,
    title: Optional[str] = None,
    heading: Optional[str] = None,
    index: Optional[int] = None,
    line: Optional[int] = None,
) -> MermaidSelection:
    selector_count = sum(value is not None for value in (title, heading, index, line))
    if selector_count != 1:
        raise ValueError("Choose exactly one Mermaid selector: title, heading, index, or line.")

    blocks = mermaid_blocks(markdown)
    if title is not None:
        matches = [block for block in blocks if block.title == title]
        description = f'title "{title}"'
    elif heading is not None:
        matches = [block for block in blocks if block.heading == heading]
        description = f'heading "{heading}"'
    elif line is not None:
        matches = [block for block in blocks if markdown.count("\n", 0, block.block_start) + 1 == line]
        description = f"line {line}"
    else:
        matches = [block for block in blocks if block.index == index]
        description = f"index {index}"

    if len(matches) != 1:
        raise ValueError(f"Selector {description} matched {len(matches)} Mermaid blocks; expected exactly 1.")
    return matches[0]


def parse_miro_url(url: str, *, require_widget: bool) -> tuple[str, Optional[str]]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc.lower() != "miro.com":
        raise ValueError("Expected an https://miro.com/app/board/... URL.")
    path_match = MIRO_BOARD_PATH_RE.match(parsed.path)
    if not path_match:
        raise ValueError("Expected an https://miro.com/app/board/... URL.")
    board_id = unquote(path_match.group(1))
    query = parse_qs(parsed.query)
    widget_values = query.get("focusWidget") or query.get("moveToWidget") or []
    widget_id = widget_values[0] if widget_values else None
    if require_widget and not widget_id:
        raise ValueError("Miro URL must include focusWidget or moveToWidget for the created diagram.")
    return board_id, widget_id


def _diagram_title(selection: MermaidSelection, source_path: str) -> str:
    return selection.title or selection.heading or Path(source_path).stem


def _canvas_create_svg(selection: MermaidSelection, diagram_title: str) -> str:
    escaped_title = html.escape(diagram_title, quote=True)
    escaped_source = html.escape(selection.source, quote=False)
    return (
        f'<svg xmlns="{SVG_NAMESPACE}" width="1600" height="900" viewBox="0 0 1600 900">\n'
        '  <foreignObject id="diagram" x="0" y="0" width="1600" height="900" '
        f'data-type="diagram" data-title="{escaped_title}">{escaped_source}</foreignObject>\n'
        "</svg>"
    )


def _svg_tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _canvas_update_svg(selection: MermaidSelection, widget_id: str, live_svg: str) -> tuple[str, bool]:
    try:
        root = ET.fromstring(live_svg)
    except ET.ParseError as error:
        raise ValueError(f"Invalid live Canvas Composer SVG: {error}") from error
    if _svg_tag(root) != "svg":
        raise ValueError("The live Canvas Composer snapshot must have an SVG root.")

    matches = [item for item in root.iter() if item.get("data-miro-id") == widget_id]
    if len(matches) != 1:
        raise ValueError(f"Live SVG contains {len(matches)} items for bound widget {widget_id}; expected exactly one.")
    diagram = matches[0]
    if _svg_tag(diagram) != "foreignObject" or diagram.get("data-type") != "diagram" or len(diagram):
        raise ValueError(f"Bound widget {widget_id} is not a Mermaid diagram in the live SVG.")
    live_source = (diagram.text or "").lstrip("\n").rstrip()
    if not live_source:
        raise ValueError(f"Live diagram {widget_id} is missing its Mermaid source. Read the widget with read_as_svg.")
    if any(not diagram.get(attribute) for attribute in ("x", "y", "width", "height")):
        raise ValueError(f"Live diagram {widget_id} is missing its placement or dimensions.")

    parents = {child: parent for parent in root.iter() for child in parent}
    branch = diagram
    while branch is not root:
        parent = parents[branch]
        keep = {branch}
        if parent is not root:
            if _svg_tag(parent) != "g" or parent.get("data-frame") is None or not parent.get("data-miro-id"):
                raise ValueError(f"Live diagram {widget_id} has an unsupported or unidentified container.")
            background = parent[0]
            if _svg_tag(background) != "rect" or background.get("data-type") != "frame":
                raise ValueError(f"Live diagram {widget_id} is missing its frame background.")
            keep.add(background)
        for sibling in list(parent):
            if sibling not in keep:
                parent.remove(sibling)
        branch.attrib.pop("data-rendered-bounds", None)
        branch = parent

    diagram.text = selection.source
    return ET.tostring(root, encoding="unicode"), live_source == selection.source


def prepare_packet(
    selection: MermaidSelection,
    *,
    source_path: str,
    board_url: Optional[str] = None,
    live_svg: Optional[str] = None,
) -> dict[str, object]:
    board_id: Optional[str] = None
    widget_id: Optional[str] = None
    if selection.binding:
        board_id = selection.binding.board_id
        widget_id = selection.binding.widget_id
        if board_url:
            supplied_board_id, _ = parse_miro_url(board_url, require_widget=False)
            if supplied_board_id != board_id:
                raise ValueError("Supplied Miro board does not match the existing confluence:miro binding.")
    elif board_url:
        board_id, _ = parse_miro_url(board_url, require_widget=False)

    diagram_title = _diagram_title(selection, source_path)
    normalized_url = f"https://miro.com/app/board/{board_id}/" if board_id else None
    packet: dict[str, object] = {
        "operation": "update" if widget_id else "create",
        "sourcePath": source_path,
        "selection": {
            "index": selection.index,
            "title": selection.title,
            "heading": selection.heading,
        },
        "diagramTitle": diagram_title,
        "sourceSha256": selection.source_sha256,
        "syncStatus": selection.sync_status,
        "boardId": board_id,
        "widgetId": widget_id,
        "miroUrl": normalized_url,
        "svg": None if widget_id else _canvas_create_svg(selection, diagram_title),
    }
    if live_svg is not None:
        if not widget_id:
            raise ValueError("--live-svg is only for a diagram with an existing Miro binding.")
        packet["svg"], packet["sourceMatchesLive"] = _canvas_update_svg(selection, widget_id, live_svg)
    return packet


def _directive(board_id: str, widget_id: str) -> str:
    return (
        f'<!-- confluence:miro: boardId="{board_id}" view:diagram '
        f'focusWidget="{widget_id}" focusMode:true -->'
    )


def _record_source_hash(directive: str, source_sha256: str) -> str:
    without_hash = SYNC_HASH_RE.sub("", directive)
    return without_hash[:-3].rstrip() + f' sourceSha256="{source_sha256}" -->'


def bind_markdown(
    markdown: str, selection: MermaidSelection, miro_url: str, *, record_sync: bool = False,
) -> str:
    board_id, widget_id = parse_miro_url(miro_url, require_widget=True)
    assert widget_id is not None
    binding = selection.binding
    if binding and (board_id, widget_id) == (binding.board_id, binding.widget_id):
        directive = markdown[binding.directive_start:binding.directive_end]
    else:
        directive = _directive(board_id, widget_id)
    if record_sync:
        directive = _record_source_hash(directive, selection.source_sha256)

    if binding and (binding.legacy_details or selection.wrapped_for_confluence):
        return markdown[:binding.directive_start] + directive + markdown[binding.directive_end:]

    if selection.wrapped_for_confluence:
        if selection.omit_start_start is None or selection.omit_end_end is None:
            raise ValueError("Internal error: wrapped Mermaid block is missing wrapper offsets.")
        return markdown[: selection.omit_start_start] + directive + "\n\n" + markdown[selection.omit_start_start :]

    region_start = binding.directive_start if binding else selection.block_start
    block_text = markdown[selection.block_start : selection.block_end].rstrip("\n")
    replacement = "\n".join((directive, "", OMIT_START, block_text, OMIT_END)) + "\n"
    return markdown[:region_start] + replacement + markdown[selection.block_end :]


def _add_selector_arguments(parser: argparse.ArgumentParser) -> None:
    selectors = parser.add_mutually_exclusive_group(required=True)
    selectors.add_argument("--title", help="Exact Mermaid YAML front-matter title.")
    selectors.add_argument("--heading", help="Exact nearest Markdown heading text.")
    selectors.add_argument("--index", type=int, help="One-based Mermaid block index.")
    selectors.add_argument("--line", type=int, help="One-based line of the opening Mermaid fence.")
    parser.add_argument("--source-sha256", help="Require the selected diagram to match this source SHA-256.")


def _selection_from_args(markdown: str, args: argparse.Namespace) -> MermaidSelection:
    selection = select_mermaid_block(
        markdown, title=args.title, heading=args.heading, index=args.index, line=args.line,
    )
    if args.source_sha256 and selection.source_sha256 != args.source_sha256:
        raise ValueError("Selected Mermaid source has changed. Reopen the TDD preview and pick the diagram again.")
    return selection


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare repo Mermaid for the Miro Canvas Composer connector and bind the returned widget for Confluence."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare", help="Emit a create/update packet for the Miro connector.")
    prepare.add_argument("source", type=Path)
    _add_selector_arguments(prepare)
    prepare.add_argument("--board-url", help="Destination Miro board for a new diagram; existing bindings win.")
    prepare.add_argument("--live-svg", type=Path, help="Canvas Composer read_as_svg snapshot of the bound widget, required for updates.")
    prepare.add_argument("--format", choices=("json", "svg"), default="json")

    bind = subparsers.add_parser("bind", help="Record a returned focused Miro widget URL in the Markdown.")
    bind.add_argument("source", type=Path)
    _add_selector_arguments(bind)
    bind.add_argument("--miro-url", required=True, help="Board URL containing focusWidget or moveToWidget.")
    bind.add_argument("--record-sync", action="store_true", help="Record the verified Miro upload. Requires --source-sha256 from the prepared packet.")
    bind.add_argument("--write", action="store_true", help="Apply the binding; otherwise print a unified diff.")

    check = subparsers.add_parser("check", help="Report selection and existing binding without creating content.")
    check.add_argument("source", type=Path)
    _add_selector_arguments(check)
    inspect = subparsers.add_parser("inspect", help="Read a Markdown snapshot and its saved Miro bindings.")
    inspect.add_argument("source", type=Path)
    return parser


def inspect_markdown(markdown: str) -> dict[str, object]:
    bindings = {}
    unlinked = {}
    error = None
    try:
        for diagram in mermaid_blocks(markdown):
            binding = diagram.binding
            line = markdown.count("\n", 0, diagram.block_start) + 1
            if binding:
                bindings[line] = {
                    "boardId": binding.board_id,
                    "widgetId": binding.widget_id,
                    "sourceSha256": diagram.source_sha256,
                    "syncStatus": diagram.sync_status,
                }
            else:
                unlinked[line] = diagram.source_sha256
    except ValueError as exc:
        error = str(exc)
    return {"markdown": markdown, "bindings": bindings, "unlinked": unlinked, "bindingError": error}


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    source_path: Path = args.source
    if not source_path.is_file():
        parser.error(f"Source file not found: {source_path}")
    markdown = source_path.read_text(encoding="utf-8")

    try:
        if args.command == "inspect":
            print(json.dumps(inspect_markdown(markdown)))
            return 0

        selection = _selection_from_args(markdown, args)
        if args.command == "prepare":
            if selection.binding and args.live_svg is None:
                raise ValueError("Read the bound widget with Canvas Composer read_as_svg and pass its snapshot with --live-svg.")
            packet = prepare_packet(
                selection,
                source_path=source_path.as_posix(),
                board_url=args.board_url,
                live_svg=args.live_svg.read_text(encoding="utf-8") if args.live_svg is not None else None,
            )
            if args.format == "svg":
                print(packet["svg"])
            else:
                print(json.dumps(packet, indent=2))
            return 0

        if args.command == "bind":
            if args.record_sync and not args.source_sha256:
                parser.error("--record-sync requires --source-sha256 from the verified Miro packet.")
            updated = bind_markdown(markdown, selection, args.miro_url, record_sync=args.record_sync)
            if updated == markdown:
                print(f"Miro binding already current: {source_path.as_posix()}")
                return 0
            if args.write:
                source_path.write_text(updated, encoding="utf-8")
                print(f"Updated Miro binding: {source_path.as_posix()}")
            else:
                print(
                    "".join(
                        difflib.unified_diff(
                            markdown.splitlines(keepends=True),
                            updated.splitlines(keepends=True),
                            fromfile=source_path.as_posix(),
                            tofile=source_path.as_posix(),
                        )
                    ),
                    end="",
                )
            return 0

        packet = prepare_packet(selection, source_path=source_path.as_posix())
        packet.pop("svg")
        print(json.dumps(packet, indent=2))
        return 0
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
