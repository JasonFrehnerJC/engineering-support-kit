"""Render prepared Markdown as Confluence storage XHTML without network access."""
from __future__ import annotations

import html
import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from html.entities import name2codepoint
from xml.etree import ElementTree

FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
OMIT_START_RE = re.compile(
    r'^\s*<!--\s*confluence:omit:start(?:\s+reason="([^"]*)")?\s*-->\s*$'
)
OMIT_END_RE = re.compile(r"^\s*<!--\s*confluence:omit:end\s*-->\s*$")
MIRO_LINK_RE = re.compile(
    # The link text may not cross its own </a>, so only a paragraph holding the
    # board link alone (plus an optional trailing period) becomes an embed.
    r'<p><a href="(https://miro\.com/app/board/([^/?"]+)[^"]*)">((?:(?!</a>).)*)</a>\.?\s*</p>',
    flags=re.DOTALL,
)
LIST_CONTEXT_RE = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")

# Directive names are case-insensitive. "mire" is an accepted alias for "miro"
# (a common typo that consumers rely on). For Miro, focusMode only affects an
# existing Miro macro preserved from existing_storage; new boards render as
# Confluence embed cards, which take no embed mode, so focusMode is validated
# there but not added to the URL.
DIRECTIVE_RE = re.compile(
    r"^\s*<!--\s*confluence:(TOC|miro|mire|table)\s*:\s*(.*?)\s*-->\s*$",
    flags=re.IGNORECASE,
)
DIRECTIVE_ATTRIBUTE_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9]*)\s*(?:=|:)\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s]+))"
)
INLINE_COMMENT_RE = re.compile(
    r"^\s*<!--\s*confluence:inline-comment\s*:\s*(.*?)\s*-->\s*$",
    flags=re.IGNORECASE,
)
INLINE_COMMENT_MARKER_RE = re.compile(
    r'<ac:inline-comment-marker\b[^>]*\bac:ref="([^"]+)"[^>]*>(.*?)</ac:inline-comment-marker>',
    flags=re.DOTALL,
)

# Private-use characters keep these placeholders out of every later regex pass;
# render_storage rejects source text that already contains them.
CODE_PLACEHOLDER_OPEN = "\ue000code:"
CODE_PLACEHOLDER_CLOSE = "\ue001"


# HTML elements that may legitimately appear as raw tags in Markdown source.
# Any other tag-like text (`List<Node>`, `<placeholder>`) is prose, not markup.
KNOWN_HTML_ELEMENTS = frozenset(
    "a abbr address article aside b bdi bdo blockquote br caption cite code col colgroup dd del details "
    "dfn div dl dt em fieldset figcaption figure footer h1 h2 h3 h4 h5 h6 header hr i iframe img ins kbd "
    "li main mark nav ol p pre q rp rt ruby s samp section small span strong sub summary sup table tbody "
    "td tfoot th thead time tr u ul var wbr".split()
)
TAG_LIKE_RE = re.compile(r"<(/?)([A-Za-z][\w:.-]*)(?=[\s/>=])")


def _escape_unknown_tags(body: str) -> str:
    """Escape ``<`` in tag-like text that names no HTML or Confluence element.

    Markdown passes such text through as raw HTML, where it is never closed and
    makes the storage XML invalid. Runs on rendered HTML, so code spans (already
    entity-escaped) and parked code blocks are never touched.
    """

    def escape(match: re.Match[str]) -> str:
        name = match.group(2)
        if name.lower() in KNOWN_HTML_ELEMENTS or name.lower().startswith(("ac:", "ri:")):
            return match.group(0)
        return "&lt;" + match.group(0)[1:]

    return TAG_LIKE_RE.sub(escape, body)


class ConversionError(RuntimeError):
    pass


