#!/usr/bin/env python3
"""Governance policy engine: evaluate one tool call against a project-owned policy.

The policy file (see ``policy.example.json`` for the format) belongs to the
consuming project and is its authority matrix in machine-readable form. This
engine returns ``deny``, ``ask``, or no decision, as a stricter backstop used by
client hook adapters. It never reads a default policy: callers name one.

The engine never returns ``allow``: with no matching rule it stays silent so the
client's own permission prompts and settings rules keep working.

CLI:
  governance_policy.py --check
      Validate the policy file and print a summary.
  governance_policy.py --evaluate [--repo-root DIR] [--seen-file FILE] [--state-dir DIR]
      Read one hook-shaped event ({"tool_name", "tool_input", "cwd", "session_id"})
      on stdin and print the decision as JSON. The A11 seen list comes from
      --seen-file, or else from the event session's list in the state dir.
      Exit 2 if the event cannot be evaluated.
  governance_policy.py --record-seen [--state-dir DIR]
      Read one PostToolUse event on stdin and add the files it read or wrote
      to the session's seen list. Always exits 0.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

POLICY_ENV = "SUPPORT_KIT_GOVERNANCE_POLICY"

DECISIONS = ("deny", "ask")
MATCH_KINDS = {
    "read_path": {"path_set", "except_set"},
    "write_path": {"path_set", "except_set", "allow_paired_move", "include_shell_writers"},
    "whole_file_write": {"path_set", "include_shell_writers"},
    "whole_file_overwrite": {"requires_seen_list", "new_files"},
    "shell": {"any"},
    "tool": {"names", "unless_input", "or_input"},
    "mcp_verb": {"servers", "verbs"},
    "any": {"any"},
    "not_allowlisted": set(),
}
SHELL_CLAUSE_KEYS = {
    "program", "subcommand", "subcommand_prefix", "has_flag", "has_flag_char", "lacks_flag",
    "args_prefix", "args_prefix_any", "contains_arg_regex", "flag_value", "any_of",
    "non_loopback_url", "outside_venv", "any_operand_outside_repo", "output_redirect",
}
SEPARATORS = {";", "&&", "||", "|", "&", "|&", ";;", "(", ")"}
REDIRECT_OPS = {">", ">>", ">|", "&>", "&>>", "<", "<<", "<<<", "<<-", ">&", "<&", "<>"}
OUTPUT_OPS = {">", ">>", ">|", "&>", "&>>", "<>"}
WHOLE_OUTPUT_OPS = {">", ">|", "&>"}
SHELL_KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "time"}
NOISE_PROGRAMS = {"fi", "done", "esac", "for", "case", "in", "function"}
WHOLE_FILE_SHELL_WRITERS = {"cp", "mv", "install", "rsync", "dd", "truncate"}
TEMP_ROOTS = ("/dev/", "/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/")
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]", "0.0.0.0"}
MAX_DEPTH = 5
DEFAULT_STATE_DIR = os.path.join(os.path.expanduser("~"), ".engineering-governance")
SEEN_CAP = 500
SEEN_MAX_AGE_S = 7 * 24 * 3600


class PolicyError(Exception):
    """The policy file is malformed or uses an unknown match key."""


class UnparsedShell(Exception):
    """A shell command could not be parsed with confidence."""


@dataclass
class Decision:
    decision: Optional[str]
    rule_id: Optional[str] = None
    matrix_action: Optional[str] = None
    reason: Optional[str] = None

    def to_json(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "rule_id": self.rule_id,
            "matrix_action": self.matrix_action,
            "reason": self.reason,
        }


@dataclass
class Context:
    repo_root: str
    home: str = field(default_factory=lambda: os.path.expanduser("~"))
    seen: frozenset[str] = frozenset()
    env: dict[str, str] = field(default_factory=lambda: dict(os.environ))
    dirty_status: Optional[Callable[[str], str]] = None


@dataclass
class ShellCommand:
    words: list[str]
    cwd: str
    out_redirects: list[tuple[str, str]] = field(default_factory=list)
    in_redirects: list[str] = field(default_factory=list)
    heredoc: bool = False

    @property
    def program(self) -> str:
        return os.path.basename(self.words[0]) if self.words else ""

    @property
    def args(self) -> list[str]:
        return self.words[1:]


@dataclass
class PathRef:
    abs: str
    rel: Optional[str]
    whole: bool = False
    paired_move: bool = False
    raw: str = ""


# ---------------------------------------------------------------------------
# Policy loading and validation
# ---------------------------------------------------------------------------


def load_policy(path: Path) -> dict[str, Any]:
    try:
        policy = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PolicyError(f"cannot read policy {path}: {exc}") from exc
    validate_policy(policy)
    return policy


def _validate_shell_clause(rule_id: str, clause: dict[str, Any], allow_kind: bool) -> None:
    keys = set(clause) - ({"kind"} if allow_kind else set())
    unknown = keys - SHELL_CLAUSE_KEYS
    if unknown:
        raise PolicyError(f"{rule_id}: unknown shell match key(s) {sorted(unknown)}")
    for sub in clause.get("any_of", []):
        _validate_shell_clause(rule_id, sub, allow_kind=False)
    for key in ("contains_arg_regex",):
        if key in clause:
            re.compile(clause[key])
    for regex in clause.get("flag_value", {}).values():
        re.compile(regex)


def _validate_match(rule_id: str, match: dict[str, Any], policy: dict[str, Any]) -> None:
    kind = match.get("kind")
    if kind not in MATCH_KINDS:
        raise PolicyError(f"{rule_id}: unknown match kind {kind!r}")
    keys = set(match) - {"kind"}
    if kind == "shell" and "any" not in match:
        _validate_shell_clause(rule_id, match, allow_kind=True)
        return
    unknown = keys - MATCH_KINDS[kind]
    if unknown:
        raise PolicyError(f"{rule_id}: unknown {kind} match key(s) {sorted(unknown)}")
    if kind == "shell":
        for clause in match["any"]:
            _validate_shell_clause(rule_id, clause, allow_kind=False)
    elif kind == "any":
        for sub in match["any"]:
            if sub.get("kind") == "shell":
                _validate_shell_clause(rule_id, sub, allow_kind=True)
            else:
                _validate_match(rule_id, sub, policy)
    for key in ("path_set", "except_set"):
        if key in match and match[key] not in policy["path_sets"]:
            raise PolicyError(f"{rule_id}: unknown {key} {match[key]!r}")
    if kind == "mcp_verb" and match.get("verbs") not in policy["mcp"]:
        raise PolicyError(f"{rule_id}: unknown verb list {match.get('verbs')!r}")


ASK_ENFORCEMENT_MODES = ("prompt", "log")


def ask_enforcement(policy: dict[str, Any]) -> str:
    """How clients enforce ask-class rules: 'prompt' (approval prompt) or 'log' (run and record).

    SUPPORT_KIT_GOVERNANCE_ASK_ENFORCEMENT overrides the policy value, for tests."""
    return os.environ.get("SUPPORT_KIT_GOVERNANCE_ASK_ENFORCEMENT") or policy.get("ask_enforcement", "prompt")


def validate_policy(policy: dict[str, Any]) -> None:
    if policy.get("ask_enforcement", "prompt") not in ASK_ENFORCEMENT_MODES:
        raise PolicyError(f"ask_enforcement must be one of {ASK_ENFORCEMENT_MODES}")
    retention = policy.get("audit_retention_days", DEFAULT_AUDIT_RETENTION_DAYS)
    if not isinstance(retention, int) or isinstance(retention, bool) or retention < 1:
        raise PolicyError("audit_retention_days must be a whole number of days, at least 1")
    for key in ("rules", "path_sets", "shell", "readers", "writers", "mcp", "allowlist"):
        if key not in policy:
            raise PolicyError(f"policy is missing {key!r}")
    seen_ids: set[str] = set()
    for rule in policy["rules"]:
        rule_id = rule.get("id")
        if not rule_id or rule_id in seen_ids:
            raise PolicyError(f"rule id missing or duplicated: {rule_id!r}")
        seen_ids.add(rule_id)
        if rule.get("decision") not in DECISIONS:
            raise PolicyError(f"{rule_id}: decision must be one of {DECISIONS}")
        if not rule.get("reason"):
            raise PolicyError(f"{rule_id}: missing reason")
        _validate_match(rule_id, rule.get("match") or {}, policy)


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def _glob_regex(pattern: str) -> re.Pattern[str]:
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def path_matches(pattern: str, ref: PathRef, home: str) -> bool:
    if pattern.startswith("~/"):
        return bool(_glob_regex(home.rstrip("/") + pattern[1:]).fullmatch(ref.abs))
    regex = _glob_regex(pattern)
    if pattern.startswith("**/"):
        return bool((ref.rel is not None and regex.fullmatch(ref.rel)) or regex.fullmatch(ref.abs))
    return ref.rel is not None and bool(regex.fullmatch(ref.rel))


def in_path_set(ref: PathRef, patterns: Iterable[str], home: str) -> bool:
    return any(path_matches(p, ref, home) for p in patterns)


def make_ref(raw: str, cwd: str, ctx: Context, whole: bool = False) -> PathRef:
    text = raw.replace("${HOME}", ctx.home).replace("$HOME", ctx.home)
    if text == "~" or text.startswith("~/"):
        text = ctx.home + text[1:]
    absolute = os.path.normpath(text if os.path.isabs(text) else os.path.join(cwd, text))
    root = os.path.normpath(ctx.repo_root)
    rel = os.path.relpath(absolute, root) if (absolute == root or absolute.startswith(root + os.sep)) else None
    return PathRef(abs=absolute, rel=rel, whole=whole, raw=raw)


# ---------------------------------------------------------------------------
# Shell parsing
# ---------------------------------------------------------------------------


def _extract_substitutions(text: str) -> tuple[str, list[str]]:
    """Remove $(...) and backtick bodies (outside single quotes) and return them."""
    out: list[str] = []
    inner: list[str] = []
    i = 0
    in_single = in_double = False
    while i < len(text):
        ch = text[i]
        if ch == "\\" and not in_single and i + 1 < len(text):
            out.append(text[i:i + 2])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and text.startswith("$((", i):
            end = text.find("))", i + 3)
            if end < 0:
                raise UnparsedShell("unterminated arithmetic expansion")
            out.append("0")
            i = end + 2
            continue
        elif not in_single and text.startswith("$(", i):
            depth, j = 1, i + 2
            while j < len(text) and depth:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            if depth:
                raise UnparsedShell("unterminated command substitution")
            inner.append(text[i + 2:j - 1])
            out.append("__SUBST__")
            i = j
            continue
        elif not in_single and ch == "`":
            end = text.find("`", i + 1)
            if end < 0:
                raise UnparsedShell("unterminated backtick substitution")
            inner.append(text[i + 1:end])
            out.append("__SUBST__")
            i = end + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out), inner


_HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def _strip_heredocs(text: str) -> tuple[str, list[str]]:
    lines = text.split("\n")
    kept: list[str] = []
    bodies: list[str] = []
    pending: list[tuple[str, bool]] = []
    body: list[str] = []
    for line in lines:
        if pending:
            delim, dash = pending[0]
            if (line.lstrip("\t") if dash else line) == delim:
                bodies.append("\n".join(body))
                body = []
                pending.pop(0)
                continue
            body.append(line)
            continue
        kept.append(line)
        pending.extend((m.group(3), m.group(1) == "-") for m in _HEREDOC.finditer(line))
    if pending and body:
        bodies.append("\n".join(body))
    return "\n".join(kept), bodies


def _tokenize(text: str) -> list[str]:
    text = text.replace("\\\n", " ").replace("\n", " ; ")
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError as exc:
        raise UnparsedShell(str(exc)) from exc


def _split_commands(tokens: list[str], cwd: str) -> list[ShellCommand]:
    commands: list[ShellCommand] = []
    current = ShellCommand(words=[], cwd=cwd)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in SEPARATORS:
            if current.words or current.out_redirects or current.in_redirects:
                commands.append(current)
            current = ShellCommand(words=[], cwd=cwd)
            i += 1
            continue
        if tok in REDIRECT_OPS or (tok.startswith(">&") or tok.startswith("<&")):
            if current.words and current.words[-1].isdigit():
                current.words.pop()
            target = tokens[i + 1] if i + 1 < len(tokens) else ""
            if tok in {"<<", "<<-", "<<<"}:
                current.heredoc = current.heredoc or tok != "<<<"
            elif tok in {">&", "<&"} and (target.isdigit() or target == "-"):
                pass
            elif tok in OUTPUT_OPS:
                current.out_redirects.append((tok, target))
            elif tok == "<":
                current.in_redirects.append(target)
            i += 2
            continue
        if not current.words and tok in SHELL_KEYWORDS:
            i += 1
            continue
        current.words.append(tok)
        i += 1
    if current.words or current.out_redirects or current.in_redirects:
        commands.append(current)
    return commands


_VALUE_OPTIONS = {
    "env": {"-u", "--unset", "-C", "--chdir", "-S"},
    "sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"},
    "nice": {"-n"},
    "xargs": {"-n", "-I", "-L", "-P", "-s", "-E", "-d", "-J", "-R", "-S"},
    "caffeinate": {"-t", "-w"},
    "time": set(),
}


def _unwrap(cmd: ShellCommand, policy: dict[str, Any], depth: int, home: str) -> list[ShellCommand]:
    words = list(cmd.words)
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words.pop(0)
    if not words:
        return [ShellCommand(words=[], cwd=cmd.cwd, out_redirects=cmd.out_redirects, in_redirects=cmd.in_redirects)]
    if words[0].startswith("$") or words[0] == "__SUBST__":
        raise UnparsedShell("command name comes from a variable or substitution")
    program = os.path.basename(words[0])
    if program in policy["shell"].get("unparsed_programs", []):
        raise UnparsedShell(f"{program} is not analysed")
    prefixes = set(policy["shell"]["unwrap_prefixes"])
    if program in prefixes and len(words) > 1:
        rest = words[1:]
        value_opts = _VALUE_OPTIONS.get(program, set())
        while rest and (rest[0].startswith("-") or (program == "env" and "=" in rest[0])):
            opt = rest.pop(0)
            if opt in value_opts and rest:
                rest.pop(0)
        out: list[ShellCommand] = []
        if program == "sudo":
            out.append(ShellCommand(words=["sudo"], cwd=cmd.cwd))
        if rest:
            inner = ShellCommand(words=rest, cwd=cmd.cwd, out_redirects=cmd.out_redirects,
                                 in_redirects=cmd.in_redirects, heredoc=cmd.heredoc)
            out.extend(_unwrap(inner, policy, depth + 1, home))
        return out
    interpreters = {item.split()[0] for item in policy["shell"]["unwrap_interpreters"]}
    if program in interpreters and "-c" in words[1:]:
        idx = words.index("-c")
        if idx + 1 < len(words):
            return parse_shell(words[idx + 1], cmd.cwd, policy, depth + 1, home)
    if program in interpreters and not cmd.heredoc and not cmd.in_redirects \
            and not any(not w.startswith("-") for w in words[1:]):
        # No -c, script file, heredoc, or input file: the script arrives on a pipe (`… | sh`).
        raise UnparsedShell(f"{program} reads its script from a pipe")
    return [ShellCommand(words=words, cwd=cmd.cwd, out_redirects=cmd.out_redirects,
                         in_redirects=cmd.in_redirects, heredoc=cmd.heredoc)]


def parse_shell(text: str, cwd: str, policy: dict[str, Any], depth: int = 0,
                home: Optional[str] = None) -> list[ShellCommand]:
    """Parse shell text into simple commands, unwrapping prefixes and nested shells."""
    if depth > MAX_DEPTH:
        raise UnparsedShell("shell nesting too deep")
    home = home or os.path.expanduser("~")
    text, bodies = _strip_heredocs(text)
    text, substitutions = _extract_substitutions(text)
    commands: list[ShellCommand] = []
    effective_cwd = cwd
    for raw in _split_commands(_tokenize(text), cwd):
        raw.cwd = effective_cwd
        for cmd in _unwrap(raw, policy, depth, home):
            if cmd.program == "cd" and len(cmd.args) >= 1 and cmd.args[0] != "-":
                target = cmd.args[0]
                if target == "~" or target.startswith("~/"):
                    target = home + target[1:]
                effective_cwd = os.path.normpath(os.path.join(effective_cwd, target))
            if cmd.program in NOISE_PROGRAMS:
                continue
            commands.append(cmd)
    for inner in substitutions:
        commands.extend(parse_shell(inner, effective_cwd, policy, depth + 1, home))
    shells = {item.split()[0] for item in policy["shell"]["unwrap_interpreters"]}
    if bodies and any(c.heredoc and c.program in shells for c in commands):
        for body in bodies:
            commands.extend(parse_shell(body, effective_cwd, policy, depth + 1, home))
    return commands


# ---------------------------------------------------------------------------
# Shell clause matching
# ---------------------------------------------------------------------------


def _git_split(args: list[str], policy: dict[str, Any]) -> tuple[str, list[str], list[str]]:
    value_opts = set(policy["shell"]["git_global_options_with_value"])
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] in value_opts:
            i += 2
        else:
            i += 1
    if i >= len(args):
        return "", [], []
    return args[i], args[i + 1:], args[i:]


def _split_sub(cmd: ShellCommand, policy: dict[str, Any]) -> tuple[str, list[str], list[str]]:
    """Return (subcommand, args after subcommand, args after program and global options)."""
    if cmd.program == "git":
        return _git_split(cmd.args, policy)
    for i, arg in enumerate(cmd.args):
        if not arg.startswith("-"):
            return arg, cmd.args[i + 1:], cmd.args
    return "", [], cmd.args


def _has_flag(args: list[str], flags: Iterable[str]) -> bool:
    flags = list(flags)
    for arg in args:
        if arg in flags:
            return True
        name = arg.split("=", 1)[0]
        if arg.startswith("--") and name in flags:
            return True
        if re.fullmatch(r"-[A-Za-z]{2,5}", arg):
            for flag in flags:
                if re.fullmatch(r"-[A-Za-z]", flag) and flag[1] in arg[1:]:
                    return True
    return False


def _flag_value_matches(args: list[str], spec: dict[str, str]) -> bool:
    for i, arg in enumerate(args):
        for flag, regex in spec.items():
            value = None
            if arg == flag and i + 1 < len(args):
                value = args[i + 1]
            elif flag.startswith("--") and arg.startswith(flag + "="):
                value = arg[len(flag) + 1:]
            elif not flag.startswith("--") and arg.startswith(flag) and len(arg) > len(flag):
                value = arg[len(flag):]
            if value is not None and re.search(regex, value):
                return True
    return False


def _is_external_url(arg: str) -> bool:
    m = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://(\[[^\]]+\]|[^/:?#]+)", arg)
    if not m:
        return False
    host = m.group(1).lower()
    return host not in LOOPBACK_HOSTS and not host.endswith(".localhost") and not host.startswith("127.")


def _outside_venv(cmd: ShellCommand, ctx: Context) -> bool:
    if ctx.env.get("VIRTUAL_ENV"):
        return False
    return not re.search(r"(^|/)\.?venv/", cmd.words[0])


def _operands(args: list[str]) -> list[str]:
    return [a for a in args if a and not a.startswith("-") and not a.startswith("+")]


def shell_clause_matches(clause: dict[str, Any], cmd: ShellCommand, policy: dict[str, Any], ctx: Context) -> bool:
    if "program" in clause:
        programs = clause["program"] if isinstance(clause["program"], list) else [clause["program"]]
        if cmd.program not in programs:
            return False
    sub, after_sub, all_args = _split_sub(cmd, policy)
    has_sub_key = "subcommand" in clause or "subcommand_prefix" in clause
    if "subcommand" in clause and sub not in clause["subcommand"]:
        return False
    if "subcommand_prefix" in clause and not sub.startswith(clause["subcommand_prefix"]):
        return False
    prefix_base = after_sub if has_sub_key else all_args
    if "args_prefix" in clause and prefix_base[:len(clause["args_prefix"])] != clause["args_prefix"]:
        return False
    if "args_prefix_any" in clause and not any(prefix_base[:len(p)] == p for p in clause["args_prefix_any"]):
        return False
    args = cmd.args
    if "has_flag" in clause and not _has_flag(args, clause["has_flag"]):
        return False
    if "lacks_flag" in clause and _has_flag(args, clause["lacks_flag"]):
        return False
    if "has_flag_char" in clause:
        chars = set(clause["has_flag_char"])
        if not any(re.fullmatch(r"-[A-Za-z]+", a) and chars & set(a[1:]) for a in args):
            return False
    if "contains_arg_regex" in clause and not any(re.search(clause["contains_arg_regex"], a) for a in args):
        return False
    if "flag_value" in clause and not _flag_value_matches(args, clause["flag_value"]):
        return False
    if clause.get("non_loopback_url") and not any(_is_external_url(a) for a in args):
        return False
    if clause.get("outside_venv") and not _outside_venv(cmd, ctx):
        return False
    if clause.get("any_operand_outside_repo"):
        refs = [make_ref(a, cmd.cwd, ctx) for a in _operands(args) if not a.isdigit()]
        if not any(r.rel is None for r in refs):
            return False
    if clause.get("output_redirect") and not cmd.out_redirects:
        return False
    if "any_of" in clause and not any(shell_clause_matches(s, cmd, policy, ctx) for s in clause["any_of"]):
        return False
    return True


# ---------------------------------------------------------------------------
# Tool events
# ---------------------------------------------------------------------------


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    cwd: str
    commands: Optional[list[ShellCommand]] = None
    unparsed: Optional[str] = None


def build_call(event: dict[str, Any], policy: dict[str, Any], ctx: Context) -> ToolCall:
    name = event.get("tool_name") or ""
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    cwd = event.get("cwd") or ctx.repo_root
    call = ToolCall(name=name, input=tool_input, cwd=cwd)
    if name in policy["shell"]["tools"]:
        fields = policy["shell"]["command_field"]
        text = tool_input.get(fields.get(name, fields["default"]))
        if isinstance(text, str) and text.strip():
            try:
                call.commands = parse_shell(text, cwd, policy, home=ctx.home)
            except UnparsedShell as exc:
                call.unparsed = str(exc)
        else:
            call.commands = []
    return call


def _tool_paths(call: ToolCall, table: dict[str, str]) -> list[str]:
    key = table.get(call.name)
    if not key:
        return []
    value = call.input.get(key)
    if isinstance(value, str) and value:
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


_PATHISH = re.compile(r"[~\w./$-]*[./][\w./~-]*")


def read_refs(call: ToolCall, policy: dict[str, Any], ctx: Context) -> list[PathRef]:
    refs = [make_ref(p, call.cwd, ctx) for p in _tool_paths(call, policy["readers"]["tools"])]
    readers = set(policy["readers"]["shell_programs"])
    for cmd in call.commands or []:
        for src in cmd.in_redirects:
            refs.append(make_ref(src, cmd.cwd, ctx))
        if cmd.program in readers:
            for arg in cmd.args:
                if arg.startswith("-") and "=" not in arg:
                    continue
                candidates = {arg.split("=", 1)[-1]} | set(_PATHISH.findall(arg))
                refs.extend(make_ref(c, cmd.cwd, ctx) for c in candidates if c)
    return refs


def _shell_write_targets(cmd: ShellCommand, mode: str) -> list[tuple[str, bool]]:
    args = cmd.args
    operands = [a for a in args if a and not a.startswith("-")]
    program = cmd.program
    if mode == "last_operand":
        targets = operands[-1:] if len(operands) >= 2 else []
    elif mode == "operands":
        targets = operands
    elif mode == "of=":
        targets = [a[3:] for a in args if a.startswith("of=")]
    elif mode == "operands_if_-i":
        in_place = any(a.startswith("-i") or (re.fullmatch(r"-[A-Za-z]+", a) and "i" in a) for a in args)
        if not in_place:
            return []
        rest, skip_next, script_given = [], False, False
        for a in args:
            if skip_next:
                skip_next = False
                continue
            if a in ("-e", "-E", "-f"):
                skip_next, script_given = True, True
                continue
            if a.startswith("-") or a == "":
                continue
            rest.append(a)
        targets = rest if script_given else rest[1:]
    else:
        targets = []
    whole = program in WHOLE_FILE_SHELL_WRITERS or (program == "tee" and not _has_flag(args, ["-a", "--append"])) \
        or (program == "ln" and _has_flag(args, ["-f"]))
    return [(t, whole) for t in targets]


def write_refs(call: ToolCall, policy: dict[str, Any], ctx: Context) -> list[PathRef]:
    whole_tools = set(policy["writers"]["whole_file_tools"])
    refs = [make_ref(p, call.cwd, ctx, whole=call.name in whole_tools)
            for p in _tool_paths(call, policy["writers"]["tools"])]
    writers = policy["writers"]["shell_programs"]
    for cmd in call.commands or []:
        for op, target in cmd.out_redirects:
            if target:
                refs.append(make_ref(target, cmd.cwd, ctx, whole=op in WHOLE_OUTPUT_OPS))
        if cmd.program in writers:
            targets = _shell_write_targets(cmd, writers[cmd.program])
            suffixes = tuple(policy["writers"].get("paired_suffixes") or ())
            paired = bool(suffixes) and cmd.program == "mv" and all(o.endswith(suffixes) for o in _operands(cmd.args))
            for target, whole in targets:
                ref = make_ref(target, cmd.cwd, ctx, whole=whole)
                ref.paired_move = paired
                refs.append(ref)
    return [r for r in refs if not r.abs.startswith("/dev/")]


# Codex exposes its connected apps through one server, with the app name leading the
# tool name: mcp__codex_apps__atlassian_getconfluencecontent (the hook event spells
# the separator as a double underscore). The app is the server for policy purposes.
_APP_HOST_SERVERS = {"codex_apps"}


def mcp_parts(name: str) -> Optional[tuple[str, str]]:
    m = re.match(r"^mcp__(.+?)__(.+)$", name)
    if not m:
        return None
    server, tool = m.group(1), m.group(2)
    if server in _APP_HOST_SERVERS:
        app = re.match(r"^_*([^_]+)_+(.+)$", tool)
        if app:
            return app.group(1), app.group(2)
    return server, tool


def mcp_verb_category(tool: str, policy: dict[str, Any]) -> Optional[str]:
    tokens = [t.lower() for t in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", tool)]
    lists = {k: set(policy["mcp"][k]) for k in ("write_verbs", "delete_verbs", "read_verbs")}
    for token in tokens:
        for category, verbs in lists.items():
            if token in verbs:
                return category
    # Codex app tools run the words together (getconfluencecontent). Take the verb the
    # name starts with, but treat it as a write or delete if one of those verbs appears
    # anywhere later in the name, so a run-together name can only fail towards asking.
    for token in tokens:
        lead = next(((c, v) for c, verbs in lists.items() for v in sorted(verbs, key=len, reverse=True)
                     if token.startswith(v)), None)
        if lead is None:
            continue
        rest = token[len(lead[1]):]
        for category in ("delete_verbs", "write_verbs"):
            if any(v in rest for v in lists[category]):
                return category
        return lead[0]
    return None


def _server_in(server: str, names: Any, policy: dict[str, Any]) -> bool:
    if names == "any":
        return True
    server = server.lower()
    if names == "any_other":
        # Local MCP servers (app UI, local file and process tools) are not external services;
        # their file writes go through the path rules instead.
        return not any(server == s.lower() for s in policy["mcp"].get("local_servers", []))
    return any(server == n.lower() or (not re.fullmatch(r"[0-9a-f-]{36}", n) and n.lower() in server) for n in names)


def is_allowlisted(call: ToolCall, policy: dict[str, Any]) -> bool:
    allow = policy["allowlist"]
    name = call.name
    if name in allow["tools"] or name in allow["browser_reads"] or name in policy["shell"]["tools"]:
        return True
    if any(name.startswith(p) for p in allow["tool_prefixes"]):
        return True
    parts = mcp_parts(name)
    return bool(parts and mcp_verb_category(parts[1], policy) == allow["connector_read_verbs"])


# ---------------------------------------------------------------------------
# Rule evaluation
# ---------------------------------------------------------------------------


def _is_temp(ref: PathRef) -> bool:
    return ref.abs.startswith(TEMP_ROOTS) or ref.abs in {"/tmp", "/dev/null"}


def match_rule(match: dict[str, Any], call: ToolCall, policy: dict[str, Any], ctx: Context) -> bool:
    kind = match["kind"]
    sets = policy["path_sets"]
    if kind == "any":
        return any(match_rule(sub, call, policy, ctx) for sub in match["any"])
    if kind == "shell":
        clauses = match.get("any") or [{k: v for k, v in match.items() if k != "kind"}]
        return any(shell_clause_matches(c, cmd, policy, ctx) for cmd in call.commands or [] for c in clauses)
    if kind == "read_path":
        excluded = sets.get(match.get("except_set"), [])
        return any(in_path_set(r, sets[match["path_set"]], ctx.home) and not in_path_set(r, excluded, ctx.home)
                   for r in read_refs(call, policy, ctx))
    if kind == "write_path":
        excluded = sets.get(match.get("except_set"), [])
        for ref in write_refs(call, policy, ctx):
            if match.get("allow_paired_move") and ref.paired_move:
                continue
            if in_path_set(ref, sets[match["path_set"]], ctx.home) and not in_path_set(ref, excluded, ctx.home):
                return True
        return False
    if kind == "whole_file_write":
        return any(r.whole and in_path_set(r, sets[match["path_set"]], ctx.home) for r in write_refs(call, policy, ctx))
    if kind == "whole_file_overwrite":
        for ref in write_refs(call, policy, ctx):
            if ref.whole and not _is_temp(ref) and os.path.isfile(ref.abs) and ref.abs not in ctx.seen:
                return True
        return False
    if kind == "tool":
        if call.name in match.get("names", []):
            for key, values in (match.get("unless_input") or {}).items():
                if call.input.get(key) in values:
                    return False
            return True
        wanted = (match.get("or_input") or {}).get(call.name)
        return bool(wanted) and all(call.input.get(k) == v for k, v in wanted.items())
    if kind == "mcp_verb":
        parts = mcp_parts(call.name)
        if not parts or not _server_in(parts[0], match["servers"], policy):
            return False
        return mcp_verb_category(parts[1], policy) == match["verbs"]
    if kind == "not_allowlisted":
        return not is_allowlisted(call, policy)
    raise PolicyError(f"unknown match kind {kind!r}")


def default_dirty_status(repo_root: str, policy: Optional[dict[str, Any]] = None) -> str:
    """Uncommitted-path counts for the repo root and any policy-listed nested repositories."""
    targets = [("repository", repo_root)]
    for nested in (policy or {}).get("nested_repositories") or []:
        targets.append((str(nested), os.path.join(repo_root, str(nested))))
    parts = []
    for label, path in targets:
        try:
            run = subprocess.run(["git", "-C", path, "status", "--porcelain"], capture_output=True,
                                 text=True, timeout=3)
            if run.returncode != 0:
                raise OSError(run.stderr)
            out = run.stdout
        except (OSError, subprocess.SubprocessError):
            parts.append(f"{label}: unknown")
            continue
        count = len([line for line in out.splitlines() if line.strip()])
        parts.append(f"{label}: {count} uncommitted path(s)" if count else f"{label}: clean")
    return "; ".join(parts)


def evaluate(event: dict[str, Any], policy: dict[str, Any], ctx: Context) -> Decision:
    call = build_call(event, policy, ctx)
    if call.unparsed is not None:
        return Decision("ask", "unparsed-shell", None,
                        f"The shell command could not be analysed ({call.unparsed}). Approve only if it is safe.")
    first_ask: Optional[Decision] = None
    for rule in policy["rules"]:
        if first_ask is not None and rule["decision"] != "deny":
            continue
        if not match_rule(rule["match"], call, policy, ctx):
            continue
        reason = rule["reason"]
        if rule.get("context") == "dirty_tree_status":
            status = (ctx.dirty_status or (lambda root: default_dirty_status(root, policy)))(ctx.repo_root)
            reason = f"{reason} Working trees: {status}."
        decision = Decision(rule["decision"], rule["id"], rule.get("matrix_action"), reason)
        if rule["decision"] == "deny":
            return decision
        first_ask = first_ask or decision
    return first_ask or Decision(None)


# ---------------------------------------------------------------------------
# Audit log (shared by every client adapter)
# ---------------------------------------------------------------------------
#
# One JSON line per hook decision in <audit dir>/<local date>.jsonl, mode 0600.
# An entry names the call (redacted command, or tool plus target path/URL) and the
# decision; it never holds file contents, other tool input fields, tool output, or
# the raw session ID. Writing is best-effort: a failure is reported on stderr and
# never changes the decision.

DEFAULT_AUDIT_DIR = os.path.join(DEFAULT_STATE_DIR, "audit")
DEFAULT_AUDIT_RETENTION_DAYS = 90
_AUDIT_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.jsonl$")
AUDIT_SUMMARY_CAP = 300
MASK = "[masked]"
# Values that follow a password-style flag, for programs where -p means password.
_PASSWORD_P_PROGRAMS = ("mysql", "mysqldump", "mysqladmin", "mariadb", "sshpass")
_WORD_SEGMENT = re.compile(r"[A-Za-z]+\d{0,2}[A-Za-z]*")


def _looks_generated(run: str) -> bool:
    """True for a long run that is probably a generated secret rather than a path or name.

    Generated tokens almost always contain several digits. A run with no digits is kept,
    and so is one with one or two digits that splits into three or more word-like pieces
    on / . _ - (for example a nested project path), so audit paths stay readable.
    """
    digits = sum(ch.isdigit() for ch in run)
    if digits == 0:
        return False
    if digits >= 3:
        return True
    pieces = [piece for piece in re.split(r"[/._\-]", run) if piece]
    return not (len(pieces) >= 3 and all(_WORD_SEGMENT.fullmatch(piece) for piece in pieces))


_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Credentials embedded in a URL: scheme://user:secret@host
    (re.compile(r"(://)[^/\s:@'\"]+:[^/\s@'\"]+@"), rf"\1{MASK}@"),
    # HTTP credential headers, with or without an auth scheme word.
    (re.compile(r"(?i)\b((?:proxy-)?authorization|x-api-key|api-key|private-token|x-auth-token|cookie)"
                r"(\s*:\s*)(?:(bearer|basic|token|digest)\s+)?[^\s'\"]+"),
     lambda m: f"{m.group(1)}{m.group(2)}{(m.group(3) + ' ') if m.group(3) else ''}{MASK}"),
    # Long password/token options: --password VALUE, --token=VALUE, ...
    (re.compile(r"(?i)(\s--(?:password|passwd|pass|token|api-key|apikey|secret|client-secret|auth-token)"
                 r"(?:=|\s+))[^\s'\"]+"), rf"\1{MASK}"),
    # -pVALUE and -p VALUE for programs where -p is a password (elsewhere -p is mkdir -p, git log -p, ...).
    (re.compile(rf"(?i)(\b(?:{'|'.join(_PASSWORD_P_PROGRAMS)})\b[^;&|]*?\s-p)(\s+)?[^\s'\"]+"),
     lambda m: f"{m.group(1)}{m.group(2) or ''}{MASK}"),
    # curl/wget user:password and openssl pass: arguments.
    (re.compile(r"((?:\s-u|\s--user|\s--proxy-user)(?:=|\s+)['\"]?[^\s:'\"]+:)[^\s'\"]+"), rf"\1{MASK}"),
    (re.compile(r"(?i)(\bpass:)[^\s'\"]+"), rf"\1{MASK}"),
    # Secret-looking assignments: GITHUB_TOKEN=..., export API_KEY=..., password=...
    (re.compile(r"(?i)(\b[A-Za-z0-9_]*(?:token|secret|password|passwd|api_?key|access_?key|private_?key)"
                r"[A-Za-z0-9_]*\s*=\s*)['\"]?[^\s'\"&]+['\"]?"), rf"\1{MASK}"),
    # Token shapes with well-known prefixes (shorter than the generic long-token rule).
    (re.compile(r"\b(?:gh[pousr]_|github_pat_|glpat-|xox[abposr]-|sk-(?:proj-|ant-)?|npm_|AKIA|ASIA|AIza)"
                r"[A-Za-z0-9_\-]{8,}"), MASK),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]*"), MASK),  # JWT
    # Any remaining long opaque run that looks generated (see _looks_generated). Slashes
    # split path runs; the second rule catches base64 secrets that contain slashes.
    (re.compile(r"[A-Za-z0-9_\-+=.]{32,}"), lambda m: MASK if _looks_generated(m.group(0)) else m.group(0)),
    (re.compile(r"[A-Za-z0-9+/=]{32,}"), lambda m: MASK if _looks_generated(m.group(0)) else m.group(0)),
)


def redact(text: str) -> str:
    """A short, credential-safe one-line description of a command or URL."""
    text = " " + " ".join(str(text).split())
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text[1:][:AUDIT_SUMMARY_CAP]


def redact_path(path: str) -> str:
    """Redact a file path segment by segment so the path stays readable."""
    return "/".join(redact(part) if part else part for part in str(path).split("/"))[:AUDIT_SUMMARY_CAP]


def session_hash(session_id: Any) -> Optional[str]:
    """A stable, non-reversible session label: the raw ID is a resume handle, so it is not logged."""
    if not session_id:
        return None
    import hashlib
    return hashlib.sha256(str(session_id).encode("utf-8")).hexdigest()[:12]


def audit_dir() -> Path:
    return Path(os.environ.get("SUPPORT_KIT_GOVERNANCE_AUDIT_DIR") or DEFAULT_AUDIT_DIR)


def audit_retention_days(policy: Optional[dict[str, Any]] = None) -> int:
    """Days of audit files to keep: SUPPORT_KIT_GOVERNANCE_AUDIT_RETENTION_DAYS, else the given
    policy's audit_retention_days, else 90. Never below 1."""
    raw = os.environ.get("SUPPORT_KIT_GOVERNANCE_AUDIT_RETENTION_DAYS")
    try:
        days = int(raw) if raw else int((policy or {}).get("audit_retention_days", DEFAULT_AUDIT_RETENTION_DAYS))
    except (ValueError, TypeError):
        days = DEFAULT_AUDIT_RETENTION_DAYS
    return max(days, 1)


