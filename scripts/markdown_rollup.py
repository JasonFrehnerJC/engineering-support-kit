#!/usr/bin/env python3
"""Build one Markdown rollup from chosen sections of several Markdown files.

A JSON config names the output file, the sources, and optionally the exact
headings to copy from each source. Source text is copied as written; only
heading levels shift so each source nests under its own label. Missing files
or headings fail closed. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
DEFAULT_GENERATOR = "markdown_rollup.py"


@dataclass(frozen=True)
class RollupSource:
    path: Path
    label: str
    sections: tuple[str, ...]
    strip_first_h1: bool


@dataclass(frozen=True)
class RollupConfig:
    title: str
    output_path: Path
    intro_lines: tuple[str, ...]
    sources: tuple[RollupSource, ...]


def _fail(message: str) -> None:
    raise SystemExit(message)


def _require_string(raw_value: object, field_name: str) -> str:
    if not isinstance(raw_value, str) or not raw_value.strip():
        _fail(f"Expected non-empty string for `{field_name}`")
    return raw_value.strip()


def _require_string_list(raw_value: object, field_name: str) -> tuple[str, ...]:
    if raw_value is None:
        return ()
    if not isinstance(raw_value, list) or any(not isinstance(item, str) or not item.strip() for item in raw_value):
        _fail(f"Expected string list for `{field_name}`")
    return tuple(item.strip() for item in raw_value)


def resolve_config_path(config_path: Path, raw_path: str, root_prefixes: Sequence[str] = ()) -> Path:
    """Resolve a path from a config file.

    Absolute paths stay as they are. Paths that start with one of the host's
    `root_prefixes` resolve from the current directory (the repository root).
    Everything else resolves from the config file's folder.
    """
    path = Path(raw_path)
    if path.is_absolute():
        return path
    normalized = raw_path.replace("\\", "/")
    if root_prefixes and normalized.startswith(tuple(root_prefixes)):
        return path.resolve()
    return (config_path.parent / path).resolve()


def load_rollup_config(config_path: Path, *, root_prefixes: Sequence[str] = ()) -> RollupConfig:
    try:
        raw_config = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SystemExit(f"Rollup config not found: {config_path}") from exc
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Rollup config is invalid JSON: {config_path}: {exc}") from exc

    if not isinstance(raw_config, dict):
        _fail("Rollup config must be a JSON object")

    title = _require_string(raw_config.get("title"), "title")
    output_raw = _require_string(raw_config.get("output"), "output")
    intro_lines = _require_string_list(raw_config.get("intro_lines"), "intro_lines")

    raw_sources = raw_config.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        _fail("Rollup config must contain a non-empty `sources` list")

    sources: list[RollupSource] = []
    for index, raw_source in enumerate(raw_sources, start=1):
        if not isinstance(raw_source, dict):
            _fail(f"`sources[{index}]` must be an object")
        raw_path = _require_string(raw_source.get("path"), f"sources[{index}].path")
        source_path = resolve_config_path(config_path, raw_path, root_prefixes)
        if not source_path.exists():
            _fail(f"Rollup source not found: {source_path}")
        label = raw_source.get("label")
        label_text = source_path.stem if label is None else _require_string(label, f"sources[{index}].label")
        sources.append(
            RollupSource(
                path=source_path,
                label=label_text,
                sections=_require_string_list(raw_source.get("sections"), f"sources[{index}].sections"),
                strip_first_h1=bool(raw_source.get("strip_first_h1", True)),
            )
        )

    return RollupConfig(
        title=title,
        output_path=resolve_config_path(config_path, output_raw, root_prefixes),
        intro_lines=intro_lines,
        sources=tuple(sources),
    )


def strip_leading_h1(markdown: str) -> str:
    lines = markdown.splitlines()
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index >= len(lines) or not re.match(r"^#\s+\S", lines[index].strip()):
        return markdown.strip()
    index += 1
    while index < len(lines) and not lines[index].strip():
        index += 1
    return "\n".join(lines[index:]).strip()


def shift_headings(markdown: str, level_delta: int) -> str:
    shifted_lines: list[str] = []
    in_fence = False
    for raw_line in markdown.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            shifted_lines.append(raw_line)
            continue
        if in_fence:
            shifted_lines.append(raw_line)
            continue
        match = HEADING_RE.match(raw_line)
        if not match:
            shifted_lines.append(raw_line)
            continue
        next_level = min(6, len(match.group(1)) + level_delta)
        shifted_lines.append(f"{'#' * next_level} {match.group(2)}")
    return "\n".join(shifted_lines).strip()


def extract_exact_heading_section(markdown: str, heading_line: str) -> str:
    lines = markdown.splitlines()
    for index, line in enumerate(lines):
        if line.strip() != heading_line:
            continue
        match = HEADING_RE.match(line.strip())
        if not match:
            _fail(f"Requested section is not a heading: {heading_line}")
        current_level = len(match.group(1))
        end_index = len(lines)
        for candidate in range(index + 1, len(lines)):
            heading_match = HEADING_RE.match(lines[candidate].strip())
            if heading_match and len(heading_match.group(1)) <= current_level:
                end_index = candidate
                break
        return "\n".join(lines[index:end_index]).strip()
    _fail(f"Requested heading not found: {heading_line}")
    raise AssertionError("unreachable")


def render_rollup(config: RollupConfig, *, generator: str = DEFAULT_GENERATOR) -> str:
    lines: list[str] = [
        f"# {config.title}",
        "",
        f"_Generated by `{generator}` from explicit source files._",
        "",
        "## Source Files",
    ]
    for source in config.sources:
        lines.append(f"- `{source.path.as_posix()}` — {source.label}")
    if config.intro_lines:
        lines.append("")
        lines.extend(config.intro_lines)

    for source in config.sources:
        source_text = source.path.read_text(encoding="utf-8")
        source_body = strip_leading_h1(source_text) if source.strip_first_h1 else source_text.strip()
        if source.sections:
            chunks = [extract_exact_heading_section(source_body, heading) for heading in source.sections]
            source_body = "\n\n".join(chunks).strip()
        lines.extend(
            [
                "",
                f"## {source.label}",
                "",
                f"_Source:_ `{source.path.as_posix()}`",
                "",
                shift_headings(source_body, 1),
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def build_rollup(
    config_path: Path,
    *,
    print_stdout: bool = False,
    check_only: bool = False,
    force_write: bool = False,
    root_prefixes: Sequence[str] = (),
    generator: str = DEFAULT_GENERATOR,
    title: str = "Markdown rollup",
) -> int:
    """Run one rollup the way the command line does; returns the exit status."""
    config = load_rollup_config(config_path, root_prefixes=root_prefixes)
    markdown = render_rollup(config, generator=generator)

    if check_only:
        print(f"{title} check")
        print(f"- config: {config_path.resolve().as_posix()}")
        print(f"- title: {config.title}")
        print(f"- output: {config.output_path.as_posix()}")
        print(f"- sources: {len(config.sources)}")
        for source in config.sources:
            section_label = ", ".join(source.sections) if source.sections else "full doc body"
            print(f"  - {source.path.as_posix()} :: {section_label}")
        return 0

    if print_stdout:
        print(markdown, end="")
        return 0

    if config.output_path.exists() and not force_write:
        raise SystemExit(f"Output already exists: {config.output_path.as_posix()} (use --force to overwrite)")
    config.output_path.parent.mkdir(parents=True, exist_ok=True)
    config.output_path.write_text(markdown, encoding="utf-8")
    print(f"Wrote rollup: {config.output_path.as_posix()}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a Markdown rollup from a JSON config.")
    parser.add_argument("--config", type=Path, required=True, help="Rollup config JSON.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stdout", action="store_true", help="Print the rollup instead of writing it.")
    mode.add_argument("--check", action="store_true", help="Validate the config and list sources; write nothing.")
    parser.add_argument("--force", action="store_true", help="Replace an existing output file.")
    parser.add_argument(
        "--root-prefix",
        action="append",
        default=[],
        help="Path prefix that resolves from the current directory instead of the config folder. Repeatable.",
    )
    args = parser.parse_args(argv)
    return build_rollup(
        args.config,
        print_stdout=args.stdout,
        check_only=args.check,
        force_write=args.force,
        root_prefixes=tuple(args.root_prefix),
    )


if __name__ == "__main__":
    raise SystemExit(main())
