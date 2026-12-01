#!/usr/bin/env python3
"""Suggest Git branches to delete, without deleting anything.

Reviews local and remote branches against a base branch and prints (or emits as JSON)
the commands for four groups: delete both local and remote, delete local only, delete
remote only, and review before delete. Merged branches are safe candidates; branches
whose upstream is gone, that diverge from their remote, or that are stale and unmerged
need a person's review. The current branch, the base branch, and protected branches are
never suggested. Standard library plus git; it only reads the repository.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from typing import Dict, List, Sequence

DEFAULT_PROTECTED_NAMES = ("main", "master", "develop")
DEFAULT_PROTECTED_PREFIXES = ("release/",)

@dataclass(frozen=True)
class BranchInfo:
    ref: str
    short: str
    kind: str
    upstream: str
    commit_ts: int
    object_name: str
    subject: str


@dataclass(frozen=True)
class Candidate:
    ref: str
    short: str
    kind: str
    age_days: int
    merged_into_base: bool
    unique_commits: int
    reason: str
    commands: list[str]



def fail(message: str) -> None:
    print(f"branch-cleanup-advisor: {message}", file=sys.stderr)
    sys.exit(2)


def run_git(args: Sequence[str]) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def ref_exists(ref: str) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", ref], capture_output=True, text=True, check=False).returncode == 0


def current_branch() -> str:
    return run_git(["branch", "--show-current"]).strip()


def configured_upstreams() -> dict[str, str]:
    result = subprocess.run(
        ["git", "config", "--get-regexp", r"^branch\..*\.(remote|merge)$"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise SystemExit(result.stderr.strip() or "git config --get-regexp failed")

    remote_by_branch: dict[str, str] = {}
    merge_by_branch: dict[str, str] = {}
    for raw_line in result.stdout.splitlines():
        if not raw_line.strip():
            continue
        key, value = raw_line.split(" ", 1)
        if key.startswith("branch.") and key.endswith(".remote"):
            branch_name = key[len("branch.") : -len(".remote")]
            remote_by_branch[branch_name] = value.strip()
        elif key.startswith("branch.") and key.endswith(".merge"):
            branch_name = key[len("branch.") : -len(".merge")]
            merge_by_branch[branch_name] = value.strip()

    upstreams: dict[str, str] = {}
    for branch_name, remote_name in remote_by_branch.items():
        merge_ref = merge_by_branch.get(branch_name, "")
        if not merge_ref.startswith("refs/heads/"):
            continue
        upstreams[branch_name] = f"{remote_name}/{merge_ref.removeprefix('refs/heads/')}"
    return upstreams


def resolve_base(explicit_ref: str, remote: str) -> str:
    if explicit_ref:
        if not ref_exists(explicit_ref):
            fail(f"Base ref does not exist: {explicit_ref}")
        return explicit_ref

    head_ref = f"refs/remotes/{remote}/HEAD"
    head_result = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", head_ref],
        capture_output=True,
        text=True,
        check=False,
    )
    if head_result.returncode == 0:
        return head_result.stdout.strip()

    for candidate in (f"{remote}/main", f"{remote}/master", f"{remote}/develop", "main", "master", "develop"):
        if ref_exists(candidate):
            return candidate

    fail("Could not resolve a base branch. Pass --base <ref> explicitly.")
    raise AssertionError("unreachable")


def is_protected(branch: BranchInfo, *, remote: str, current: str, base_ref: str,
                 protected_names: Sequence[str] = DEFAULT_PROTECTED_NAMES,
                 protected_prefixes: Sequence[str] = DEFAULT_PROTECTED_PREFIXES) -> bool:
    names = {branch.ref, branch.short}
    if branch.kind == "remote":
        names.add(branch.short.removeprefix(f"{remote}/"))

    if branch.kind == "local" and branch.ref == current:
        return True
    if branch.ref == base_ref:
        return True
    if branch.kind == "local" and f"{remote}/{branch.ref}" == base_ref:
        return True
    if branch.kind == "remote" and branch.ref == base_ref:
        return True

    for name in names:
        normalized = name.removeprefix(f"{remote}/")
        if normalized in protected_names:
            return True
        if protected_prefixes and normalized.startswith(tuple(protected_prefixes)):
            return True
    return False


def branch_age_days(commit_ts: int) -> int:
    if commit_ts <= 0:
        return 0
    return max(0, int((time.time() - commit_ts) // 86400))


def owner_pattern(owner: str) -> re.Pattern[str] | None:
    if not owner:
        return None
    escaped = re.escape(owner.lower())
    return re.compile(rf"(^|[\/_\-]){escaped}([\/_\-]|$)")


def matches_filters(branch: BranchInfo, *, owner_regex: re.Pattern[str] | None, prefix: str) -> bool:
    if prefix and not branch.short.startswith(prefix):
        return False
    if owner_regex is not None and owner_regex.search(branch.short.lower()) is None:
        return False
    return True


def load_local_branches() -> list[BranchInfo]:
    configured = configured_upstreams()
    output = run_git(
        [
            "for-each-ref",
            "refs/heads",
            "--format=%(refname:short)%09%(upstream:short)%09%(committerdate:unix)%09%(objectname)%09%(subject)",
        ]
    )
    branches: list[BranchInfo] = []
    for raw_line in output.splitlines():
        if not raw_line.strip():
            continue
        ref, upstream, commit_ts, object_name, subject = (raw_line.split("\t", 4) + ["", "", "", "", ""])[:5]
        upstream = upstream or configured.get(ref, "")
        branches.append(
            BranchInfo(
                ref=ref,
                short=ref,
                kind="local",
                upstream=upstream,
                commit_ts=int(commit_ts or "0"),
                object_name=object_name,
                subject=subject,
            )
        )
    return branches


def load_remote_branches(remote: str) -> list[BranchInfo]:
    output = run_git(
        [
            "for-each-ref",
            f"refs/remotes/{remote}",
            "--format=%(refname)%09%(committerdate:unix)%09%(objectname)%09%(subject)",
        ]
    )
    branches: list[BranchInfo] = []
    for raw_line in output.splitlines():
        if not raw_line.strip():
            continue
        full_name, commit_ts, object_name, subject = (raw_line.split("\t", 3) + ["", "", "", ""])[:4]
        # Use the full ref name: git's short form of refs/remotes/<remote>/HEAD is just "<remote>",
        # which would otherwise read as a branch named after the remote.
        ref = full_name.removeprefix("refs/remotes/")
        short = ref.removeprefix(f"{remote}/")
        if short == "HEAD":
            continue
        branches.append(
            BranchInfo(
                ref=ref,
                short=short,
                kind="remote",
                upstream="",
                commit_ts=int(commit_ts or "0"),
                object_name=object_name,
                subject=subject,
            )
        )
    return branches


def is_ancestor(ref: str, base_ref: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", ref, base_ref], capture_output=True, text=True, check=False).returncode == 0


def unique_commits(ref: str, base_ref: str, cache: dict[tuple[str, str], int]) -> int:
    key = (ref, base_ref)
    if key not in cache:
        output = run_git(["rev-list", "--count", f"{base_ref}..{ref}"]).strip()
        cache[key] = int(output or "0")
    return cache[key]


def safe_delete_command(candidate: BranchInfo, remote: str) -> list[str]:
    if candidate.kind == "local":
        return [f"git branch -d {shlex.quote(candidate.ref)}"]
    return [f"git push {shlex.quote(remote)} --delete {shlex.quote(candidate.short)}"]


def force_delete_command(candidate: BranchInfo, remote: str) -> list[str]:
    if candidate.kind == "local":
        return [f"git branch -D {shlex.quote(candidate.ref)}"]
    return [f"git push {shlex.quote(remote)} --delete {shlex.quote(candidate.short)}"]


def classify(
    *,
    locals_by_name: dict[str, BranchInfo],
    remotes_by_name: dict[str, BranchInfo],
    base_ref: str,
    remote: str,
    current: str,
    include_local: bool,
    include_remote: bool,
    stale_days: int,
    protected_names: Sequence[str] = DEFAULT_PROTECTED_NAMES,
    protected_prefixes: Sequence[str] = DEFAULT_PROTECTED_PREFIXES,
) -> tuple[list[Candidate], list[Candidate], list[Candidate], list[Candidate], int]:
    safe_local: list[Candidate] = []
    safe_remote: list[Candidate] = []
    review: list[Candidate] = []
    skipped = 0
    commit_cache: dict[tuple[str, str], int] = {}

    for branch in locals_by_name.values():
        if not include_local:
            continue
        if is_protected(branch, remote=remote, current=current, base_ref=base_ref,
                        protected_names=protected_names, protected_prefixes=protected_prefixes):
            skipped += 1
            continue

        merged_local = is_ancestor(branch.ref, base_ref)
        age_days = branch_age_days(branch.commit_ts)
        same_remote = remotes_by_name.get(branch.ref)
        same_remote_merged = same_remote is not None and is_ancestor(same_remote.ref, base_ref)
        upstream_exists = bool(branch.upstream) and ref_exists(branch.upstream)
        upstream_merged = upstream_exists and is_ancestor(branch.upstream, base_ref)

        if merged_local:
            if include_remote and ((branch.upstream and upstream_exists and not upstream_merged) or (same_remote and not same_remote_merged)):
                unique = unique_commits(branch.ref, base_ref, commit_cache)
                review.append(
                    Candidate(
                        ref=branch.ref,
                        short=branch.short,
                        kind="local",
                        age_days=age_days,
                        merged_into_base=True,
                        unique_commits=unique,
                        reason=f"local branch is merged into {base_ref}, but the remote copy is not; review divergence before deleting",
                        commands=safe_delete_command(branch, remote),
                    )
                )
            else:
                detail = f"merged into {base_ref}"
                if branch.upstream and not upstream_exists:
                    detail += "; upstream is already gone"
                elif branch.upstream and upstream_merged:
                    detail += f"; upstream `{branch.upstream}` is also merged"
                elif same_remote and same_remote_merged:
                    detail += f"; remote `{same_remote.ref}` is also merged"
                safe_local.append(
                    Candidate(
                        ref=branch.ref,
                        short=branch.short,
                        kind="local",
                        age_days=age_days,
                        merged_into_base=True,
                        unique_commits=0,
                        reason=detail,
                        commands=safe_delete_command(branch, remote),
                    )
                )
            continue

        if branch.upstream and not upstream_exists:
            unique = unique_commits(branch.ref, base_ref, commit_cache)
            review.append(
                Candidate(
                    ref=branch.ref,
                    short=branch.short,
                    kind="local",
                    age_days=age_days,
                    merged_into_base=False,
                    unique_commits=unique,
                    reason=f"upstream `{branch.upstream}` is gone, but this branch still has {unique} commit(s) not in {base_ref}",
                    commands=force_delete_command(branch, remote),
                )
            )
            continue

        if age_days >= stale_days and same_remote is None:
            unique = unique_commits(branch.ref, base_ref, commit_cache)
            review.append(
                Candidate(
                    ref=branch.ref,
                    short=branch.short,
                    kind="local",
                    age_days=age_days,
                    merged_into_base=False,
                    unique_commits=unique,
                    reason=f"local-only branch is {age_days}d old with {unique} commit(s) not in {base_ref}",
                    commands=force_delete_command(branch, remote),
                )
            )

    for branch in remotes_by_name.values():
        if not include_remote:
            continue
        if is_protected(branch, remote=remote, current=current, base_ref=base_ref,
                        protected_names=protected_names, protected_prefixes=protected_prefixes):
            skipped += 1
            continue

        merged_remote = is_ancestor(branch.ref, base_ref)
        age_days = branch_age_days(branch.commit_ts)
        same_local = locals_by_name.get(branch.short)
        same_local_merged = same_local is not None and is_ancestor(same_local.ref, base_ref)

        if merged_remote:
            if include_local and same_local and not same_local_merged:
                unique = unique_commits(same_local.ref, base_ref, commit_cache)
                review.append(
                    Candidate(
                        ref=branch.ref,
                        short=branch.short,
                        kind="remote",
                        age_days=age_days,
                        merged_into_base=True,
                        unique_commits=unique,
                        reason=f"remote branch is merged into {base_ref}, but local `{same_local.ref}` still has {unique} commit(s) not in {base_ref}",
                        commands=safe_delete_command(branch, remote),
                    )
                )
            else:
                detail = f"merged into {base_ref}"
                if same_local and same_local_merged:
                    detail += f"; local `{same_local.ref}` is also merged"
                safe_remote.append(
                    Candidate(
                        ref=branch.ref,
                        short=branch.short,
                        kind="remote",
                        age_days=age_days,
                        merged_into_base=True,
                        unique_commits=0,
                        reason=detail,
                        commands=safe_delete_command(branch, remote),
                    )
                )
            continue

        if age_days >= stale_days:
            unique = unique_commits(branch.ref, base_ref, commit_cache)
            review.append(
                Candidate(
                    ref=branch.ref,
                    short=branch.short,
                    kind="remote",
                    age_days=age_days,
                    merged_into_base=False,
                    unique_commits=unique,
                    reason=f"remote branch is {age_days}d old and still has {unique} commit(s) not in {base_ref}",
                    commands=force_delete_command(branch, remote),
                )
            )

    delete_both: list[Candidate] = []
    remaining_local = list(safe_local)
    remaining_remote = list(safe_remote)
    remote_by_short = {item.short: item for item in safe_remote}
    local_to_drop: set[str] = set()
    remote_to_drop: set[str] = set()

    if include_local and include_remote:
        for local_item in safe_local:
            remote_item = remote_by_short.get(local_item.short)
            if remote_item is None:
                continue
            local_to_drop.add(local_item.ref)
            remote_to_drop.add(remote_item.ref)
            delete_both.append(
                Candidate(
                    ref=local_item.ref,
                    short=local_item.short,
                    kind="both",
                    age_days=max(local_item.age_days, remote_item.age_days),
                    merged_into_base=True,
                    unique_commits=0,
                    reason=f"local and remote branches are both merged into {base_ref}",
                    commands=local_item.commands + remote_item.commands,
                )
            )

    remaining_local = [item for item in remaining_local if item.ref not in local_to_drop]
    remaining_remote = [item for item in remaining_remote if item.ref not in remote_to_drop]

    sort_key = lambda item: (item.kind, item.short)
    delete_both.sort(key=sort_key)
    remaining_local.sort(key=sort_key)
    remaining_remote.sort(key=sort_key)
    review.sort(key=sort_key)

    return delete_both, remaining_local, remaining_remote, review, skipped


def render_candidates(title: str, items: Sequence[Candidate]) -> list[str]:
    lines = [f"{title} ({len(items)})"]
    if not items:
        lines.append("- none")
        return lines

    for item in items:
        lines.append(f"- {item.ref}")
        lines.append(f"  reason: {item.reason}")
        if item.age_days:
            lines.append(f"  age: {item.age_days}d")
        if item.unique_commits:
            lines.append(f"  unique commits vs base: {item.unique_commits}")
        for command in item.commands:
            lines.append(f"  command: {command}")
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default="", metavar="REF", help="Base branch used to judge merge status.")
    parser.add_argument("--remote", default="origin", help="Remote to inspect (default: origin).")
    parser.add_argument("--owner", default=None, help="Only branches whose name has this owner token, such as `alice`.")
    parser.add_argument("--prefix", default=None, help="Only branches whose short name starts with this prefix.")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--local-only", action="store_true", help="Report local-branch candidates only.")
    scope.add_argument("--remote-only", action="store_true", help="Report remote-branch candidates only.")
    parser.add_argument("--stale-days", type=int, default=90,
                        help="Minimum age for unmerged stale-review suggestions (default: 90).")
    parser.add_argument("--protect", action="append", default=[], metavar="NAME",
                        help="Never suggest this branch name; repeatable. Always protected: "
                             + ", ".join(DEFAULT_PROTECTED_NAMES) + ".")
    parser.add_argument("--protect-prefix", action="append", default=[], metavar="PREFIX",
                        help="Never suggest branches with this prefix; repeatable. Always protected: "
                             + ", ".join(DEFAULT_PROTECTED_PREFIXES) + ".")
    parser.add_argument("--fetch-prune", action="store_true", help="Run `git fetch --prune <remote>` first.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of the text report.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.stale_days < 0:
        parser.error("--stale-days must be non-negative")
    for option in ("owner", "prefix"):
        value = getattr(args, option)
        if value is not None and (not value.strip() or value != value.strip()):
            parser.error(f"--{option} must be non-empty and have no surrounding spaces")
    explicit_base, remote = args.base, args.remote
    owner, prefix = args.owner or "", args.prefix or ""
    local_only, remote_only, stale_days, fetch_prune, as_json = (
        args.local_only, args.remote_only, args.stale_days, args.fetch_prune, args.json)
    protected_names = (*DEFAULT_PROTECTED_NAMES, *args.protect)
    protected_prefixes = (*DEFAULT_PROTECTED_PREFIXES, *args.protect_prefix)
    if fetch_prune:
        fetch_result = subprocess.run(["git", "fetch", "--prune", remote], capture_output=True, text=True, check=False)
        if fetch_result.returncode != 0:
            raise SystemExit(fetch_result.stderr.strip() or f"git fetch --prune {remote} failed")

    base_ref = resolve_base(explicit_base, remote)
    current = current_branch()
    owner_regex = owner_pattern(owner)
    include_local = not remote_only
    include_remote = not local_only

    locals_by_name = {
        branch.ref: branch
        for branch in load_local_branches()
        if matches_filters(branch, owner_regex=owner_regex, prefix=prefix)
    }
    remotes_by_name = {
        branch.short: branch
        for branch in load_remote_branches(remote)
        if matches_filters(branch, owner_regex=owner_regex, prefix=prefix)
    }

    delete_both, delete_local, delete_remote, review, skipped = classify(
        locals_by_name=locals_by_name,
        remotes_by_name=remotes_by_name,
        base_ref=base_ref,
        remote=remote,
        current=current,
        include_local=include_local,
        include_remote=include_remote,
        stale_days=stale_days,
        protected_names=protected_names,
        protected_prefixes=protected_prefixes,
    )

    if as_json:
        payload = {
            "base_ref": base_ref,
            "current_branch": current,
            "remote": remote,
            "fetched": fetch_prune,
            "owner": owner,
            "prefix": prefix,
            "local_only": local_only,
            "remote_only": remote_only,
            "stale_days": stale_days,
            "protected_names": list(protected_names),
            "protected_prefixes": list(protected_prefixes),
            "skipped_protected": skipped,
            "delete_both": [asdict(item) for item in delete_both],
            "delete_local": [asdict(item) for item in delete_local],
            "delete_remote": [asdict(item) for item in delete_remote],
            "review_before_delete": [asdict(item) for item in review],
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    lines = [
        "Branch Cleanup Advisor",
        f"Base branch: {base_ref}",
        f"Remote: {remote}",
        f"Current branch: {current or '<detached>'}",
        f"Stale-review threshold: {stale_days}d",
    ]
    if owner:
        lines.append(f"Owner filter: {owner}")
    if prefix:
        lines.append(f"Prefix filter: {prefix}")
    if local_only:
        lines.append("Scope filter: local only")
    elif remote_only:
        lines.append("Scope filter: remote only")
    if fetch_prune:
        lines.append("Ref freshness: refreshed with git fetch --prune")
    else:
        lines.append("Ref freshness: local refs only; rerun with --fetch-prune before deleting remote branches")
    lines.append(f"Protected/skipped refs: {skipped}")
    lines.append("")
    lines.extend(render_candidates("Delete both local and remote", delete_both))
    lines.append("")
    lines.extend(render_candidates("Delete local only", delete_local))
    lines.append("")
    lines.extend(render_candidates("Delete remote only", delete_remote))
    lines.append("")
    lines.extend(render_candidates("Review before delete", review))
    lines.append("")
    lines.append("Suggested process:")
    lines.append(f"1. git fetch --prune {shlex.quote(remote)}")
    lines.append("2. Rerun this tool and review the `Delete both` / `Delete local only` sections first.")
    lines.append("3. Run the printed commands in small batches.")
    lines.append("4. Leave `Review before delete` branches for manual inspection or force-delete only after confirming they are obsolete.")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