@dataclass(frozen=True)
class TaskTableSpec:
    """A host-defined task table: which headers mark it and how to lay it out.

    The renderer has no built-in task table. Hosts that keep task tables pass a
    spec to ``render_storage``; only tables whose leading headers equal
    ``headers`` are treated as task tables. Existing assignees are carried over
    by matching the ``key_column`` cell (for example a task number), never by
    row position.
    """

    headers: tuple[str, ...]
    assignee_column: int
    key_column: int = 0
    width: int | None = None
    columns: tuple[int, ...] | None = None
    layout: str = "center"

    def __post_init__(self) -> None:
        if not self.headers:
            raise ConversionError("TaskTableSpec.headers must not be empty.")
        for name in ("assignee_column", "key_column"):
            index = getattr(self, name)
            if not 0 <= index < len(self.headers):
                raise ConversionError(f"TaskTableSpec.{name} must index into headers.")
        if self.columns is not None and sum(self.columns) != 100:
            raise ConversionError("TaskTableSpec.columns must total 100.")

    def matches(self, headers: list[str]) -> bool:
        return tuple(headers[: len(self.headers)]) == self.headers


@dataclass(frozen=True)
class OmitResult:
    """Markdown with omit regions removed, plus how many and why."""

    markdown: str
    regions: int
    reasons: tuple[str, ...]


def strip_omit_regions(source: str) -> OmitResult:
    """Remove `confluence:omit:start` ... `confluence:omit:end` regions.

    Regions hold repository-only content, such as the editable Mermaid source
    behind a Miro board, that must not be published. Markers inside fenced code
    are ignored. Nested, unmatched, or unclosed markers raise ConversionError.
    """
    output: list[str] = []
    reasons: list[str] = []
    active_reason: str | None = None
    active_line: int | None = None
    fence_marker: str | None = None

    for line_number, line in enumerate(source.splitlines(keepends=True), start=1):
        fence_match = FENCE_RE.match(line)
        if active_reason is None and fence_match:
            marker = fence_match.group(1)
            if fence_marker is None:
                fence_marker = marker
            elif marker[0] == fence_marker[0] and len(marker) >= len(fence_marker):
                fence_marker = None
            output.append(line)
            continue
        if fence_marker is not None:
            output.append(line)
            continue

        start_match = OMIT_START_RE.match(line)
        if start_match:
            if active_reason is not None:
                raise ConversionError(
                    f"Nested confluence omit marker at line {line_number}; "
                    f"region started at line {active_line}."
                )
            active_reason = start_match.group(1) or "unspecified"
            active_line = line_number
            continue
        if OMIT_END_RE.match(line):
            if active_reason is None:
                raise ConversionError(f"Unmatched confluence omit end marker at line {line_number}.")
            reasons.append(active_reason)
            active_reason = None
            active_line = None
            continue
        if active_reason is None:
            output.append(line)

    if active_reason is not None:
        raise ConversionError(
            f"Unclosed confluence omit region started at line {active_line} "
            f'(reason: "{active_reason}").'
        )
    return OmitResult("".join(output), len(reasons), tuple(reasons))


@dataclass(frozen=True)
class InlineComment:
    ref: str
    target: str
    occurrence: int | None = None


def _markdown_module():
    try:
        import markdown  # type: ignore
    except ImportError as error:
        raise ConversionError(
            "Python package 'Markdown' is required. Install it in an isolated environment "
            "with: python3 -m pip install Markdown==3.8.2"
        ) from error
    return markdown


def _code_macro(match: re.Match[str]) -> str:
    language = match.group(1) or "text"
    code = html.unescape(match.group(2)).replace("]]>", "]]]]><![CDATA[>")
    return (
        '<ac:structured-macro ac:name="code">'
        f'<ac:parameter ac:name="language">{html.escape(language)}</ac:parameter>'
        f'<ac:plain-text-body><![CDATA[{code}]]></ac:plain-text-body>'
        "</ac:structured-macro>"
    )


def _expand_macro(match: re.Match[str]) -> str:
    title = re.sub(r"<[^>]+>", "", match.group(1)).strip()
    content = match.group(2).strip()
    return (
        '<ac:structured-macro ac:name="expand">'
        f'<ac:parameter ac:name="title">{html.escape(title)}</ac:parameter>'
        f'<ac:rich-text-body>{content}</ac:rich-text-body>'
        "</ac:structured-macro>"
    )


def _callout_macro(label: str, content: str) -> str:
    label = label.upper()
    macro_name = {
        "INFO": "info",
        "NOTE": "note",
        "WARNING": "note",
        "ERROR": "warning",
    }[label]
    return (
        f'<ac:structured-macro ac:name="{macro_name}" ac:schema-version="1">'
        f"<ac:rich-text-body><p>{content}</p></ac:rich-text-body>"
        "</ac:structured-macro>"
    )


