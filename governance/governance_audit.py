#!/usr/bin/env python3
"""Summarise the governance hook audit log (~/.engineering-governance/audit/<date>.jsonl).

Counts decisions by outcome, client, and rule, then lists the most recent denies and
asks. Entries are written by governance_policy.write_audit and are already redacted.
Entries that lack a decision or outcome are read as ask/passed, a raw session ID is
shown only as a hash, and the older outcome "ran" is read as "passed": the hook let the
call through, which does not prove it ran.

Usage:
  governance_audit.py [--days N] [--client NAME] [--limit N] [--json] [--dir DIR]

  --days N     window in local calendar days, today included (default 7)
  --client     only entries from this client (claude, codex)
  --limit N    how many recent entries to list (default 30; 0 lists none)
  --json       print the summary as JSON
  --dir DIR    audit folder (default SUPPORT_KIT_GOVERNANCE_AUDIT_DIR or ~/.engineering-governance/audit)
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import governance_policy as gp  # noqa: E402


def normalise(entry: dict[str, Any]) -> dict[str, Any]:
    """Fill fields that entries from before the shared writer lack."""
    out = dict(entry)
    out.setdefault("decision", "ask")
    out.setdefault("outcome", "passed")
    if out["outcome"] == "ran":
        out["outcome"] = "passed"
    if "session" not in out:
        out["session"] = gp.session_hash(out.get("session_id"))
    out.pop("session_id", None)
    return out


def load_entries(directory: Path, days: int, today: Optional[datetime.date] = None) -> tuple[list[dict], int, list[str]]:
    """(entries, malformed line count, files read) for the last `days` days."""
    today = today or datetime.date.today()
    first = today - datetime.timedelta(days=max(days, 1) - 1)
    entries: list[dict] = []
    malformed = 0
    files: list[str] = []
    for path in sorted(directory.glob("*.jsonl")):
        try:
            day = datetime.date.fromisoformat(path.stem)
        except ValueError:
            continue
        if not first <= day <= today:
            continue
        files.append(path.name)
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                malformed += 1
                continue
            if isinstance(entry, dict):
                entries.append(normalise(entry))
            else:
                malformed += 1
    entries.sort(key=lambda e: str(e.get("time") or ""))
    return entries, malformed, files


def summarise(entries: list[dict], malformed: int, files: list[str], days: int, limit: int) -> dict[str, Any]:
    rules = Counter((e.get("rule_id") or "?", e.get("decision") or "?") for e in entries)
    return {
        "days": days,
        "files": files,
        "entries": len(entries),
        "malformed_lines": malformed,
        "by_outcome": dict(Counter(e.get("outcome") or "?" for e in entries).most_common()),
        "by_client": dict(Counter(e.get("client") or "?" for e in entries).most_common()),
        "by_rule": [{"rule_id": r, "decision": d, "count": n} for (r, d), n in rules.most_common()],
        "sessions": len({e.get("session") for e in entries if e.get("session")}),
        "recent": [{k: e.get(k) for k in ("time", "client", "outcome", "rule_id", "permission_mode", "summary")}
                   for e in entries[-limit:]] if limit > 0 else [],
    }


def render(summary: dict[str, Any]) -> str:
    lines = [f"Governance audit, last {summary['days']} day(s): {summary['entries']} decision(s) "
             f"in {len(summary['files'])} file(s), {summary['sessions']} session(s)."]
    if summary["malformed_lines"]:
        lines.append(f"Skipped {summary['malformed_lines']} malformed line(s).")
    if not summary["entries"]:
        return "\n".join(lines)
    lines.append("By outcome: " + ", ".join(f"{k} {v}" for k, v in summary["by_outcome"].items()))
    lines.append("By client:  " + ", ".join(f"{k} {v}" for k, v in summary["by_client"].items()))
    lines.append("By rule:")
    lines.extend(f"  {row['count']:>5}  {row['decision']:<4}  {row['rule_id']}" for row in summary["by_rule"])
    if summary["recent"]:
        lines.append(f"Most recent {len(summary['recent'])}:")
        for e in summary["recent"]:
            lines.append(f"  {e['time']}  {e['client'] or '?':<6} {e['outcome']:<8} {e['rule_id'] or '?':<20} "
                         f"{e['summary'] or ''}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--client")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dir")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be at least 1")
    directory = Path(args.dir) if args.dir else gp.audit_dir()
    entries, malformed, files = load_entries(directory, args.days) if directory.is_dir() else ([], 0, [])
    if args.client:
        entries = [e for e in entries if e.get("client") == args.client]
    summary = summarise(entries, malformed, files, args.days, args.limit)
    print(json.dumps(summary, indent=2) if args.json else render(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
