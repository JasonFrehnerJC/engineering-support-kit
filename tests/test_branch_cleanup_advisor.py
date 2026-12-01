from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "scripts" / "branch_cleanup_advisor.py"
OLD = {"GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"}


def git(repo: Path, *args: str, env: dict | None = None) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                   env={**os.environ, **(env or {})})


class AdvisorTestCase(unittest.TestCase):
    def make_repo_pair(self, branch: str = "main") -> tuple[Path, Path]:
        temp_dir = Path(tempfile.mkdtemp(prefix="branch-cleanup-advisor-"))
        self.addCleanup(shutil.rmtree, temp_dir, ignore_errors=True)
        bare, work = temp_dir / "origin.git", temp_dir / "work"
        subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True, text=True)
        subprocess.run(["git", "init", f"--initial-branch={branch}", str(work)], check=True, capture_output=True, text=True)
        git(work, "config", "user.email", "test@example.com")
        git(work, "config", "user.name", "Branch Cleanup Test")
        git(work, "remote", "add", "origin", str(bare))
        (work / "README.md").write_text("base\n", encoding="utf-8")
        git(work, "add", "README.md")
        git(work, "commit", "-m", "base")
        git(work, "push", "-u", "origin", branch)
        git(bare, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        git(work, "fetch", "origin")
        git(work, "remote", "set-head", "origin", "-a")
        return bare, work

    def commit_file(self, repo: Path, path: str, content: str, message: str, env: dict | None = None) -> None:
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        git(repo, "add", path)
        git(repo, "commit", "-m", message, env=env)

    def branch_with_commit(self, work: Path, name: str, push: bool = True, env: dict | None = None) -> None:
        git(work, "checkout", "-b", name)
        self.commit_file(work, name.replace("/", "_") + ".txt", name, f"work on {name}", env)
        if push:
            git(work, "push", "-u", "origin", name)

    def merge_into_main(self, work: Path, *names: str, base: str = "main") -> None:
        git(work, "checkout", base)
        for name in names:
            git(work, "merge", "--no-ff", name, "-m", f"merge {name}")
        git(work, "push", "origin", base)
        git(work, "fetch", "origin")

    def run_tool(self, repo: Path, *args: str, expect: int = 0, as_json: bool = True) -> dict | str:
        result = subprocess.run([sys.executable, str(TOOL), *(["--json"] if as_json else []), *args], cwd=repo,
                                text=True, capture_output=True, check=False)
        self.assertEqual(expect, result.returncode, result.stdout + result.stderr)
        if expect:
            return result.stderr
        return json.loads(result.stdout) if as_json else result.stdout


class ClassificationTests(AdvisorTestCase):
    def test_reports_delete_both_for_branch_merged_locally_and_remotely(self) -> None:
        _, work = self.make_repo_pair()
        self.branch_with_commit(work, "feature/merged")
        self.merge_into_main(work, "feature/merged")
        payload = self.run_tool(work, "--base", "origin/main")
        item = next(item for item in payload["delete_both"] if item["short"] == "feature/merged")
        self.assertEqual(["git branch -d feature/merged", "git push origin --delete feature/merged"], item["commands"])

    def test_reports_upstream_gone_branch_for_manual_review(self) -> None:
        _, work = self.make_repo_pair()
        self.branch_with_commit(work, "feature/orphan")
        git(work, "push", "origin", "--delete", "feature/orphan")
        git(work, "fetch", "origin", "--prune")
        git(work, "checkout", "main")
        payload = self.run_tool(work, "--base", "origin/main")
        item = next(item for item in payload["review_before_delete"] if item["short"] == "feature/orphan")
        self.assertIn("upstream `origin/feature/orphan` is gone", item["reason"])
        self.assertEqual(["git branch -D feature/orphan"], item["commands"])

    def test_reports_remote_merged_but_local_diverged_for_review(self) -> None:
        _, work = self.make_repo_pair()
        self.branch_with_commit(work, "feature/diverged")
        self.merge_into_main(work, "feature/diverged")
        git(work, "checkout", "feature/diverged")
        self.commit_file(work, "feature_diverged.txt", "one\ntwo\n", "local step two")
        git(work, "fetch", "origin")
        payload = self.run_tool(work, "--base", "origin/main")
        item = next(item for item in payload["review_before_delete"] if item["ref"] == "origin/feature/diverged")
        self.assertIn("local `feature/diverged` still has 1 commit(s) not in origin/main", item["reason"])
        self.assertEqual(["git push origin --delete feature/diverged"], item["commands"])

    def test_old_unmerged_branches_are_reviewed_only_past_the_stale_threshold(self) -> None:
        _, work = self.make_repo_pair()
        self.branch_with_commit(work, "feature/old_remote", env=OLD)
        self.branch_with_commit(work, "feature/old_local_only", push=False, env=OLD)
        self.branch_with_commit(work, "feature/recent")
        git(work, "checkout", "main")
        payload = self.run_tool(work, "--base", "origin/main")
        reviewed = {item["ref"]: item for item in payload["review_before_delete"]}
        self.assertIn("origin/feature/old_remote", reviewed)
        self.assertIn("feature/old_local_only", reviewed)
        self.assertNotIn("feature/recent", reviewed)
        self.assertNotIn("origin/feature/recent", reviewed)
        self.assertGreater(reviewed["feature/old_local_only"]["age_days"], 365)
        self.assertEqual({}, {k: v for k, v in
                              {item["ref"]: item for item in self.run_tool(
                                  work, "--base", "origin/main", "--stale-days", "100000")["review_before_delete"]}.items()})

    def test_prefix_and_scope_filters_limit_output(self) -> None:
        _, work = self.make_repo_pair()
        self.branch_with_commit(work, "user/alice/keep_me")
        self.branch_with_commit(work, "feature/other_person")
        self.merge_into_main(work, "user/alice/keep_me", "feature/other_person")
        payload = self.run_tool(work, "--base", "origin/main", "--prefix", "user/alice/", "--local-only")
        self.assertEqual(["user/alice/keep_me"], [item["short"] for item in payload["delete_local"]])
        self.assertEqual(([], [], []), (payload["delete_both"], payload["delete_remote"], payload["review_before_delete"]))

    def test_owner_filter_matches_remote_and_hides_non_owner_branches(self) -> None:
        _, work = self.make_repo_pair()
        self.branch_with_commit(work, "feature/alice/report")
        self.branch_with_commit(work, "feature/bob/report")
        self.merge_into_main(work, "feature/alice/report", "feature/bob/report")
        payload = self.run_tool(work, "--base", "origin/main", "--owner", "alice", "--remote-only")
        self.assertEqual(["feature/alice/report"], [item["short"] for item in payload["delete_remote"]])
        self.assertEqual(([], [], []), (payload["delete_both"], payload["delete_local"], payload["review_before_delete"]))


class ProtectionAndSafetyTests(AdvisorTestCase):
    def test_current_base_and_protected_branches_are_never_suggested(self) -> None:
        _, work = self.make_repo_pair()
        for name in ("release/1.0", "develop", "hotfix/keep", "feature/done"):
            self.branch_with_commit(work, name)
        self.merge_into_main(work, "release/1.0", "develop", "hotfix/keep", "feature/done")
        git(work, "checkout", "feature/done")
        payload = self.run_tool(work, "--base", "origin/main", "--protect", "hotfix/keep")
        local_items = {item["short"] for key in ("delete_both", "delete_local", "review_before_delete")
                       for item in payload[key] if item["kind"] in ("local", "both")}
        everything = {item["short"] for key in ("delete_both", "delete_local", "delete_remote", "review_before_delete")
                      for item in payload[key]}
        # The checked-out branch's local copy is never offered; its remote copy may be.
        self.assertNotIn("feature/done", local_items)
        self.assertEqual(set(), everything & {"main", "develop", "release/1.0", "hotfix/keep"})
        self.assertGreaterEqual(payload["skipped_protected"], 4)
        self.assertEqual("feature/done", payload["current_branch"])

    def test_protect_prefix_adds_to_the_defaults(self) -> None:
        _, work = self.make_repo_pair()
        self.branch_with_commit(work, "lts/2024")
        self.branch_with_commit(work, "feature/done")
        self.merge_into_main(work, "lts/2024", "feature/done")
        before = {item["short"] for item in self.run_tool(work, "--base", "origin/main")["delete_both"]}
        after = {item["short"] for item in self.run_tool(work, "--base", "origin/main", "--protect-prefix", "lts/")["delete_both"]}
        self.assertEqual({"lts/2024", "feature/done"}, before)
        self.assertEqual({"feature/done"}, after)

    def test_remote_head_is_not_mistaken_for_a_branch(self) -> None:
        _, work = self.make_repo_pair()  # sets origin/HEAD, as a clone does
        head = subprocess.run(["git", "for-each-ref", "refs/remotes/origin/HEAD", "--format=%(refname:short)"],
                              cwd=work, capture_output=True, text=True).stdout.strip()
        self.assertEqual("origin", head)  # git's short form is the remote's name
        payload = self.run_tool(work, "--base", "origin/main")
        everything = [item for key in ("delete_both", "delete_local", "delete_remote", "review_before_delete")
                      for item in payload[key]]
        self.assertEqual([], [item for item in everything if item["short"] in ("origin", "HEAD")])

    def test_the_tool_never_deletes_anything(self) -> None:
        bare, work = self.make_repo_pair()
        self.branch_with_commit(work, "feature/merged")
        self.merge_into_main(work, "feature/merged")
        git(work, "checkout", "main")

        def branches() -> tuple[str, str]:
            local = subprocess.run(["git", "branch", "-a"], cwd=work, capture_output=True, text=True).stdout
            remote = subprocess.run(["git", "branch"], cwd=bare, capture_output=True, text=True).stdout
            return local, remote

        before = branches()
        text = self.run_tool(work, "--base", "origin/main", as_json=False)
        self.assertIn("command: git branch -d feature/merged", text)
        self.assertEqual(before, branches())

    def test_unusual_branch_names_are_shell_quoted_in_commands(self) -> None:
        _, work = self.make_repo_pair()
        self.branch_with_commit(work, "feature/it's-done")
        self.merge_into_main(work, "feature/it's-done")
        item = next(i for i in self.run_tool(work, "--base", "origin/main")["delete_both"] if "done" in i["short"])
        self.assertTrue(item["commands"][0].startswith("git branch -d 'feature/it'"), item["commands"][0])


class BaseAndArgumentTests(AdvisorTestCase):
    def test_base_defaults_to_the_remote_head_and_a_non_main_default_works(self) -> None:
        _, work = self.make_repo_pair(branch="trunk")
        self.branch_with_commit(work, "feature/merged")
        self.merge_into_main(work, "feature/merged", base="trunk")
        payload = self.run_tool(work)
        self.assertEqual("origin/trunk", payload["base_ref"])
        self.assertEqual(["feature/merged"], [item["short"] for item in payload["delete_both"]])

    def test_missing_base_and_bad_arguments_exit_with_an_error(self) -> None:
        _, work = self.make_repo_pair()
        self.assertIn("Base ref does not exist", self.run_tool(work, "--base", "nope", expect=2))
        self.run_tool(work, "--stale-days", "-1", expect=2)
        self.run_tool(work, "--owner", " ", expect=2)
        self.run_tool(work, "--local-only", "--remote-only", expect=2)

    def test_text_report_names_the_sections_and_the_process(self) -> None:
        _, work = self.make_repo_pair()
        self.branch_with_commit(work, "feature/merged")
        self.merge_into_main(work, "feature/merged")
        text = self.run_tool(work, "--base", "origin/main", as_json=False)
        for heading in ("Delete both local and remote (1)", "Delete local only (0)", "Delete remote only (0)",
                        "Review before delete (0)", "Suggested process:"):
            self.assertIn(heading, text)
        self.assertIn("Ref freshness: local refs only", text)

    def test_fetch_prune_refreshes_remote_refs_first(self) -> None:
        bare, work = self.make_repo_pair()
        self.branch_with_commit(work, "feature/merged")
        self.merge_into_main(work, "feature/merged")
        git(bare, "branch", "-D", "feature/merged")
        stale = self.run_tool(work, "--base", "origin/main")
        fresh = self.run_tool(work, "--base", "origin/main", "--fetch-prune")
        self.assertFalse(stale["fetched"])
        self.assertTrue(fresh["fetched"])
        self.assertEqual(["feature/merged"], [item["short"] for item in stale["delete_both"]])  # the stale remote ref
        self.assertEqual([], fresh["delete_both"])  # pruned: only the local branch is left to delete
        self.assertEqual(["feature/merged"], [item["short"] for item in fresh["delete_local"]])


if __name__ == "__main__":
    unittest.main()
