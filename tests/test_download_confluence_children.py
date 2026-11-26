from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest


MODULE_PATH = Path(__file__).parents[1] / "scripts" / "download_confluence_children.py"
SPEC = importlib.util.spec_from_file_location("download_confluence_children", MODULE_PATH)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = mod
SPEC.loader.exec_module(mod)


def page_payload(page_id: str, title: str, *, status: str = "current", body: str = "<h2>Overview</h2><p>Body</p>") -> dict:
    return {
        "id": page_id,
        "title": title,
        "status": status,
        "body": {"storage": {"value": body, "representation": "storage"}},
        "_links": {"base": "https://example.atlassian.net/wiki", "webui": f"/pages/{page_id}"},
    }


def listing_payload(page_id: str, title: str, children: list[dict], *, has_more: bool = False) -> dict:
    payload = page_payload(page_id, title)
    payload["directChildren"] = {"meta": {"hasMore": has_more}, "results": children}
    return payload


class FakeRunner:
    def __init__(self, responses: dict[tuple[str, bool, str], dict]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, bool, str]] = []

    def __call__(self, arguments) -> dict:
        page_id = arguments[arguments.index("--id") + 1]
        children = "--include-direct-children" in arguments
        status = "draft" if "--get-draft" in arguments else "current"
        key = (page_id, children, status)
        self.calls.append(key)
        return json.loads(json.dumps(self.responses[key]))


class DownloadConfluenceChildrenTests(unittest.TestCase):
    def options(self, output: Path, **overrides) -> mod.DownloadOptions:
        values = dict(
            parent_id="100",
            output_dir=output,
            recursive=False,
            include_drafts=False,
            include_parent=False,
            force=False,
            check_only=True,
            profile="tdd",
        )
        values.update(overrides)
        return mod.DownloadOptions(**values)

    def test_downloads_current_direct_children_and_excludes_drafts(self) -> None:
        responses = {
            ("100", True, "current"): listing_payload(
                "100",
                "TDDs",
                [
                    {"id": "200", "title": "[TDD] Design A", "status": "current", "type": "page"},
                    {"id": "300", "title": "Draft Design", "status": "draft", "type": "page"},
                ],
            ),
            ("200", False, "current"): page_payload("200", "[TDD] Design A"),
        }
        result = mod.run_download(self.options(Path("unused")), FakeRunner(responses))
        self.assertEqual([page.id for page in result.pages], ["200"])
        self.assertIn("# [TDD] Design A", result.markdown_by_page["200"])
        self.assertIn("Confluence source:", result.markdown_by_page["200"])

    def test_recursive_download_includes_descendants_and_drafts_when_requested(self) -> None:
        responses = {
            ("100", True, "current"): listing_payload(
                "100", "TDDs", [{"id": "200", "title": "Parent", "status": "current", "type": "page"}]
            ),
            ("200", True, "current"): listing_payload(
                "200", "Parent", [{"id": "300", "title": "Draft", "status": "draft", "type": "page"}]
            ),
            ("300", True, "draft"): listing_payload("300", "Draft", [], has_more=False),
            ("200", False, "current"): page_payload("200", "Parent"),
            ("300", False, "draft"): page_payload("300", "Draft", status="draft"),
        }
        options = self.options(Path("unused"), recursive=True, include_drafts=True)
        result = mod.run_download(options, FakeRunner(responses))
        self.assertEqual([page.id for page in result.pages], ["200", "300"])
        self.assertIn("status `draft`", result.markdown_by_page["300"])

    def test_has_more_fails_instead_of_silently_writing_partial_results(self) -> None:
        responses = {("100", True, "current"): listing_payload("100", "TDDs", [], has_more=True)}
        with self.assertRaisesRegex(mod.DownloadError, "partial download"):
            mod.run_download(self.options(Path("unused")), FakeRunner(responses))

    def test_write_result_creates_index_and_refuses_overwrite_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "download"
            root = mod.PageSummary("100", "TDDs", "current")
            child = mod.PageSummary("200", "Design A", "current", "100")
            result = mod.DownloadResult(root, [child], {"200": "# Design A\n"}, {"200": []})
            options = self.options(output, check_only=False)
            mod.write_result(result, options)
            self.assertTrue((output / "index.md").exists())
            self.assertTrue((output / "200-design-a.md").exists())
            with self.assertRaisesRegex(mod.DownloadError, "Refusing to overwrite"):
                mod.write_result(result, options)

    def test_host_link_rules_reach_the_converter(self) -> None:
        payload = page_payload(
            "200", "Links", body='<p><a href="https://wiki.example.test/spaces/X">Space</a></p>'
        )
        markdown, _ = mod.convert_page(payload, self.options(Path("unused")))
        self.assertIn("Space (https://wiki.example.test/spaces/X)", markdown)
        options = self.options(Path("unused"), text_only_link_markers=("wiki.example.test/spaces/",))
        markdown, _ = mod.convert_page(payload, options)
        self.assertIn("Space", markdown)
        self.assertNotIn("https://wiki.example.test", markdown.split("Confluence source")[1].split("\n", 1)[1])

    def test_missing_acli_is_reported(self) -> None:
        from unittest import mock

        with mock.patch.object(mod.shutil, "which", return_value=None):
            with self.assertRaisesRegex(mod.DownloadError, "Atlassian CLI .*not installed"):
                mod.run_acli_json(["confluence", "page", "view"])

    def test_storage_macros_are_reported(self) -> None:
        payload = page_payload("200", "Macros", body='<ac:structured-macro ac:name="toc" />')
        markdown, warnings = mod.convert_page(payload, self.options(Path("unused")))
        self.assertIn("# Macros", markdown)
        self.assertTrue(any("storage macros" in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()
