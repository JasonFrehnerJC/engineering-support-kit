from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from template_heading_layout import check_heading_layout


class HeadingLayoutTests(unittest.TestCase):
    def check(self, headings):
        return check_heading_layout(
            headings,
            container_headings=("Entries", "Items"),
            direct_heading_patterns=(r"^Item \d+",),
            preamble_headings=("Overview",),
        )

    def test_container_or_direct_headings_are_valid(self):
        for headings in (["Overview", "Entries"], ["Overview", "Item 1"], ["Items"]):
            with self.subTest(headings=headings):
                self.assertEqual(self.check(headings), ())

    def test_content_is_required_and_pattern_matches_from_start(self):
        self.assertEqual(self.check(["Overview", "See Item 1"]), ("missing_content",))

    def test_reports_extra_container_and_late_preamble_in_order(self):
        self.assertEqual(
            self.check(["Item 1", "Overview", "Items", "Entries", "Overview"]),
            ("multiple_containers", "late_preamble"),
        )
