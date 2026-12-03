from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "confluence-tdd-flow"
sys.path.insert(0, str(EXAMPLE))
import flow  # noqa: E402

BOARD = "https://miro.com/app/board/uXjVExample=/"
TITLE = "Notification Service Technical Design"
SECRET = "s3cret-token-value"
SITE = "example.atlassian.net"


class FakeConfluence:
    """A stateful stand-in for the tenant-info endpoint and the v2 pages API."""

    def __init__(self, *, status="draft", title=TITLE, version=1, existing=True) -> None:
        self.pages = {"444": {"id": "444", "status": "current", "title": "TDD Template", "spaceId": "98765",
                              "version": {"number": 7}, "body": {"storage": {"value": "<p>parent</p>"}}}}
        if existing:
            self.pages["555"] = {"id": "555", "status": status, "title": title, "spaceId": "98765",
                                 "version": {"number": version}, "body": {"storage": {"value": "<p>stub</p>"}}}
        self.calls: list = []
        self.fail_put = None
        self.mangle = False  # return a body that dropped its structure after a write
        self.edit_between_reads = False
        self._reads = 0

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if url.endswith("/_edge/tenant_info"):
            assert "Authorization" not in headers
            return 200, json.dumps({"cloudId": "cloud-123"})
        prefix = "https://api.atlassian.com/ex/confluence/cloud-123/wiki/api/v2/pages"
        assert url.startswith(prefix), url
        assert headers["Authorization"].startswith("Basic ")
        if method == "POST":
            payload = json.loads(body)
            self.pages["555"] = {"id": "555", "status": payload["status"], "title": payload["title"],
                                 "spaceId": payload["spaceId"], "parentId": payload["parentId"],
                                 "version": {"number": 1}, "body": {"storage": {"value": payload["body"]["value"]}}}
            return 200, json.dumps(self.pages["555"])
        page_id = url[len(prefix) + 1:].split("?")[0]
        if page_id not in self.pages:
            return 404, json.dumps({"errors": [{"status": 404, "code": "NOT_FOUND"}]})
        page = self.pages[page_id]
        if method == "GET":
            self._reads += 1
            if page_id == "555":
                assert "get-draft=true" in url and "body-format=storage" in url
                if self.edit_between_reads and self._reads == 2:
                    page["body"]["storage"]["value"] = "<p>someone else edited</p>"
            return 200, json.dumps(page)
        if self.fail_put:
            return self.fail_put
        payload = json.loads(body)
        page["body"]["storage"]["value"] = "<p>mangled</p>" if self.mangle else payload["body"]["value"]
        return 200, json.dumps(page)

    def puts(self):
        return [c for c in self.calls if c[0] == "PUT"]

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


def fake_acli(arguments):
    if arguments[:3] == ["confluence", "auth", "status"]:
        return 0, "Authenticated"
    raise AssertionError(arguments)


def needs_markdown(test):
    try:
        import markdown  # noqa: F401
    except ImportError:
        return unittest.skip("optional Markdown package is not installed")(test)
    return test


class ConfluenceTddFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)
        self.tdd = self.root / "tdd.md"
        self.lines: list = []
        self.tokens: list = []

    def services(self, confluence=None, acli=fake_acli):
        def token_source(email, service):
            self.tokens.append((email, service))
            return SECRET
        return flow.Services(acli=acli, sender=confluence or FakeConfluence(), token_source=token_source,
                             env={}, out=self.lines.append)

    def run_flow(self, argv, confluence=None, acli=fake_acli):
        self.lines.clear()
        code = flow.main(argv, self.services(confluence, acli))
        return code, "\n".join(self.lines)

    def api(self, command, *extra):
        return [command, str(self.tdd), "--site", SITE, "--email", "me@example.com",
                "--backup-dir", str(self.root / "backup"), *extra]

    def prepare_document(self, *, miro=True) -> None:
        self.assertEqual(self.run_flow(["draft", "--output", str(self.tdd)])[0], 0)
        self.assertEqual(self.run_flow(["bind-page", str(self.tdd), "--page-id", "555", "--title", TITLE])[0], 0)
        if not miro:
            return
        _, text = self.run_flow(["miro-prepare", str(self.tdd)])
        for number, packet in enumerate(json.loads(text)["packets"], 1):  # the agent step, canned
            url = f"{BOARD}?focusWidget=34587645123456789{number:02d}"
            self.assertEqual(self.run_flow(["miro-bind", str(self.tdd), "--heading", packet["heading"],
                                            "--miro-url", url])[0], 0)

    # Steps 1-6 ---------------------------------------------------------------

    def test_login_reports_signed_out_without_running_login(self) -> None:
        code, text = self.run_flow(["login"], acli=lambda a: (1, "unauthorized"))
        self.assertEqual(code, 1)
        self.assertIn("acli confluence auth login", text)

    def test_download_passes_flags_to_the_downloader(self) -> None:
        calls: list = []
        original = flow.downloader.main
        flow.downloader.main = lambda argv: calls.append(list(argv)) or 0
        try:
            code, _ = self.run_flow(["download", "100", "--output", "out", "--recursive", "--check"])
        finally:
            flow.downloader.main = original
        self.assertEqual(code, 0)
        self.assertEqual(calls, [["100", "--output", "out", "--recursive", "--check", "--profile", "tdd"]])

    def test_draft_does_not_overwrite_and_binding_is_written_after_the_title(self) -> None:
        self.prepare_document(miro=False)
        self.assertEqual(self.run_flow(["draft", "--output", str(self.tdd)])[0], 1)
        text = self.tdd.read_text()
        self.assertTrue(text.startswith(f'# {TITLE}\n\n<!-- confluence:page: id="555" title="{TITLE}" status="draft" -->\n'))
        self.assertEqual(flow.parse_binding(text)["id"], "555")

    @needs_markdown
    def test_miro_prepare_lists_every_diagram_and_binding_wraps_source(self) -> None:
        self.prepare_document()
        self.assertEqual(self.tdd.read_text().count("confluence:omit:start"), 4)  # 3 diagrams + notes

    @needs_markdown
    def test_render_embeds_boards_and_drops_source_and_binding(self) -> None:
        self.prepare_document()
        out = self.root / "body.xml"
        self.assertEqual(self.run_flow(["render", str(self.tdd), "--output", str(out)])[0], 0)
        storage = out.read_text()
        self.assertEqual(storage.count('data-card-appearance="embed"'), 3)
        for hidden in ("flowchart", "sequenceDiagram", "stateDiagram", "never reaches", "confluence:page"):
            self.assertNotIn(hidden, storage)
        for macro in ("toc", "expand", "note", "info"):
            self.assertIn(f'ac:name="{macro}"', storage)

    # Step 8: the guarded draft write -----------------------------------------

    @needs_markdown
    def test_read_draft_is_read_only_and_saves_a_backup(self) -> None:
        self.prepare_document()
        fake = FakeConfluence()
        code, text = self.run_flow(self.api("read-draft"), fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.puts(), [])
        self.assertIn("Guards passed", text)
        self.assertTrue((self.root / "backup" / "confluence-draft-555-before.json").exists())

    @needs_markdown
    def test_push_is_a_dry_run_by_default(self) -> None:
        self.prepare_document()
        fake = FakeConfluence()
        code, text = self.run_flow(self.api("push"), fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.puts(), [])
        self.assertIn("Dry run", text)
        self.assertIn("Markdown changed since last push: unknown", text)

    @needs_markdown
    def test_push_writes_draft_verifies_and_records_the_push(self) -> None:
        self.prepare_document()
        fake = FakeConfluence()
        code, text = self.run_flow(self.api("push", "--yes"), fake)
        self.assertEqual(code, 0, text)
        (_, url, headers, body), = fake.puts()
        payload = json.loads(body)
        self.assertEqual(payload["status"], "draft")
        self.assertEqual(payload["version"]["number"], 1)
        self.assertEqual(payload["spaceId"], "98765")
        self.assertEqual(payload["title"], TITLE)
        self.assertIn("Published: no", text)
        self.assertIn("Miro embed", text)
        self.assertEqual(self.tokens[0], ("me@example.com", flow.KEYCHAIN_SERVICE))
        self.assertTrue(flow.parse_binding(self.tdd.read_text())["lastPushedSha256"])
        # The token is used only in the Authorization header: never printed or saved.
        self.assertNotIn(SECRET, text)
        for path in (self.root / "backup").iterdir():
            self.assertNotIn(SECRET, path.read_text())
        # Recording the push does not change what the next dry run compares.
        _, text = self.run_flow(self.api("push"), FakeConfluence())
        self.assertIn("Markdown changed since last push: no", text)

    @needs_markdown
    def test_guard_mismatches_stop_before_any_write(self) -> None:
        for label, fake in (("title", FakeConfluence(title="Another page")),
                            ("status", FakeConfluence(status="current")),
                            ("version", FakeConfluence(version=3))):
            with self.subTest(label):
                self.prepare_document(miro=False) if not self.tdd.exists() else None
                code, _ = self.run_flow(self.api("push", "--yes"), fake)
                self.assertEqual(code, 1)
                self.assertEqual(fake.puts(), [])

    @needs_markdown
    def test_a_draft_changed_between_reads_is_not_overwritten(self) -> None:
        self.prepare_document()
        fake = FakeConfluence()
        fake.edit_between_reads = True
        code, _ = self.run_flow(self.api("push", "--yes"), fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.puts(), [])

    @needs_markdown
    def test_rejected_write_is_reported_and_not_recorded(self) -> None:
        self.prepare_document()
        fake = FakeConfluence()
        fake.fail_put = (400, "DRAFT pages do not support multiple versions")
        before = self.tdd.read_text()
        code, _ = self.run_flow(self.api("push", "--yes"), fake)
        self.assertEqual(code, 1)
        self.assertEqual(self.tdd.read_text(), before)

    @needs_markdown
    def test_failed_verification_is_not_recorded(self) -> None:
        self.prepare_document()
        fake = FakeConfluence()
        fake.mangle = True
        before = self.tdd.read_text()
        code, _ = self.run_flow(self.api("push", "--yes"), fake)
        self.assertEqual(code, 1)
        self.assertEqual(self.tdd.read_text(), before)

    def test_a_published_page_binding_is_refused(self) -> None:
        self.prepare_document(miro=False)
        self.tdd.write_text(self.tdd.read_text().replace('status="draft"', 'status="current"'))
        fake = FakeConfluence(status="current")
        code, _ = self.run_flow(self.api("push", "--yes"), fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.calls, [])

    def test_miro_prepare_hands_off_board_creation_without_a_board_url(self) -> None:
        self.prepare_document(miro=False)
        _, text = self.run_flow(["miro-prepare", str(self.tdd), "--board-name", "My Board"])
        handoff = json.loads(text)
        self.assertEqual(handoff["board"], {"create": {"name": "My Board", "tool": "board_create"}})
        self.assertEqual([p["heading"] for p in handoff["packets"]],
                         ["System Context", "Delivery Sequence", "Message States"])
        self.assertTrue(all("<svg" in p["packet"]["svg"] for p in handoff["packets"]))
        _, text = self.run_flow(["miro-prepare", str(self.tdd), "--board-url", BOARD])
        self.assertEqual(json.loads(text)["board"], {"existing": BOARD})

    def create_args(self, *extra):
        return self.api("create-draft", "--parent-id", "444", "--title", "Throwaway", *extra)

    def test_create_draft_is_a_dry_run_by_default(self) -> None:
        self.assertEqual(self.run_flow(["draft", "--output", str(self.tdd)])[0], 0)
        fake = FakeConfluence(existing=False)
        code, text = self.run_flow(self.create_args(), fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.posts(), [])
        self.assertIn("Dry run", text)
        self.assertNotIn("confluence:page", self.tdd.read_text())

    @needs_markdown
    def test_create_draft_then_push_to_it(self) -> None:
        self.assertEqual(self.run_flow(["draft", "--output", str(self.tdd)])[0], 0)
        fake = FakeConfluence(existing=False)
        code, text = self.run_flow(self.create_args("--yes"), fake)
        self.assertEqual(code, 0, text)
        (_, _, _, body), = fake.posts()
        payload = json.loads(body)
        self.assertEqual((payload["status"], payload["parentId"], payload["spaceId"]), ("draft", "444", "98765"))
        self.assertEqual(flow.parse_binding(self.tdd.read_text()),
                         {"id": "555", "title": "Throwaway", "status": "draft"})
        self.assertEqual(self.run_flow(self.create_args("--yes"), fake)[0], 1)  # already bound
        code, text = self.run_flow(self.api("push", "--yes"), fake)
        self.assertEqual(code, 0, text)
        self.assertEqual(len(fake.puts()), 1)
        self.assertEqual(fake.pages["555"]["status"], "draft")

    def test_a_missing_parent_names_the_failed_call(self) -> None:
        self.assertEqual(self.run_flow(["draft", "--output", str(self.tdd)])[0], 0)
        fake = FakeConfluence(existing=False)
        del fake.pages["444"]
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_flow(self.create_args("--yes"), fake)
        self.assertEqual(code, 1)
        self.assertIn("GET pages/444 returned HTTP 404", err.getvalue())
        self.assertIn("page id is wrong", err.getvalue())
        self.assertNotIn(SECRET, err.getvalue())
        self.assertEqual(fake.posts(), [])

    def test_create_draft_checks_the_parent(self) -> None:
        self.assertEqual(self.run_flow(["draft", "--output", str(self.tdd)])[0], 0)
        fake = FakeConfluence(existing=False)
        code, _ = self.run_flow(self.create_args("--yes", "--parent-title", "Wrong Parent"), fake)
        self.assertEqual(code, 1)
        fake.pages["444"]["status"] = "draft"
        code, _ = self.run_flow(self.create_args("--yes"), fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.posts(), [])

    def page_acli(self, calls):
        page = {"id": "200", "title": "Widget Service Design", "status": "current",
                "body": {"storage": {"value": "<h2>Overview</h2><p>Stores widgets.</p>"}},
                "_links": {"base": "https://example.atlassian.net/wiki", "webui": "/pages/200"}}

        def acli(arguments):
            calls.append(list(arguments))
            return 0, json.dumps(page)
        return acli

    def test_download_page_writes_only_that_page(self) -> None:
        calls: list = []
        out = self.root / "pages"
        url = "https://example.atlassian.net/wiki/spaces/KEY/pages/200/Widget+Service+Design"
        code, text = self.run_flow(["download-page", url, "--output", str(out)], acli=self.page_acli(calls))
        self.assertEqual(code, 0, text)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["200-widget-service-design.md"])
        markdown = (out / "200-widget-service-design.md").read_text()
        self.assertIn("Stores widgets.", markdown)
        self.assertIn("Confluence source", markdown)
        self.assertEqual(calls, [["confluence", "page", "view", "--id", "200", "--json", "--body-format", "storage"]])
        self.assertEqual(self.run_flow(["download-page", "200", "--output", str(out)], acli=self.page_acli([]))[0], 1)
        self.assertEqual(self.run_flow(["download-page", "200", "--output", str(out), "--force"],
                                       acli=self.page_acli([]))[0], 0)

    def test_download_page_draft_and_check(self) -> None:
        calls: list = []
        out = self.root / "pages"
        code, text = self.run_flow(["download-page", "200", "--output", str(out), "--draft", "--check"],
                                   acli=self.page_acli(calls))
        self.assertEqual(code, 0, text)
        self.assertFalse(out.exists())
        self.assertIn("Check only", text)
        self.assertIn("--get-draft", calls[0])
        self.assertIn("draft", calls[0])

    def test_download_page_rejects_a_bad_page_argument(self) -> None:
        self.assertEqual(self.run_flow(["download-page", "not-a-page"], acli=self.page_acli([]))[0], 1)

    def test_missing_keychain_entry_stops(self) -> None:
        self.prepare_document(miro=False)

        def no_token(email, service):
            raise flow.FlowError("No Keychain entry")

        svc = flow.Services(acli=fake_acli, sender=FakeConfluence(), token_source=no_token, env={}, out=lambda *_: None)
        self.assertEqual(flow.main(self.api("read-draft"), svc), 1)


if __name__ == "__main__":
    unittest.main()