def prune_audit(directory: Path, today: "datetime.date", keep_days: int) -> list[str]:
    """Delete <date>.jsonl audit files older than keep_days (today counts as day 1).

    Only date-named files are touched. Returns the names removed. Best-effort.
    """
    import datetime
    cutoff = today - datetime.timedelta(days=keep_days - 1)
    removed = []
    for path in directory.glob("*.jsonl"):
        m = _AUDIT_FILE_RE.match(path.name)
        if not m:
            continue
        try:
            if datetime.date.fromisoformat(m.group(1)) < cutoff:
                path.unlink()
                removed.append(path.name)
        except (ValueError, OSError):
            continue
    return sorted(removed)


def write_audit(event: dict[str, Any], decision: Decision, outcome: str, summary: str, client: str,
                policy: Optional[dict[str, Any]] = None) -> int:
    """Append one decision to today's audit file. `summary` must already be redacted.

    The first entry of each day also deletes audit files older than audit_retention_days.

    outcome: "denied" (the hook blocked it), "passed" (ask-class call let through under
    ask_enforcement 'log'; the client's own permission checks may still stop it), or
    "prompted" (the client asked the user). Always returns 0.
    """
    import datetime
    try:
        directory = audit_dir()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        now = datetime.datetime.now().astimezone()
        entry = {"time": now.isoformat(timespec="seconds"), "client": client,
                 "session": session_hash(event.get("session_id")),
                 "cwd": redact_path(str(event.get("cwd") or "")) or None,
                 "permission_mode": event.get("permission_mode"), "tool": event.get("tool_name"),
                 "decision": decision.decision, "outcome": outcome, "rule_id": decision.rule_id,
                 "summary": str(summary)[:AUDIT_SUMMARY_CAP]}
        target = directory / f"{now:%Y-%m-%d}.jsonl"
        if not target.exists():  # first entry of the day: apply the retention window once
            prune_audit(directory, now.date(), audit_retention_days(policy))
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
    except OSError as exc:
        print(f"governance hook: audit entry not written: {exc}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# Seen-file store (stateful A11 overwrite guard)
# ---------------------------------------------------------------------------
#
# PostToolUse records the paths a session has read or written, so A11 asks only
# before a whole-file overwrite of a file the session has never looked at. The
# store lives outside the repository, holds paths only (never content), and is
# best-effort: a failed write means A11 asks more often, which is the safe side.


def seen_file(state_dir: str, session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "no-session")[:128]
    return Path(state_dir) / "seen" / f"{safe}.txt"


def read_seen_file(path: Optional[str]) -> frozenset[str]:
    if not path:
        return frozenset()
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return frozenset()
    return frozenset(line.strip() for line in lines if line.strip())


def load_seen(state_dir: str, session_id: str) -> frozenset[str]:
    return read_seen_file(str(seen_file(state_dir, session_id)))


def _prune_old(directory: Path, now: float) -> None:
    for old in directory.glob("*.txt"):
        try:
            if now - old.stat().st_mtime > SEEN_MAX_AGE_S:
                old.unlink()
        except OSError:
            pass


def record_seen(state_dir: str, session_id: str, paths: Iterable[str], now: Optional[float] = None) -> int:
    """Add paths to the session's seen list. Returns how many new paths were stored."""
    paths = [p for p in paths if p]
    if not paths:
        return 0
    now = time.time() if now is None else now
    target = seen_file(state_dir, session_id)
    try:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not target.exists():
            _prune_old(target.parent, now)
        try:
            lines = target.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        existing = list(dict.fromkeys(line.strip() for line in lines if line.strip()))
        merged = list(dict.fromkeys([*existing, *paths]))
        added = len(merged) - len(existing)
        merged = merged[-SEEN_CAP:]
        tmp = target.with_suffix(".tmp")
        tmp.write_text("\n".join(merged) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
        return max(added, 0)
    except OSError:
        return 0


def seen_paths_from_event(event: dict[str, Any], policy: dict[str, Any], ctx: Context) -> list[str]:
    """Absolute paths a completed tool call read or wrote (files only)."""
    call = build_call(event, policy, ctx)
    if call.unparsed is not None:
        return []
    refs = write_refs(call, policy, ctx) + read_refs(call, policy, ctx)
    return [r.abs for r in refs if os.path.isfile(r.abs)]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def default_repo_root() -> str:
    """CLAUDE_PROJECT_DIR, else the enclosing Git repository's top level, else the working directory."""
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env:
        return env
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=3)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return os.getcwd()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="validate the policy file")
    mode.add_argument("--evaluate", action="store_true", help="evaluate one event read from stdin")
    mode.add_argument("--record-seen", action="store_true",
                      help="record paths from one PostToolUse event read from stdin; never fails")
    parser.add_argument("--policy", default=os.environ.get(POLICY_ENV),
                        help=f"policy file (or set {POLICY_ENV}); there is no default")
    parser.add_argument("--repo-root", default=default_repo_root())
    parser.add_argument("--seen-file", help="explicit seen list; default is the event session's list")
    parser.add_argument("--state-dir", default=os.environ.get("SUPPORT_KIT_GOVERNANCE_STATE_DIR") or DEFAULT_STATE_DIR)
    args = parser.parse_args(argv)
    if not args.policy:
        print(f"governance_policy: no policy file; pass --policy or set {POLICY_ENV}", file=sys.stderr)
        return 2
    try:
        policy = load_policy(Path(args.policy))
    except PolicyError as exc:
        print(f"governance_policy: {exc}", file=sys.stderr)
        return 2
    if args.check:
        counts = {d: sum(1 for r in policy["rules"] if r["decision"] == d) for d in DECISIONS}
        print(f"PASS: {len(policy['rules'])} rules ({counts['deny']} deny, {counts['ask']} ask)")
        return 0
    if args.record_seen:
        try:
            event = json.loads(sys.stdin.read())
            ctx = Context(repo_root=args.repo_root)
            record_seen(args.state_dir, str(event.get("session_id") or ""), seen_paths_from_event(event, policy, ctx))
        except Exception as exc:  # recording is best-effort; A11 then asks more, never less
            print(f"governance_policy: seen list not updated: {exc}", file=sys.stderr)
        return 0
    try:
        event = json.loads(sys.stdin.read())
        if not isinstance(event, dict):
            raise ValueError("event is not a JSON object")
        seen = read_seen_file(args.seen_file) if args.seen_file else \
            load_seen(args.state_dir, str(event.get("session_id") or ""))
        ctx = Context(repo_root=args.repo_root, seen=seen)
        decision = evaluate(event, policy, ctx)
    except Exception as exc:  # fail closed: the caller must block on exit 2
        print(f"governance_policy: cannot evaluate event: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(decision.to_json()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
