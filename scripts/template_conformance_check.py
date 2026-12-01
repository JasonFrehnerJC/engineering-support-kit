#!/usr/bin/env python3
"""Check Markdown documents against their templates' heading rules, read-only.

A JSON config declares document families. Each family names its template files and the
headings a template must hold (in order, with optional closing sections), and may also
describe the documents written from the template: either an ordered list of required
headings, or an entry layout (one container heading, or direct entry headings, after the
introductory headings). Only filenames, top-level (`##`) headings, and their order are
checked; prose is not inspected and nothing is rewritten.

The heading checks come from template_heading_layout.py, which must sit beside this file.
Exit 0: no warnings. Exit 1: warnings found. Exit 2: invalid usage or config.
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from template_heading_layout import check_heading_layout, check_heading_order  # noqa: E402

INSTANCE_MODES = ("none", "ordered_required", "entry_layout")


@dataclass(frozen=True)
class Instance:
    mode: str = "none"
    paths: tuple[str, ...] = ()
    required: tuple[str, ...] = ()
    preamble: tuple[str, ...] = ()
    container: tuple[str, ...] = ()
    entry_patterns: tuple[str, ...] = ()
    layout_label: str = "entry"
    entry_label: str = "entry"


@dataclass(frozen=True)
class Family:
    family_id: str
    template_paths: tuple[str, ...]
    template_required: tuple[str, ...]
    template_optional_tail: tuple[str, ...]
    instance: Instance


@dataclass(frozen=True)
class Config:
    families: dict[str, Family]
    template_dir: str = ""
    template_filename_regex: re.Pattern[str] | None = None
    template_filename_message: str = ""
    skip_patterns: tuple[str, ...] = ()
    default_scan_paths: tuple[str, ...] = ()


class ConfigError(ValueError):
    pass


def _strings(value: Any, label: str, required: bool = False) -> tuple[str, ...]:
    if value is None:
        if required:
            raise ConfigError(f"{label} is required")
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"{label} must be a list of non-empty strings")
    if required and not value:
        raise ConfigError(f"{label} must not be empty")
    return tuple(value)


def load_config(path: Path) -> Config:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ConfigError(f"cannot read config {path}: {error}") from error
    if not isinstance(payload, dict):
        raise ConfigError("config must be a JSON object")
    families: dict[str, Family] = {}
    for index, item in enumerate(payload.get("families") or []):
        label = f"families[{index}]"
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            raise ConfigError(f"{label} needs a string id")
        if item["id"] in families:
            raise ConfigError(f"duplicate family id: {item['id']}")
        raw = item.get("instance") or {}
        if not isinstance(raw, dict):
            raise ConfigError(f"{label}.instance must be an object")
        mode = raw.get("mode", "none" if not raw else None)
        if mode not in INSTANCE_MODES:
            raise ConfigError(f"{label}.instance.mode must be one of {list(INSTANCE_MODES)}")
        labels = raw.get("labels") or {}
        instance = Instance(
            mode=mode,
            paths=_strings(raw.get("paths"), f"{label}.instance.paths"),
            required=_strings(raw.get("required"), f"{label}.instance.required", mode == "ordered_required"),
            preamble=_strings(raw.get("preamble"), f"{label}.instance.preamble"),
            container=_strings(raw.get("container"), f"{label}.instance.container"),
            entry_patterns=_strings(raw.get("entry_patterns"), f"{label}.instance.entry_patterns"),
            layout_label=str(labels.get("layout") or "entry"),
            entry_label=str(labels.get("entry") or "entry"),
        )
        if mode == "entry_layout" and not (instance.container or instance.entry_patterns):
            raise ConfigError(f"{label}.instance needs container or entry_patterns for entry_layout")
        for pattern in instance.entry_patterns:
            try:
                re.compile(pattern)
            except re.error as error:
                raise ConfigError(f"{label}.instance.entry_patterns: bad pattern {pattern!r}: {error}") from error
        families[item["id"]] = Family(
            item["id"],
            _strings(item.get("template_paths"), f"{label}.template_paths"),
            _strings(item.get("template_required"), f"{label}.template_required", True),
            _strings(item.get("template_optional_tail"), f"{label}.template_optional_tail"),
            instance,
        )
    if not families:
        raise ConfigError("config needs at least one family")
    regex = None
    if payload.get("template_filename_regex"):
        try:
            regex = re.compile(str(payload["template_filename_regex"]))
        except re.error as error:
            raise ConfigError(f"template_filename_regex: {error}") from error
    return Config(
        families,
        str(payload.get("template_dir") or "").rstrip("/"),
        regex,
        str(payload.get("template_filename_message") or ""),
        _strings(payload.get("skip_patterns"), "skip_patterns"),
        _strings(payload.get("default_scan_paths"), "default_scan_paths"),
    )


def parse_h2_headings(path: Path) -> list[str]:
    return [line[3:].strip() for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("## ")]


def expand_inputs(raw_inputs: Sequence[str]) -> tuple[list[Path], list[str]]:
    resolved: list[Path] = []
    missing: list[str] = []
    for raw_input in raw_inputs:
        if any(char in raw_input for char in "*?[]"):
            if Path(raw_input).is_absolute():
                matches = [Path(item) for item in sorted(glob.glob(raw_input))]
            else:
                matches = sorted(Path().glob(raw_input))
            if not matches:
                missing.append(raw_input)
                continue
        else:
            path = Path(raw_input)
            if not path.exists():
                missing.append(raw_input)
                continue
            matches = [path]
        for match in matches:
            if match.is_dir():
                resolved.extend(sorted(child for child in match.rglob("*.md") if child.is_file()))
            elif match.is_file():
                resolved.append(match)
    unique: dict[str, Path] = {}
    for path in resolved:
        unique.setdefault(str(path), path)
    return list(unique.values()), missing


def classify(path: str, config: Config) -> tuple[str | None, str | None]:
    """(family id, kind) where kind is template, instance, template_helper, template_unknown, or None."""
    if any(fnmatch(path, pattern) for pattern in config.skip_patterns):
        return None, "template_helper"
    for family in config.families.values():
        if any(fnmatch(path, pattern) for pattern in family.template_paths):
            return family.family_id, "template"
    if config.template_dir and path.startswith(f"{config.template_dir}/"):
        return None, "template_unknown"
    for family in config.families.values():
        if any(fnmatch(path, pattern) for pattern in family.instance.paths):
            return family.family_id, "instance"
    return None, None


def validate_required_order(headings: list[str], required: Sequence[str], optional_tail: Sequence[str] = ()) -> list[str]:
    missing, out_of_order, early_tail = check_heading_order(headings, required, optional_tail=optional_tail)
    warnings = [f"missing heading: ## {heading}" for heading in missing]
    if out_of_order:
        warnings.append(f"heading order drift: expected ## {' -> '.join(required)}")
    warnings.extend(f"heading order drift: ## {heading} should appear after the standard template sections"
                    for heading in early_tail)
    return warnings


def validate_template(path: Path, family: Family, config: Config) -> list[str]:
    warnings: list[str] = []
    if (config.template_filename_regex and config.template_dir
            and str(path).startswith(f"{config.template_dir}/")
            and not config.template_filename_regex.match(path.name)):
        warnings.append("template filename drift: " + (
            config.template_filename_message or f"expected a name matching {config.template_filename_regex.pattern}"))
    warnings.extend(validate_required_order(parse_h2_headings(path), family.template_required,
                                            family.template_optional_tail))
    return warnings


def validate_entry_layout(headings: list[str], instance: Instance) -> list[str]:
    issues = check_heading_layout(headings, container_headings=instance.container,
                                  direct_heading_patterns=instance.entry_patterns,
                                  preamble_headings=instance.preamble)
    warnings: list[str] = []
    for issue in issues:
        if issue == "missing_content":
            warnings.append(f"no recognized {instance.layout_label} heading layout found; expected a container "
                            f"heading or direct {instance.entry_label} headings")
        elif issue == "multiple_containers":
            warnings.append(f"multiple {instance.layout_label} container headings found; expected one top-level "
                            f"{instance.entry_label} container")
        elif issue == "late_preamble":
            content = [index for index, heading in enumerate(headings)
                       if heading in instance.container or any(re.match(p, heading) for p in instance.entry_patterns)]
            first = min(content)
            warnings.extend(f"heading order drift: ## {heading} should appear before {instance.entry_label} headings"
                            for index, heading in enumerate(headings) if heading in instance.preamble and index > first)
    return warnings


def validate_instance(path: Path, family: Family) -> list[str]:
    headings = parse_h2_headings(path)
    if family.instance.mode == "ordered_required":
        return validate_required_order(headings, family.instance.required)
    if family.instance.mode == "entry_layout":
        return validate_entry_layout(headings, family.instance)
    return []


def render_stdout_report(mode_label: str, scanned: int, informational: list[str],
                         warnings_by_path: dict[str, list[str]]) -> list[str]:
    lines = [f"Template conformance check ({mode_label})", f"Scanned files: {scanned}"]
    if informational:
        lines.append("Informational:")
        lines.extend(f"- {item}" for item in informational)
    if not warnings_by_path:
        lines.append("No template-conformance warnings found.")
        return lines
    lines.append("Warnings:")
    for path in sorted(warnings_by_path):
        lines.append(path)
        lines.extend(f"- {warning}" for warning in warnings_by_path[path])
    return lines


def render_markdown_report(title: str, mode_label: str, scanned: int, informational: list[str],
                           warnings_by_path: dict[str, list[str]]) -> str:
    warning_count = sum(len(items) for items in warnings_by_path.values())
    lines = [
        f"# {title}", "", f"_Generated: {datetime.now().astimezone().isoformat(timespec='seconds')}_", "",
        "## Summary", "", "| Metric | Value |", "| --- | --- |",
        f"| Scan mode | `{mode_label}` |", f"| Scanned files | `{scanned}` |",
        f"| Files with warnings | `{len(warnings_by_path)}` |", f"| Warning count | `{warning_count}` |",
        f"| Informational items | `{len(informational)}` |", "",
        f"- Scan mode: `{mode_label}`", f"- Scanned files: `{scanned}`",
        f"- Files with warnings: `{len(warnings_by_path)}`", f"- Warning count: `{warning_count}`",
        f"- Informational items: `{len(informational)}`",
    ]
    if warnings_by_path:
        lines.extend(["", "## Warnings"])
        for path in sorted(warnings_by_path):
            lines.append(f"### `{path}`")
            lines.extend(f"- {warning}" for warning in warnings_by_path[path])
            lines.append("")
        if lines[-1] == "":
            lines.pop()
    else:
        lines.extend(["", "## Warnings", "No template-conformance warnings found."])
    if informational:
        lines.extend(["", "## Informational"])
        lines.extend(f"- {item}" for item in informational)
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="*", help="Files, folders (every *.md below), or globs to scan.")
    parser.add_argument("--config", type=Path, required=True, help="JSON config declaring the document families.")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--templates-only", action="store_true")
    scope.add_argument("--instances-only", action="store_true")
    parser.add_argument("--family", action="append", default=[], metavar="ID", help="Only this family; repeatable.")
    parser.add_argument("--strict", action="store_true",
                        help="Report unknown file families and unmatched inputs as warnings.")
    parser.add_argument("--report-md", type=Path, help="Also write a Markdown report here.")
    parser.add_argument("--report-title", default="Template Conformance Report")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as error:
        print(f"template-conformance-check: {error}", file=sys.stderr)
        return 2
    for family_id in args.family:
        if family_id not in config.families:
            print(f"Unknown family: {family_id}", file=sys.stderr)
            return 2
    inputs = list(args.paths) or list(config.default_scan_paths)
    if not inputs:
        print("template-conformance-check: no paths given and the config lists no default_scan_paths",
              file=sys.stderr)
        return 2

    filters = set(args.family)
    paths, missing_inputs = expand_inputs(inputs)
    warnings_by_path: dict[str, list[str]] = {}
    informational: list[str] = []
    scanned = 0
    for path in paths:
        normalized = str(path)
        family_id, kind = classify(normalized, config)
        if kind == "template_helper":
            informational.append(f"skipped template helper file: {normalized}")
            continue
        if family_id is None or kind is None:
            if args.strict:
                warnings_by_path[normalized] = ["unknown file family"]
            else:
                informational.append(f"unknown file family: {normalized}")
            continue
        if filters and family_id not in filters:
            continue
        if args.templates_only and kind != "template":
            continue
        if args.instances_only and kind != "instance":
            continue
        family = config.families[family_id]
        try:
            warnings = validate_template(path, family, config) if kind == "template" else validate_instance(path, family)
        except (OSError, UnicodeDecodeError) as error:
            informational.append(f"unreadable, skipped: {normalized} ({error})")
            continue
        scanned += 1
        if warnings:
            warnings_by_path[normalized] = warnings
    for item in missing_inputs:
        if args.strict:
            warnings_by_path[f"(input) {item}"] = ["no matches for input"]
        else:
            informational.append(f"no matches for input: {item}")

    mode_bits = ["templates only" if args.templates_only else "instances only" if args.instances_only
                 else "templates + instances"]
    if filters:
        mode_bits.append("families=" + ",".join(sorted(filters)))
    if args.strict:
        mode_bits.append("strict")
    mode_label = "; ".join(mode_bits)
    print("\n".join(render_stdout_report(mode_label, scanned, informational, warnings_by_path)))
    if args.report_md:
        try:
            args.report_md.parent.mkdir(parents=True, exist_ok=True)
            args.report_md.write_text(
                render_markdown_report(args.report_title, mode_label, scanned, informational, warnings_by_path),
                encoding="utf-8")
        except OSError as error:
            print(f"Failed to write markdown report: {args.report_md} ({error})", file=sys.stderr)
            return 2
    return 1 if warnings_by_path else 0


if __name__ == "__main__":
    raise SystemExit(main())
