#!/usr/bin/env python3
"""Offline walkthrough of the Confluence and Miro tools.

Runs every step against fixtures and writes only to a temporary folder. It
never contacts Confluence, Miro, or `acli`. The three Miro connector calls an
agent would make are replaced by canned answers, marked "AGENT STEP".

    python3 examples/confluence-miro-roundtrip/run_example.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1] / "scripts"
FIXTURES = HERE / "fixtures"
BOARD_URL = "https://miro.com/app/board/uXjVExample=/"
RETURNED_URL = BOARD_URL + "?focusWidget=3458764512345678901"  # canned connector reply


def load(name: str):
    sys.path.insert(0, str(SCRIPTS))  # the downloader imports the converter
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def quiet(function, *args, **kwargs):
    """Run a CLI-style function; return (exit code, captured stdout)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = function(*args, **kwargs)
    return code, out.getvalue()


def run(workdir: Path, log=print) -> dict:
    results: dict = {}
    converter = load("convert_confluence_export")
    downloader = load("download_confluence_children")
    miro = load("miro_mermaid_helper")

    # 1. Confluence export -> Markdown (offline converter).
    export_md = workdir / "export.md"
    code, _ = quiet(converter.main, [str(FIXTURES / "sample-export.html"), "--output", str(export_md), "--report"])
    results["converter"] = {"exit": code, "markdown": export_md.read_text()}
    log(f"1. converter wrote {export_md.name} (exit {code})")

    # 2. Page tree -> Markdown. A fake runner replaces `acli`.
    pages = json.loads((FIXTURES / "pages.json").read_text())

    def fake_acli(arguments):
        return json.loads(json.dumps(pages[arguments[arguments.index("--id") + 1]]))

    options = downloader.DownloadOptions(
        parent_id="100", output_dir=workdir / "pages", recursive=False, include_drafts=False,
        include_parent=False, force=False, check_only=False, profile="tdd",
    )
    result = downloader.run_download(options, fake_acli)
    downloader.write_result(result, options)
    results["downloader"] = sorted(p.name for p in (workdir / "pages").iterdir())
    log(f"2. downloader wrote {results['downloader']}")

    # 3. Miro helper. Selection is by heading; --index 1 would work too.
    design = workdir / "design.md"
    design.write_text((FIXTURES / "design.md").read_text())
    helper = ["--heading", "Runtime Flow"]
    _, check_out = quiet(miro.main, ["check", str(design), *helper])
    source_hash = json.loads(check_out)["sourceSha256"]
    _, prepare_out = quiet(miro.main, ["prepare", str(design), *helper, "--board-url", BOARD_URL])
    create_packet = json.loads(prepare_out)
    results["create_packet"] = create_packet
    log("3a. prepare -> create packet; AGENT STEP: pass packet['svg'] to canvas_create_from_svg")
    log(f"3b. AGENT STEP returns {RETURNED_URL} (canned here)")
    quiet(miro.main, ["bind", str(design), *helper, "--miro-url", RETURNED_URL, "--write",
                      "--record-sync", "--source-sha256", source_hash])
    log("3c. bind --write recorded the widget and the source hash")
    _, prepare_out = quiet(miro.main, ["prepare", str(design), *helper, "--live-svg",
                                       str(FIXTURES / "live-snapshot.svg")])
    results["update_packet"] = json.loads(prepare_out)
    log("3d. prepare --live-svg -> update packet; AGENT STEP: pass it to canvas_update_from_svg")
    _, inspect_out = quiet(miro.main, ["inspect", str(design)])
    results["inspect"] = json.loads(inspect_out)

    # 4. Markdown -> Confluence storage (needs the optional Markdown package).
    try:
        renderer = load("markdown_to_confluence_storage")
        storage = renderer.render_storage(design.read_text())
    except ImportError:
        storage = None
        log("4. skipped: install Markdown==3.8.2 to run the renderer")
    else:
        (workdir / "design.storage.xml").write_text(storage)
        log("4. renderer wrote design.storage.xml")
    results["storage"] = storage
    results["bound_markdown"] = design.read_text()
    return results


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="confluence-miro-") as folder:
        run(Path(folder))
        print("Everything above ran offline; the temporary folder has been removed.")