def _callout_block(match: re.Match[str]) -> str:
    paragraphs = re.findall(r"<p>(.*?)</p>", match.group(1), flags=re.DOTALL)
    callouts: list[tuple[str, str]] = []
    for paragraph in paragraphs:
        callout_match = re.fullmatch(
            r"(INFO|NOTE|WARNING|ERROR):\s*(.*)",
            paragraph.strip(),
            flags=re.DOTALL | re.IGNORECASE,
        )
        if callout_match is None:
            return match.group(0)
        callouts.append((callout_match.group(1), callout_match.group(2).strip()))
    return "\n".join(_callout_macro(label, content) for label, content in callouts)


def _existing_miro_extensions(existing_storage: str | None) -> dict[str, str]:
    if not existing_storage:
        return {}
    extensions: dict[str, str] = {}
    for match in re.finditer(
        r"<ac:adf-extension\b.*?</ac:adf-extension>",
        existing_storage,
        flags=re.DOTALL,
    ):
        fragment = match.group(0)
        if "Miro for Confluence Cloud" not in fragment:
            continue
        board_match = re.search(
            r'key="guest-params".*?<ac:adf-parameter key="id">([^<]+)</ac:adf-parameter>',
            fragment,
            flags=re.DOTALL,
        )
        if board_match:
            extensions[html.unescape(board_match.group(1))] = fragment
    return extensions


def _directive_attributes(source: str) -> dict[str, str]:
    attributes: dict[str, str] = {}
    position = 0
    for match in DIRECTIVE_ATTRIBUTE_RE.finditer(source):
        if source[position : match.start()].strip():
            raise ConversionError(f"Invalid Confluence directive attributes: {source}")
        key = match.group(1).lower()
        value = next(value for value in match.groups()[1:] if value is not None)
        attributes[key] = value
        position = match.end()
    if source[position:].strip():
        raise ConversionError(f"Invalid Confluence directive attributes: {source}")
    return attributes


def _strip_inline_comment_directives(source: str) -> tuple[str, tuple[InlineComment, ...]]:
    output: list[str] = []
    comments: list[InlineComment] = []
    refs: set[str] = set()
    fence_marker: str | None = None
    for line_number, line in enumerate(source.splitlines(keepends=True), start=1):
        fence_match = FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence_marker is None:
                fence_marker = marker
            elif marker[0] == fence_marker[0] and len(marker) >= len(fence_marker):
                fence_marker = None
            output.append(line)
            continue
        if fence_marker is not None:
            output.append(line)
            continue
        directive = INLINE_COMMENT_RE.match(line)
        if directive is None:
            output.append(line)
            continue
        attributes = _directive_attributes(directive.group(1))
        unknown = set(attributes) - {"ref", "target", "occurrence"}
        if unknown:
            raise ConversionError(
                f"Unsupported inline-comment directive attributes at line {line_number}: "
                f"{', '.join(sorted(unknown))}"
            )
        ref = attributes.get("ref", "").strip()
        target = attributes.get("target", "").strip()
        if not ref or not target:
            raise ConversionError(
                f'Inline-comment directive at line {line_number} requires ref="..." and target="...".'
            )
        occurrence_value = attributes.get("occurrence")
        occurrence = None
        if occurrence_value is not None:
            if not re.fullmatch(r"[1-9][0-9]*", occurrence_value):
                raise ConversionError(
                    f"Inline-comment occurrence at line {line_number} must be a positive integer."
                )
            occurrence = int(occurrence_value)
        if ref in refs:
            raise ConversionError(f'Duplicate inline-comment ref "{ref}" at line {line_number}.')
        refs.add(ref)
        comments.append(InlineComment(ref, html.escape(target, quote=False), occurrence))
    return "".join(output), tuple(comments)


