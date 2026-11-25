from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from template_heading_layout import check_heading_layout, check_heading_order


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


class HeadingOrderTests(unittest.TestCase):
    def test_reports_missing_order_and_early_tail_together(self):
        self.assertEqual(
            check_heading_order(
                ["Notes", "Body", "Intro", "Notes", "Appendix"],
                ("Intro", "Missing", "Body"),
                optional_tail=("Appendix", "Notes"),
            ),
            (("Missing",), True, ("Notes",)),
        )

    def test_tail_check_requires_a_present_required_heading(self):
        self.assertEqual(
            check_heading_order(["Notes"], ("Intro",), optional_tail=("Notes",)),
            (("Intro",), False, ()),
        )

    def test_tail_must_follow_every_required_heading_even_out_of_order(self):
        self.assertEqual(
            check_heading_order(["Body", "Notes", "Intro"], ("Intro", "Body"), optional_tail=("Notes",)),
            ((), True, ("Notes",)),
        )

    def test_first_occurrences_determine_order(self):
        self.assertEqual(
            check_heading_order(["Intro", "Body", "Intro", "Notes"], ("Intro", "Body")),
            ((), False, ()),
        )
