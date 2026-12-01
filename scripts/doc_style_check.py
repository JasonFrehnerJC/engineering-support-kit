#!/usr/bin/env python3
"""Warning-only style checks for Markdown task-list documents.

Three mechanical checks, each reported with a line number and never fixed:

  status-marker-format          a task line whose status marker is not a checkbox, a status
                                emoji, or a checkbox plus a status emoji
  mixed-status-marker-styles    one file mixing checkbox, emoji, and checkbox+emoji styles
  duplicate-section-heading     the same `##` heading twice (code fences are skipped)

An optional JSON config declares document families (which paths each applies to and which
checks run) plus the status emoji vocabulary and any markers to flag. Files that match no
family are listed as informational and skipped. Standard library only; it reads files and
never rewrites them. Exit 0 when the scan completes, even with warnings; exit 2 on bad usage.
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Sequence

RULES = ("status-marker-format", "mixed-status-marker-styles", "duplicate-section-heading")
DEFAULT_STATUS_EMOJIS = "✅🟡🔴🟣🔵⚪🟢🟠🔶🔷"
DEFAULT_FIXABILITY = "manual-review"
BUILTIN_FAMILY = "default"


@dataclass(frozen=True)
class Family:
    family_id: str
    path_patterns: tuple[str, ...]
    rule_ids: tuple[str, ...]
    fixability: str


@dataclass(frozen=True)
class Finding:
    rule_id: str
    line: int
    message: str
    fixability: str


@dataclass(frozen=True)
class Config:
    families: tuple[Family, ...]
    default_scan_paths: tuple[str, ...]
    status_emojis: str
    disallowed_markers: tuple[str, ...]


class ConfigError(ValueError):
    pass


def default_config() -> Config:
    """One family that matches every scanned file and runs every check."""
    return Config((Family(BUILTIN_FAMILY, ("*",), RULES, DEFAULT_FIXABILITY),), (), DEFAULT_STATUS_EMOJIS, ())


def _strings(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"{label} must be a list of non-empty strings")
    return tuple(value)


def load_config(path: Path) -> Config:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ConfigError(f"cannot read config {path}: {error}") from error
    if not isinstance(payload, dict):
        raise ConfigError("config must be a JSON object")
    families = []
    for index, item in enumerate(payload.get("families") or []):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            raise ConfigError(f"families[{index}] needs a string id")
        rules = _strings(item.get("rules", list(RULES)), f"families[{index}].rules")
        unknown = [rule for rule in rules if rule not in RULES]
        if unknown:
            raise ConfigError(f"families[{index}] has unknown rules {unknown}; known rules are {list(RULES)}")
        families.append(Family(item["id"], _strings(item.get("paths"), f"families[{index}].paths"), rules,
                               str(item.get("fixability") or DEFAULT_FIXABILITY)))
    if not families:
        raise ConfigError("config needs at least one family")
    if len({family.family_id for family in families}) != len(families):
        raise ConfigError("family ids must be unique")
    emojis = payload.get("status_emojis", DEFAULT_STATUS_EMOJIS)
    if not isinstance(emojis, str) or not emojis:
        raise ConfigError("status_emojis must be a non-empty string of emoji")
    return Config(
        tuple(families),
        _strings(payload.get("default_scan_paths", []), "default_scan_paths"),
        emojis,
        _strings(payload.get("disallowed_markers", []), "disallowed_markers"),
    )


def expand_inputs(inputs: Sequence[str]) -> tuple[list[Path], list[str]]:
    paths: list[Path] = []
    missing: list[str] = []
    for raw_input in inputs:
        if any(character in raw_input for character in "*?[]"):
            matches = [Path(item) for item in sorted(glob.glob(raw_input))]
            if not matches:
                missing.append(raw_input)
                continue
        else:
            candidate = Path(raw_input)
            if not candidate.exists():
                missing.append(raw_input)
                continue
            matches = [candidate]
        for match in matches:
            if match.is_dir():
                paths.extend(sorted(path for path in match.rglob("*.md") if path.is_file()))
            elif match.is_file():
                paths.append(match)
    unique: dict[str, Path] = {}
    for path in paths:
        unique.setdefault(str(path), path)
    return list(unique.values()), missing


def resolve_family(path: Path, config: Config, family_filters: set[str]) -> Family | None:
    for family in config.families:
        if family_filters and family.family_id not in family_filters:
            continue
        if any(fnmatch(str(path), pattern) for pattern in family.path_patterns):
            return family
    return None


def check_document(path: Path, family: Family, config: Config) -> list[Finding]:
    emojis = re.escape(config.status_emojis)
    checkbox_re = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s*(.*)$")
    invalid_checkbox_re = re.compile(r"^\s*[-*+]\s+(\[[^\]A-Za-z0-9 ]\])")
    emoji_re = re.compile(rf"^\s*[-*+]\s+([{emojis}])\s+(.*)$")
    checkbox_emoji_re = re.compile(rf"^\s*[-*+]\s+\[([ xX])\]\s+(?:\*\*)?([{emojis}])(?:\s+|(?=\*))")
    status_like_re = re.compile(r"^\s*[-*+]\s+(?:\[[^]]*\]\s*)?(?:\*\*)?([^\s*]+)")
    disallowed = set(config.disallowed_markers)
    rules = set(family.rule_ids)

    def status_style(line: str) -> str | None:
        if checkbox_emoji_re.match(line):
            return "checkbox+emoji"
        if checkbox_re.match(line):
            return "checkbox"
        if emoji_re.match(line):
            return "emoji"
        return None

    findings: list[Finding] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    styles: list[tuple[int, str]] = []
    allowed = "checkbox, status emoji, or checkbox plus status emoji"

    for line_number, line in enumerate(lines, start=1):
        style = status_style(line)
        if style:
            styles.append((line_number, style))
            continue
        if "status-marker-format" not in rules:
            continue
        invalid = invalid_checkbox_re.match(line)
        if invalid:
            findings.append(Finding("status-marker-format", line_number,
                                    f"unrecognized task status marker '{invalid.group(1)}'; allowed shapes are {allowed}",
                                    family.fixability))
            continue
        marker_match = status_like_re.match(line)
        if marker_match:
            marker = marker_match.group(1).strip("*:")
            if marker.startswith("[") or marker in disallowed:
                findings.append(Finding("status-marker-format", line_number,
                                        f"unrecognized task status marker '{marker}'; allowed shapes are {allowed}",
                                        family.fixability))

    distinct = sorted({style for _, style in styles})
    if "mixed-status-marker-styles" in rules and len(distinct) > 1:
        first_lines = ", ".join(
            f"{style} at line {next(line for line, value in styles if value == style)}" for style in distinct)
        findings.append(Finding("mixed-status-marker-styles", min(line for line, _ in styles),
                                f"mixed task status styles: {first_lines}", family.fixability))

    if "duplicate-section-heading" in rules:
        heading_lines: dict[str, list[int]] = {}
        in_fence = False
        for line_number, line in enumerate(lines, start=1):
            if re.match(r"^\s*(```|~~~)", line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            heading = re.match(r"^##\s+(.+?)\s*#*\s*$", line)
            if heading:
                heading_lines.setdefault(heading.group(1).strip().casefold(), []).append(line_number)
        for occurrences in heading_lines.values():
            if len(occurrences) > 1:
                display = lines[occurrences[0] - 1][3:].strip().rstrip("#").strip()
                findings.append(Finding("duplicate-section-heading", occurrences[1],
                                        f"duplicate section heading '## {display}' at lines "
                                        f"{', '.join(map(str, occurrences))}", family.fixability))
    return sorted(findings, key=lambda item: (item.line, item.rule_id))


def render_report(title: str, matched: int, findings_by_path: dict[str, list[Finding]], informational: list[str]) -> str:
    warning_count = sum(len(findings) for findings in findings_by_path.values())
    rule_counts = Counter(finding.rule_id for findings in findings_by_path.values() for finding in findings)
    output = [
        f"# {title}", "",
        f"_Generated: {datetime.now().astimezone().isoformat(timespec='seconds')}_", "",
        "## Summary", "", "| Metric | Value |", "| --- | ---: |",
        f"| Matched files | `{matched}` |",
        f"| Files with warnings | `{len(findings_by_path)}` |",
        f"| Warnings | `{warning_count}` |",
        f"| Informational items | `{len(informational)}` |",
    ]
    if rule_counts:
        output.extend(["", "## Rule Counts", "", "| Rule | Count |", "| --- | ---: |"])
        output.extend(f"| `{rule_id}` | `{count}` |" for rule_id, count in sorted(rule_counts.items()))
    output.extend(["", "## Warnings", ""])
    if findings_by_path:
        for path, findings in sorted(findings_by_path.items()):
            output.extend([f"### `{path}`", ""])
            output.extend(f"- `{item.rule_id}` at line `{item.line}`: {item.message} **Fixability:** {item.fixability}."
                          for item in findings)
            output.append("")
    else:
        output.extend(["No documentation-style warnings found.", ""])
    if informational:
        output.extend(["## Informational", ""])
        output.extend(f"- {item}" for item in informational)
        output.append("")
    return "\n".join(output)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="*", help="Files, folders (every *.md below), or globs to scan.")
    parser.add_argument("--config", type=Path, help="JSON config: families, emoji vocabulary, markers to flag.")
    parser.add_argument("--family", action="append", default=[], metavar="ID",
                        help="Only scan files of this family; repeatable.")
    parser.add_argument("--rule", action="append", default=[], metavar="RULE", choices=RULES,
                        help="Run only this check; repeatable (default: every check the family lists).")
    parser.add_argument("--report-md", type=Path, help="Also write a Markdown report here.")
    parser.add_argument("--report-title", default="Documentation Style Report")
    parser.add_argument("--fail-on-warnings", action="store_true",
                        help="Exit 1 when any warning is found (default: exit 0).")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config) if args.config else default_config()
    except ConfigError as error:
        print(f"doc-style-check: {error}", file=sys.stderr)
        return 2
    known = {family.family_id for family in config.families}
    for family_id in args.family:
        if family_id not in known:
            print(f"Unknown family: {family_id}", file=sys.stderr)
            return 2
    if args.rule:
        wanted = tuple(rule for rule in RULES if rule in args.rule)
        config = Config(tuple(Family(f.family_id, f.path_patterns, tuple(r for r in f.rule_ids if r in wanted),
                                     f.fixability) for f in config.families),
                        config.default_scan_paths, config.status_emojis, config.disallowed_markers)
    inputs = list(args.paths) or list(config.default_scan_paths)
    if not inputs:
        print("doc-style-check: no paths given and the config lists no default_scan_paths", file=sys.stderr)
        return 2

    paths, missing = expand_inputs(inputs)
    informational = [f"missing input: {item}" for item in missing]
    findings_by_path: dict[str, list[Finding]] = {}
    matched = 0
    filters = set(args.family)
    for path in paths:
        family = resolve_family(path, config, filters)
        if family is None:
            informational.append(f"unknown family, skipped: {path}")
            continue
        matched += 1
        try:
            findings = check_document(path, family, config)
        except (OSError, UnicodeDecodeError) as error:
            informational.append(f"unreadable, skipped: {path} ({error})")
            matched -= 1
            continue
        if findings:
            findings_by_path[str(path)] = findings

    warning_count = sum(len(findings) for findings in findings_by_path.values())
    print("Documentation style check (warning-only)")
    print(f"Matched files: {matched}")
    print(f"Files with warnings: {len(findings_by_path)}")
    print(f"Warnings: {warning_count}")
    if informational:
        print("Informational:")
        for item in informational:
            print(f"- {item}")
    if findings_by_path:
        print("Warnings:")
        for path, findings in sorted(findings_by_path.items()):
            print(path)
            for finding in findings:
                print(f"- [{finding.rule_id}] line {finding.line}: {finding.message} ({finding.fixability})")
    else:
        print("No documentation-style warnings found.")
    if args.report_md:
        args.report_md.parent.mkdir(parents=True, exist_ok=True)
        args.report_md.write_text(render_report(args.report_title, matched, findings_by_path, informational),
                                  encoding="utf-8")
        print(f"Markdown report: {args.report_md}")
    return 1 if args.fail_on_warnings and warning_count else 0


if __name__ == "__main__":
    raise SystemExit(main())