def _apply_inline_comments(
    body: str,
    directives: tuple[InlineComment, ...],
    existing_storage: str | None,
) -> str:
    comments = {comment.ref: comment for comment in directives}
    if existing_storage:
        for ref, target in INLINE_COMMENT_MARKER_RE.findall(existing_storage):
            comments.setdefault(ref, InlineComment(ref, target))

    for comment in comments.values():
        if f'ac:ref="{comment.ref}"' in body:
            continue
        count = body.count(comment.target)
        if comment.occurrence is None and count != 1:
            raise ConversionError(
                f'Inline-comment target for ref "{comment.ref}" must occur exactly once in '
                f"generated storage; found {count}."
            )
        if comment.occurrence is not None and count < comment.occurrence:
            raise ConversionError(
                f'Inline-comment target for ref "{comment.ref}" requested occurrence '
                f"{comment.occurrence}, but generated storage contains {count}."
            )
        marker = (
            f'<ac:inline-comment-marker ac:ref="{html.escape(comment.ref, quote=True)}">'
            f"{comment.target}</ac:inline-comment-marker>"
        )
        occurrence = comment.occurrence or 1
        start = -1
        for _ in range(occurrence):
            start = body.find(comment.target, start + 1)
        body = body[:start] + marker + body[start + len(comment.target) :]
    return body


def _toc_directive(attributes: dict[str, str]) -> str:
    unknown = set(attributes) - {"heading", "headings"}
    if unknown:
        raise ConversionError(f"Unsupported TOC directive attributes: {', '.join(sorted(unknown))}")
    heading_range = attributes.get("heading", attributes.get("headings", "1,6"))
    match = re.fullmatch(r"([1-6]),([1-6])", heading_range)
    if match is None:
        raise ConversionError("TOC heading range must use heading=<min>,<max> with levels 1 through 6.")
    minimum, maximum = (int(value) for value in match.groups())
    if minimum > maximum:
        raise ConversionError("TOC minimum heading level cannot exceed its maximum heading level.")
    return (
        '<ac:structured-macro ac:name="toc" ac:schema-version="1" data-layout="default">'
        '<ac:parameter ac:name="style">none</ac:parameter>'
        f'<ac:parameter ac:name="minLevel">{minimum}</ac:parameter>'
        f'<ac:parameter ac:name="maxLevel">{maximum}</ac:parameter>'
        "</ac:structured-macro>"
    )


