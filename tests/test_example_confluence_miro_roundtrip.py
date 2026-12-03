from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "confluence-miro-roundtrip"
sys.path.insert(0, str(EXAMPLE))
import run_example  # noqa: E402


class ConfluenceMiroRoundtripExampleTests(unittest.TestCase):
    def test_example_runs_every_step(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            results = run_example.run(Path(folder), log=lambda *_: None)

        self.assertEqual(results["converter"]["exit"], 0)
        self.assertIn("| Retry budget | 3 |", results["converter"]["markdown"])
        self.assertEqual(results["downloader"], ["200-widget-service-design.md", "index.md"])
        self.assertEqual(results["create_packet"]["operation"], "create")
        self.assertIn('data-type="diagram"', results["create_packet"]["svg"])
        self.assertEqual(results["update_packet"]["operation"], "update")
        self.assertIs(results["update_packet"]["sourceMatchesLive"], False)
        binding, = results["inspect"]["bindings"].values()
        self.assertEqual(binding["syncStatus"], "current")
        self.assertIn("confluence:omit:start", results["bound_markdown"])

    def test_renderer_embeds_board_and_drops_source(self) -> None:
        try:
            import markdown  # noqa: F401
        except ImportError:
            self.skipTest("optional Markdown package is not installed")
        with tempfile.TemporaryDirectory() as folder:
            storage = run_example.run(Path(folder), log=lambda *_: None)["storage"]
        self.assertIn("focusWidget=3458764512345678901", storage)
        self.assertIn('data-card-appearance="embed"', storage)
        self.assertNotIn("flowchart", storage)
        self.assertIn('ac:name="toc"', storage)


if __name__ == "__main__":
    unittest.main()
