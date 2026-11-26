#!/usr/bin/env python3
"""Export titled Mermaid diagrams from Markdown documents to SVG or PNG files.

A JSON manifest maps each documentation system to its overview document, an
output folder, and the Mermaid diagrams to export by their front-matter
`title`. `refresh` renders each diagram with Mermaid's `mmdc` command and
rewrites only files whose bytes changed. `list`, `check`, and `scaffold` read
or extend the manifest. Standard library only; `mmdc` is needed for `refresh`.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

MERMAID_BLOCK_RE = re.compile(r"(?ms)^```mermaid\s*\n(.*?)^```[ \t]*$")
MERMAID_TITLE_RE = re.compile(r"(?m)^title:\s*(.+?)\s*$")
FORMATS = ("svg", "png")
DEFAULT_MMDC_HINT = "Install @mermaid-js/mermaid-cli to provide `mmdc`."


@dataclass(frozen=True)
class MermaidBlock:
    raw_text: str
    title: str | None


@dataclass(frozen=True)
class DiagramSpec:
    title: str
    output_base: str


@dataclass(frozen=True)
class DiagramSystemConfig:
    overview_path: Path
    output_dir: Path
    diagrams: tuple[DiagramSpec, ...]


# Renders one Mermaid source file to one output file; returns (exit status, error text).
Renderer = Callable[[Path, Path], "tuple[int, str]"]


def _fail(message: str) -> None:
    raise SystemExit(message)


def _require_string(raw_value: object, field_name: str) -> str:
    if not isinstance(raw_value, str) or not raw_value.strip():
        _fail(f"Expected non-empty string for `{field_name}`")
    return raw_value.strip()


def resolve_manifest_path(manifest_path: Path, raw_path: str, root_prefixes: Sequence[str] = ()) -> Path:
    """Resolve a manifest path: absolute as is, host root prefixes from the
    current directory, anything else from the manifest's folder."""
    path = Path(raw_path)
    if path.is_absolute():
        return path
    normalized = raw_path.replace("\\", "/")
    if root_prefixes and normalized.startswith(tuple(root_prefixes)):
        return path.resolve()
    return (manifest_path.parent / path).resolve()


def extract_mermaid_blocks(markdown: str) -> tuple[MermaidBlock, ...]:
    blocks: list[MermaidBlock] = []
    for match in MERMAID_BLOCK_RE.finditer(markdown):
        raw_text = match.group(1).strip()
        title = None
        if raw_text.startswith("---"):
            closing_index = raw_text.find("\n---", 3)
            if closing_index != -1:
                title_match = MERMAID_TITLE_RE.search(raw_text[: closing_index + 4])
                if title_match:
                    title = title_match.group(1).strip()
        blocks.append(MermaidBlock(raw_text=raw_text, title=title))
    return tuple(blocks)


def _read_manifest(manifest_path: Path) -> dict:
    try:
        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SystemExit(f"Diagram export manifest not found: {manifest_path}") from exc
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Diagram export manifest is invalid JSON: {manifest_path}: {exc}") from exc
    if not isinstance(raw_manifest, dict):
        _fail("Diagram export manifest must be a JSON object")
    return raw_manifest


def load_diagram_manifest_raw(manifest_path: Path) -> dict:
    """Return the manifest as JSON data; `systems` may be empty (for scaffolding)."""
    raw_manifest = _read_manifest(manifest_path)
    if not isinstance(raw_manifest.get("systems"), dict):
        _fail("Diagram export manifest must contain a `systems` object")
    return raw_manifest


def load_diagram_manifest(manifest_path: Path, *, root_prefixes: Sequence[str] = ()) -> dict[str, DiagramSystemConfig]:
    systems_raw = _read_manifest(manifest_path).get("systems")
    if not isinstance(systems_raw, dict) or not systems_raw:
        _fail("Diagram export manifest must contain a non-empty `systems` object")

    systems: dict[str, DiagramSystemConfig] = {}
    for system_name, raw_system in systems_raw.items():
        if not isinstance(raw_system, dict):
            _fail(f"Manifest entry for `{system_name}` must be an object")
        overview_path = resolve_manifest_path(
            manifest_path, _require_string(raw_system.get("overview"), f"{system_name}.overview"), root_prefixes
        )
        output_dir = resolve_manifest_path(
            manifest_path, _require_string(raw_system.get("output_dir"), f"{system_name}.output_dir"), root_prefixes
        )
        diagrams_raw = raw_system.get("diagrams")
        if not isinstance(diagrams_raw, list) or not diagrams_raw:
            _fail(f"Manifest entry for `{system_name}` must contain a non-empty `diagrams` list")
        diagrams: list[DiagramSpec] = []
        for index, raw_diagram in enumerate(diagrams_raw, start=1):
            if not isinstance(raw_diagram, dict):
                _fail(f"`{system_name}.diagrams[{index}]` must be an object")
            diagrams.append(
                DiagramSpec(
                    title=_require_string(raw_diagram.get("title"), f"{system_name}.diagrams[{index}].title"),
                    output_base=_require_string(raw_diagram.get("output_base"), f"{system_name}.diagrams[{index}].output_base"),
                )
            )
        systems[system_name] = DiagramSystemConfig(overview_path, output_dir, tuple(diagrams))
    return systems


