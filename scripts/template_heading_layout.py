"""Check an ordered list of Markdown headings against caller-supplied rules."""
from __future__ import annotations

import re
from collections.abc import Sequence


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
