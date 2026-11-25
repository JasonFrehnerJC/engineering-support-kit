"""Check an ordered list of Markdown headings against caller-supplied rules."""
from __future__ import annotations

import re
from collections.abc import Sequence


def check_heading_order(
    headings: Sequence[str],
    required: Sequence[str],
    *,
    optional_tail: Sequence[str] = (),
) -> tuple[tuple[str, ...], bool, tuple[str, ...]]:
    """Return missing required headings, an order violation, and early tail headings.

    A tail heading is early when it appears before any present required heading.
    """
    positions: dict[str, int] = {}
    for index, heading in enumerate(headings):
        positions.setdefault(heading, index)

    missing = tuple(heading for heading in required if heading not in positions)
    required_positions = [positions[heading] for heading in required if heading in positions]
    out_of_order = any(
        previous >= current for previous, current in zip(required_positions, required_positions[1:])
    )
    early_tail = ()
    if required_positions:
        # Tail headings belong after every required heading, wherever the
        # required headings ended up (they may be out of order).
        last_required = max(required_positions)
        early_tail = tuple(
            heading for heading in optional_tail
            if heading in positions and positions[heading] < last_required
        )
    return missing, out_of_order, early_tail


def check_heading_layout(
    headings: Sequence[str],
    *,
    container_headings: Sequence[str],
    direct_heading_patterns: Sequence[str],
    preamble_headings: Sequence[str] = (),
) -> tuple[str, ...]:
    """Return issue codes for missing content, extra containers, and late preambles."""
    containers = [index for index, heading in enumerate(headings) if heading in container_headings]
    direct = [
        index for index, heading in enumerate(headings)
        if any(re.match(pattern, heading) for pattern in direct_heading_patterns)
    ]
    content = containers + direct

    issues: list[str] = []
    if not content:
        issues.append("missing_content")
    if len(containers) > 1:
        issues.append("multiple_containers")
    if content:
        first_content = min(content)
        if any(heading in preamble_headings for heading in headings[first_content + 1:]):
            issues.append("late_preamble")
    return tuple(issues)