def list_systems(manifest_path: Path, *, root_prefixes: Sequence[str] = ()) -> int:
    systems = load_diagram_manifest(manifest_path, root_prefixes=root_prefixes)
    print("Diagram export manifest systems")
    for system_name in sorted(systems):
        config = systems[system_name]
        print(f"- {system_name}")
        print(f"  - overview: {config.overview_path.as_posix()}")
        print(f"  - output dir: {config.output_dir.as_posix()}")
        print(f"  - diagrams: {len(config.diagrams)}")
    return 0


def _system(systems: dict[str, DiagramSystemConfig], system_name: str, context: str) -> DiagramSystemConfig:
    if system_name not in systems:
        available = ", ".join(sorted(systems))
        _fail(f"System is not configured{context}: {system_name}. Available: {available}")
    return systems[system_name]


def check_system(manifest_path: Path, system_name: str, *, root_prefixes: Sequence[str] = ()) -> int:
    config = _system(load_diagram_manifest(manifest_path, root_prefixes=root_prefixes), system_name, "")
    print("Diagram export manifest check")
    print(f"- system: {system_name}")
    print(f"- overview: {config.overview_path.as_posix()}")
    print(f"- output dir: {config.output_dir.as_posix()}")
    print(f"- diagrams: {len(config.diagrams)}")
    for spec in config.diagrams:
        print(f"  - {spec.title} -> {spec.output_base}")
    return 0


def scaffold_system(
    manifest_path: Path,
    system_name: str,
    *,
    overview: str,
    output_dir: str,
    titles: Sequence[str],
    output_bases: Sequence[str],
    write: bool = False,
) -> int:
    if not overview or not output_dir:
        _fail("Expected both --overview and --output-dir")
    if len(titles) != len(output_bases) or not titles:
        _fail("Expected matching repeated --title / --output-base pairs")
    raw_manifest = load_diagram_manifest_raw(manifest_path)
    systems = raw_manifest["systems"]
    if system_name in systems:
        _fail(f"System already exists in manifest: {system_name}")
    systems[system_name] = {
        "overview": overview,
        "output_dir": output_dir,
        "diagrams": [{"title": title, "output_base": base} for title, base in zip(titles, output_bases)],
    }
    rendered = json.dumps(raw_manifest, indent=2) + "\n"
    if write:
        manifest_path.write_text(rendered, encoding="utf-8")
        print(f"Updated manifest: {manifest_path.as_posix()}")
    else:
        print(rendered, end="")
    return 0