def _configure_miro_url(
    url: str, *, view: str, focus_widget: str | None, focus_mode: bool
) -> str:
    parts = urlsplit(html.unescape(url))
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key not in {"focusWidget", "embedMode"}
    ]
    if view == "diagram" and focus_widget:
        query.append(("focusWidget", focus_widget))
    if focus_mode:
        query.append(("embedMode", "view_only_without_ui"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _configure_miro_macro(
    fragment: str, *, view: str, focus_widget: str | None, focus_mode: bool
) -> str:
    def replace_url_parameter(match: re.Match[str]) -> str:
        configured = _configure_miro_url(
            match.group(2), view=view, focus_widget=focus_widget, focus_mode=focus_mode
        )
        return match.group(1) + html.escape(configured, quote=True) + match.group(3)

    for key in ("view-link", "access-link"):
        fragment = re.sub(
            rf'(<ac:adf-parameter key="{key}">)(.*?)(</ac:adf-parameter>)',
            replace_url_parameter,
            fragment,
            flags=re.DOTALL,
        )

    def replace_embed_html(match: re.Match[str]) -> str:
        iframe = html.unescape(match.group(2))

        def replace_src(src_match: re.Match[str]) -> str:
            configured = _configure_miro_url(
                src_match.group(2),
                view=view,
                focus_widget=focus_widget,
                focus_mode=focus_mode,
            )
            return src_match.group(1) + configured + src_match.group(3)

        iframe = re.sub(r'(\bsrc=")([^"]+)(")', replace_src, iframe)
        return match.group(1) + html.escape(iframe, quote=True) + match.group(3)

    return re.sub(
        r'(<ac:adf-parameter key="embed-html">)(.*?)(</ac:adf-parameter>)',
        replace_embed_html,
        fragment,
        flags=re.DOTALL,
    )


MIRO_EMBED_ANCHOR_RE = re.compile(
    r'<a\b[^>]*\bhref="https://miro\.com/app/board/([^/?"]+)[^"]*"[^>]*\bdata-card-appearance="embed"[^>]*>'
)


def _miro_embed_anchor(url: str, board_id: str, existing_storage: str | None) -> str:
    """Emit the editor's embed-card anchor, which renders as a board after publishing.

    Confluence accepts ``<ac:link ac:card-appearance="embed"><ri:url/></ac:link>``
    through the API, but a published page shows it as a link rather than an
    embedded board. Layout and width come from an existing embed of the same
    board when one exists.
    """
    layout, width = "center", "100.00"
    for match in MIRO_EMBED_ANCHOR_RE.finditer(existing_storage or ""):
        if html.unescape(match.group(1)) != board_id:
            continue
        tag = match.group(0)
        layout_match = re.search(r'\bdata-layout="([^"]+)"', tag)
        width_match = re.search(r'\bdata-width="([^"]+)"', tag)
        layout = layout_match.group(1) if layout_match else layout
        width = width_match.group(1) if width_match else width
        break
    escaped = html.escape(url, quote=True)
    return (
        f'<a href="{escaped}" data-layout="{html.escape(layout, quote=True)}" '
        f'data-width="{html.escape(width, quote=True)}" data-card-appearance="embed">'
        f"{escaped}</a>"
    )


def _miro_directive(attributes: dict[str, str], existing_storage: str | None) -> str:
    # The sync fingerprint is repository metadata. Only the widget settings render.
    unknown = set(attributes) - {"boardid", "view", "focuswidget", "focusmode", "sourcesha256"}
    if unknown:
        raise ConversionError(f"Unsupported Miro directive attributes: {', '.join(sorted(unknown))}")
    board_id = attributes.get("boardid", "").strip()
    if not board_id:
        raise ConversionError('Miro directive requires a non-empty boardId="..." attribute.')
    view = attributes.get("view", "board").lower()
    if view not in {"board", "diagram"}:
        raise ConversionError('Miro directive view must be "board" or "diagram".')
    focus_widget = attributes.get("focuswidget", "").strip() or None
    focus_mode_value = attributes.get("focusmode", "false").lower()
    if focus_mode_value not in {"true", "false"}:
        raise ConversionError("Miro directive focusMode must be true or false.")
    focus_mode = focus_mode_value == "true"
    if view == "diagram" and focus_widget is None:
        raise ConversionError('Miro directive view="diagram" requires focusWidget="...".')
    if view == "board" and focus_widget is not None:
        raise ConversionError('Miro directive focusWidget is only valid with view="diagram".')
    if focus_mode and focus_widget is None:
        raise ConversionError("Miro directive focusMode=true requires a diagram focusWidget.")

    preserved = _existing_miro_extensions(existing_storage).get(board_id)
    if preserved:
        return _configure_miro_macro(
            preserved,
            view=view,
            focus_widget=focus_widget,
            focus_mode=focus_mode,
        )
    url = f"https://miro.com/app/board/{board_id}/"
    url = _configure_miro_url(
        url, view=view, focus_widget=focus_widget, focus_mode=False
    )
    return (
        _miro_embed_anchor(url, board_id, existing_storage)
    )


def _table_directive(attributes: dict[str, str]) -> dict[str, object]:
    unknown = set(attributes) - {
        "kind", "layout", "width", "columns", "preserveassignees"
    }
    if unknown:
        raise ConversionError(
            f"Unsupported table directive attributes: {', '.join(sorted(unknown))}"
        )
    kind = attributes.get("kind", "general").lower()
    if kind not in {"general", "tasks"}:
        raise ConversionError('Table directive kind must be "general" or "tasks".')
    layout = attributes.get("layout", "center").lower()
    if layout not in {"default", "center", "wide", "full-width"}:
        raise ConversionError(
            'Table directive layout must be "default", "center", "wide", or "full-width".'
        )

    width_value = attributes.get("width")
    width = None
    if width_value is not None:
        if not re.fullmatch(r"[1-9][0-9]*", width_value):
            raise ConversionError("Table directive width must be a positive integer.")
        width = int(width_value)

    columns_value = attributes.get("columns")
    columns = None
    if columns_value is not None:
        if not re.fullmatch(r"[1-9][0-9]*(?:,[1-9][0-9]*)*", columns_value):
            raise ConversionError(
                "Table directive columns must be comma-separated positive integers."
            )
        columns = tuple(int(value) for value in columns_value.split(","))
        if sum(columns) != 100:
            raise ConversionError("Table directive column widths must total 100.")

    preserve_value = attributes.get("preserveassignees", "true").lower()
    if preserve_value not in {"true", "false"}:
        raise ConversionError("Table directive preserveAssignees must be true or false.")
    if kind != "tasks" and "preserveassignees" in attributes:
        raise ConversionError(
            "Table directive preserveAssignees is only valid with kind=tasks."
        )
    return {
        "kind": kind,
        "layout": layout,
        "width": width,
        "columns": columns,
        "preserve_assignees": preserve_value == "true",
    }


def _markdown_lines(source: str) -> Iterator[tuple[str, bool]]:
    """Yield source lines with whether a Confluence directive may appear on them."""
    fence_marker: str | None = None
    for line in source.splitlines(keepends=True):
        fence_match = FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence_marker is None:
                fence_marker = marker
            elif marker[0] == fence_marker[0] and len(marker) >= len(fence_marker):
                fence_marker = None
        yield line, fence_match is None and fence_marker is None


def _replace_confluence_directives(
    source: str, existing_storage: str | None
) -> tuple[str, dict[str, str], dict[str, dict[str, object]]]:
    output: list[str] = []
    replacements: dict[str, str] = {}
    table_directives: dict[str, dict[str, object]] = {}
    for line, outside_fence in _markdown_lines(source):
        directive = DIRECTIVE_RE.match(line) if outside_fence else None
        if directive is None:
            output.append(line)
            continue

        name = directive.group(1).lower()
        attributes = _directive_attributes(directive.group(2))
        placeholder = f"CONFLUENCE_DIRECTIVE_{len(replacements):04d}"
        if name == "table":
            table_directives[placeholder] = _table_directive(attributes)
            replacements[placeholder] = ""
        else:
            replacements[placeholder] = (
                _toc_directive(attributes)
                if name == "toc"
                else _miro_directive(attributes, existing_storage)
            )
        # Keep the directive's indentation when it continues a list item, so it
        # stays in that item instead of ending the list. Elsewhere, indentation
        # would turn the placeholder into an indented code block.
        previous = next((value for value in reversed(output) if value.strip()), "")
        in_list = bool(LIST_CONTEXT_RE.match(previous)) or previous[:1] in {" ", "\t"}
        indent = line[: len(line) - len(line.lstrip())] if in_list else ""
        output.append(indent + placeholder + "\n")

    return "".join(output), replacements, table_directives


def _embed_miro_links(body: str, existing_storage: str | None) -> str:
    existing = _existing_miro_extensions(existing_storage)

    def replace(match: re.Match[str]) -> str:
        url, board_id = html.unescape(match.group(1)), html.unescape(match.group(2))
        preserved = existing.get(board_id)
        if preserved:
            return preserved
        return _miro_embed_anchor(url, board_id, existing_storage)

    return MIRO_LINK_RE.sub(replace, body)


def _cell_text(value: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", value)).strip()


def _task_table_assignees(
    existing_storage: str | None, spec: TaskTableSpec | None
) -> list[dict[str, str]]:
    """Return, per existing task table, the assignee cell keyed by the key cell."""
    if not existing_storage or spec is None:
        return []
    needed = max(spec.assignee_column, spec.key_column) + 1
    result: list[dict[str, str]] = []
    for table_match in re.finditer(r"<table\b.*?</table>", existing_storage, flags=re.DOTALL):
        table = table_match.group(0)
        headers = [
            _cell_text(value)
            for value in re.findall(r"<th\b[^>]*>(.*?)</th>", table, flags=re.DOTALL)
        ]
        if not spec.matches(headers):
            continue
        assignees: dict[str, str] = {}
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, flags=re.DOTALL)[1:]:
            cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, flags=re.DOTALL)
            if len(cells) < needed:
                continue
            key = _cell_text(cells[spec.key_column])
            if key:
                assignees.setdefault(key, cells[spec.assignee_column])
        result.append(assignees)
    return result


def _format_tables(
    body: str,
    existing_storage: str | None,
    table_directives: dict[str, dict[str, object]],
    default_assignee_account_id: str | None = None,
    replace_task_assignees: bool = False,
    task_table: TaskTableSpec | None = None,
) -> str:
    if replace_task_assignees and not (
        default_assignee_account_id and default_assignee_account_id.strip()
    ):
        raise ConversionError(
            "replace_task_assignees requires a non-empty default_assignee_account_id."
        )
    preserved_assignees = _task_table_assignees(existing_storage, task_table)
    default_assignee = (
        "<p><ac:link><ri:user ri:account-id=\"{}\" /></ac:link></p>".format(
            html.escape(default_assignee_account_id.strip(), quote=True)
        )
        if default_assignee_account_id and default_assignee_account_id.strip()
        else ""
    )
    table_index = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal table_index
        placeholder = match.group(1)
        table_body = match.group(2)
        headers = [
            re.sub(r"<[^>]+>", "", value).strip()
            for value in re.findall(r"<th\b[^>]*>(.*?)</th>", table_body, flags=re.DOTALL)
        ]
        is_task_table = task_table is not None and task_table.matches(headers)
        assignees: dict[str, str] = {}
        if is_task_table:
            assignees = (
                preserved_assignees[table_index]
                if table_index < len(preserved_assignees)
                else {}
            )
            table_index += 1

        directive = table_directives.get(placeholder) if placeholder else None
        if directive is None and not is_task_table:
            return match.group(0)
        if directive is not None and directive["kind"] == "tasks" and not is_task_table:
            if task_table is None:
                raise ConversionError(
                    "Table directive kind=tasks requires the host to pass a task_table spec."
                )
            raise ConversionError(
                "Table directive kind=tasks requires headers: " + ", ".join(task_table.headers) + "."
            )

        if directive is None:
            settings = {
                "kind": "tasks",
                "layout": task_table.layout,
                "width": task_table.width,
                "columns": task_table.columns,
                "preserve_assignees": True,
            }
        else:
            settings = dict(directive)
            if settings["kind"] == "tasks":
                if settings["width"] is None:
                    settings["width"] = task_table.width
                if settings["columns"] is None:
                    settings["columns"] = task_table.columns
        needed = (
            max(task_table.assignee_column, task_table.key_column) + 1 if task_table else 0
        )

        def populate_assignee(row_match: re.Match[str]) -> str:
            row = row_match.group(0)
            cells = list(re.finditer(r"(<td\b[^>]*>)(.*?)(</td>)", row, flags=re.DOTALL))
            if len(cells) < needed:
                return row
            current = cells[task_table.assignee_column]
            current_text = _cell_text(current.group(2))
            preserved = assignees.get(_cell_text(cells[task_table.key_column].group(2)), "")
            if replace_task_assignees and default_assignee:
                return row[: current.start(2)] + default_assignee + row[current.end(2) :]
            if current_text:
                return row
            replacement = preserved if preserved.strip() else default_assignee
            if not replacement:
                return row
            return row[: current.start(2)] + replacement + row[current.end(2) :]

        if settings["kind"] == "tasks" and (
            settings["preserve_assignees"] or default_assignee
        ):
            table_body = re.sub(
                r"<tr\b[^>]*>.*?<td\b.*?</tr>",
                populate_assignee,
                table_body,
                flags=re.DOTALL,
            )

        columns = settings["columns"]
        if columns is not None and len(columns) != len(headers):
            raise ConversionError(
                f"Table directive provides {len(columns)} column widths for a "
                f"{len(headers)}-column table."
            )
        colgroup = ""
        if columns is not None:
            colgroup = "<colgroup>" + "".join(
                f'<col style="width: {value}%;" />' for value in columns
            ) + "</colgroup>"

        attributes = f' data-layout="{settings["layout"]}"'
        if settings["width"] is not None:
            attributes = f' data-table-width="{settings["width"]}"' + attributes
        return f"<table{attributes}>" + colgroup + table_body + "</table>"

    placeholder_names = "|".join(re.escape(value) for value in table_directives)
    prefix = rf"(?:<p>({placeholder_names})</p>\s*)?" if placeholder_names else "()"
    result = re.sub(
        prefix + r"<table>(.*?)</table>", replace, body, flags=re.DOTALL
    )
    for placeholder in table_directives:
        if f"<p>{placeholder}</p>" in result:
            raise ConversionError(
                "Table directive must be immediately followed by a Markdown table."
            )
    return result


def _convert_contents_to_toc_macro(body: str) -> str:
    pattern = re.compile(
        r'(<h2>Contents</h2>)\s*<ul>\s*((?:<li><a href="#[^"]+">.*?</a></li>\s*)+)</ul>',
        flags=re.DOTALL,
    )

    def replace(match: re.Match[str]) -> str:
        return (
            '<ac:structured-macro ac:name="toc" ac:schema-version="1" data-layout="default">'
            + '<ac:parameter ac:name="style">none</ac:parameter>'
            + "</ac:structured-macro>"
        )

    return pattern.sub(replace, body, count=1)


def render_storage(
    filtered: str,
    *,
    strip_leading_h1: bool = True,
    existing_storage: str | None = None,
    default_assignee_account_id: str | None = None,
    replace_task_assignees: bool = False,
    promote_headings: bool = False,
    task_table: TaskTableSpec | None = None,
) -> str:
    """Render Markdown after the caller has removed host workflow metadata.

    Pass ``task_table`` to enable task-table layout and assignee carry-over.
    """
    if CODE_PLACEHOLDER_OPEN in filtered or CODE_PLACEHOLDER_CLOSE in filtered:
        raise ConversionError("Source contains reserved private-use characters U+E000/U+E001.")
    filtered = strip_omit_regions(filtered).markdown
    filtered, inline_comments = _strip_inline_comment_directives(filtered)
    filtered, directive_replacements, table_directives = _replace_confluence_directives(
        filtered, existing_storage
    )
    if strip_leading_h1:
        filtered = re.sub(r"\A# [^\n]+\n+", "", filtered, count=1)

    markdown = _markdown_module()
    body = markdown.markdown(
        filtered,
        extensions=["tables", "fenced_code", "sane_lists", "md_in_html"],
        output_format="xhtml",
    )
    # Later passes rewrite HTML by regex. Park finished code macros behind
    # placeholders so those passes never see (or edit) code block contents.
    code_blocks: list[str] = []

    def park_code(match: re.Match[str]) -> str:
        code_blocks.append(_code_macro(match))
        return f"{CODE_PLACEHOLDER_OPEN}{len(code_blocks) - 1}{CODE_PLACEHOLDER_CLOSE}"

    body = re.sub(
        r'<pre><code(?: class="language-([^"]+)")?>(.*?)</code></pre>',
        park_code,
        body,
        flags=re.DOTALL,
    )
    body = _escape_unknown_tags(body)
    body = re.sub(
        r"<details>\s*<summary>(.*?)</summary>\s*(.*?)\s*</details>",
        _expand_macro,
        body,
        flags=re.DOTALL,
    )
    body = re.sub(
        r"<blockquote>\s*(.*?)\s*</blockquote>",
        _callout_block,
        body,
        flags=re.DOTALL,
    )
    body = _embed_miro_links(body, existing_storage)
    body = _format_tables(
        body,
        existing_storage,
        table_directives,
        default_assignee_account_id,
        replace_task_assignees,
        task_table,
    )
    body = _convert_contents_to_toc_macro(body)
    for placeholder, replacement in directive_replacements.items():
        body = body.replace(f"<p>{placeholder}</p>", replacement)
        # In a tight list item the placeholder is bare text after the item text.
        body = re.sub(rf"\s*\b{placeholder}\b", replacement, body)
    body = _apply_inline_comments(body, inline_comments, existing_storage)
    if promote_headings:
        body = re.sub(
            r"<(\/?)h([2-6])>",
            lambda match: f"<{match.group(1)}h{int(match.group(2)) - 1}>",
            body,
        )
    # Raw HTML void tags pass through Markdown unchanged (the export converter
    # writes <br> in table cells); storage format needs them self-closed.
    body = re.sub(r"<(br|hr)\b([^<>]*?)\s*/?>", r"<\1\2 />", body)
    body = re.sub(
        rf"{CODE_PLACEHOLDER_OPEN}(\d+){CODE_PLACEHOLDER_CLOSE}",
        lambda match: code_blocks[int(match.group(1))],
        body,
    )
    body = body.strip() + "\n"
    validate_storage(body)
    return body


XML_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}


def validate_storage(body: str) -> None:
    # Confluence storage accepts HTML named entities such as &nbsp;, which a
    # bare XML parser rejects as undefined. Check them as numeric references.
    def numeric(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in XML_ENTITIES or name not in name2codepoint:
            return match.group(0)
        return f"&#{name2codepoint[name]};"

    checked = re.sub(r"&([A-Za-z][A-Za-z0-9]*);", numeric, body)
    try:
        ElementTree.fromstring(
            '<root xmlns:ac="urn:ac" xmlns:ri="urn:ri">' + checked + "</root>"
        )
    except ElementTree.ParseError as error:
        raise ConversionError(f"Generated Confluence storage is not valid XML: {error}") from error