def mmdc_renderer(mmdc_path: str) -> Renderer:
    def render(source_file: Path, output_file: Path) -> tuple[int, str]:
        result = subprocess.run(
            [mmdc_path, "-i", str(source_file), "-o", str(output_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode, result.stderr.strip() or result.stdout.strip()

    return render


def refresh_system(
    manifest_path: Path,
    system_name: str,
    *,
    formats: Sequence[str] = FORMATS,
    check_only: bool = False,
    root_prefixes: Sequence[str] = (),
    mmdc_hint: str = DEFAULT_MMDC_HINT,
    mmdc_path: str | None = None,
    renderer: Renderer | None = None,
) -> int:
    """Render one system's diagrams. `renderer` replaces `mmdc` (for tests)."""
    if renderer is None:
        mmdc_path = mmdc_path or shutil.which("mmdc")
        if not mmdc_path:
            _fail(f"`mmdc` is not installed or not on PATH. {mmdc_hint}".rstrip())
        renderer = mmdc_renderer(mmdc_path)
    tool_label = mmdc_path or "custom renderer"

    systems = load_diagram_manifest(manifest_path, root_prefixes=root_prefixes)
    config = _system(systems, system_name, " for diagram export refresh")
    if not config.overview_path.exists():
        _fail(f"Overview file not found: {config.overview_path}")

    blocks = extract_mermaid_blocks(config.overview_path.read_text(encoding="utf-8"))
    blocks_by_title = {block.title: block.raw_text for block in blocks if block.title}
    missing_titles = [spec.title for spec in config.diagrams if spec.title not in blocks_by_title]
    if missing_titles:
        _fail(
            "Configured Mermaid block titles were not found in "
            f"{config.overview_path.as_posix()}: {', '.join(missing_titles)}"
        )

    if check_only:
        print("Diagram export refresh check")
        print(f"- system: {system_name}")
        print(f"- overview: {config.overview_path.as_posix()}")
        print(f"- output dir: {config.output_dir.as_posix()}")
        print(f"- mmdc: {tool_label}")
        print(f"- formats: {', '.join(formats)}")
        print(f"- diagrams: {len(config.diagrams)}")
        for spec in config.diagrams:
            outputs = ", ".join(f"{spec.output_base}.{fmt}" for fmt in formats)
            print(f"  - {spec.title} -> {outputs}")
        return 0

    config.output_dir.mkdir(parents=True, exist_ok=True)
    changed: list[str] = []
    unchanged: list[str] = []
    with tempfile.TemporaryDirectory() as temp_dir_raw:
        temp_dir = Path(temp_dir_raw)
        for spec in config.diagrams:
            source_file = temp_dir / f"{spec.output_base}.mmd"
            source_file.write_text(blocks_by_title[spec.title].strip() + "\n", encoding="utf-8")
            for fmt in formats:
                temp_output = temp_dir / f"{spec.output_base}.{fmt}"
                target_output = config.output_dir / temp_output.name
                status, error_text = renderer(source_file, temp_output)
                if status != 0:
                    _fail(f"mmdc failed for {spec.title} ({fmt}): {error_text}")
                new_bytes = temp_output.read_bytes()
                old_bytes = target_output.read_bytes() if target_output.exists() else None
                if old_bytes == new_bytes:
                    unchanged.append(target_output.as_posix())
                    continue
                target_output.write_bytes(new_bytes)
                changed.append(target_output.as_posix())

    print("Diagram export refresh")
    print(f"- system: {system_name}")
    print(f"- overview: {config.overview_path.as_posix()}")
    print(f"- output dir: {config.output_dir.as_posix()}")
    print(f"- mmdc: {tool_label}")
    print(f"- changed: {len(changed)}")
    for path in changed:
        print(f"  - {path}")
    print(f"- unchanged: {len(unchanged)}")
    for path in unchanged:
        print(f"  - {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Export titled Mermaid diagrams listed in a manifest.")
    parser.add_argument("--manifest", type=Path, required=True, help="Diagram export manifest JSON.")
    parser.add_argument(
        "--root-prefix", action="append", default=[],
        help="Path prefix that resolves from the current directory instead of the manifest folder. Repeatable.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List configured systems.")
    check = commands.add_parser("check", help="Show one system's diagram mapping.")
    check.add_argument("system")
    scaffold = commands.add_parser("scaffold", help="Add a system to the manifest (dry run unless --write).")
    scaffold.add_argument("system")
    scaffold.add_argument("--overview", required=True)
    scaffold.add_argument("--output-dir", required=True)
    scaffold.add_argument("--title", action="append", default=[])
    scaffold.add_argument("--output-base", action="append", default=[])
    scaffold.add_argument("--write", action="store_true")
    refresh = commands.add_parser("refresh", help="Render one system's diagrams with mmdc.")
    refresh.add_argument("system")
    refresh.add_argument("--format", action="append", choices=FORMATS, help="svg and/or png (default: both).")
    refresh.add_argument("--check", action="store_true", help="Validate titles and list outputs; render nothing.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    prefixes = tuple(args.root_prefix)
    if args.command == "list":
        return list_systems(args.manifest, root_prefixes=prefixes)
    if args.command == "check":
        return check_system(args.manifest, args.system, root_prefixes=prefixes)
    if args.command == "scaffold":
        return scaffold_system(
            args.manifest, args.system, overview=args.overview, output_dir=args.output_dir,
            titles=args.title, output_bases=args.output_base, write=args.write,
        )
    return refresh_system(
        args.manifest, args.system, formats=tuple(args.format or FORMATS),
        check_only=args.check, root_prefixes=prefixes,
    )


if __name__ == "__main__":
    raise SystemExit(main())
