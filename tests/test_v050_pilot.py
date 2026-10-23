"""Offline pilot labels must not turn markup or geometric matches into OCR truth."""
import unittest
from scripts.v050_pilot import BOOKS, category, changes, choose_pages, records

class PilotComparisonTests(unittest.TestCase):
    def test_locked_random_split_is_disjoint_and_reproducible(self):
        for key, count in (("long", 250), ("art", 200)):
            spec = BOOKS[key]
            first = choose_pages(count, spec["challenge"], spec["seed"])
            self.assertEqual(first, choose_pages(count, spec["challenge"], spec["seed"]))
            self.assertEqual(len({r["physical_page"] for r in first}), 10)
            self.assertEqual(sum(r["split"] == "holdout" for r in first), 3)
            self.assertTrue(all(r["selection"] == "fixed_random" for r in first if r["split"] == "holdout"))

    def test_serialization_and_spacing_are_not_substantive_glyph_edits(self):
        self.assertEqual(category("①", "[^23]: "), "footnote_markup")
        self.assertEqual(category("", "\n- "), "layout_markup")
        self.assertEqual(category("甲\n乙", "甲乙"), "whitespace_only")
        self.assertEqual(category(":", "："), "punctuation_or_whitespace")
        self.assertEqual(category("甲", "乙"), "glyph_or_representation_candidate")

    def test_candidate_is_not_a_claim_of_truth_and_keeps_exact_offsets(self):
        rows = changes("Alpha One", "Alpha Two")
        for row in rows:
            a, b = row["old_span"]
            x, y = row["new_span"]
            self.assertEqual("Alpha One"[a:b], row["old"])
            self.assertEqual("Alpha Two"[x:y], row["new"])
            self.assertEqual(row["status"], "unverified_diff_not_error_truth")

    def test_unowned_heading_stays_visible_but_is_not_an_aligned_output(self):
        raw = [dict(type="header", bbox=[.1, .2, .4, .3], content="Title")]
        accepted = [dict(source_id="s", page=0, type="header", role="heading", bbox=[.1, .2, .4, .3], state="unresolved", span=None)]
        original, final, candidates = records(raw, accepted, "", "")
        self.assertEqual(original[0]["text"], "Title")
        self.assertIsNone(final[0]["text"])
        self.assertFalse(candidates)

    def test_nested_contents_lines_are_visible_without_invented_glyphs(self):
        raw = [dict(type="index", bbox=[0,0,1,1], content=[
            dict(content=[dict(content="One 1")]), dict(content=[dict(content="Two 2")])])]
        original, _, _ = records(raw, [], "", "")
        self.assertEqual(original[0]["text"], "One 1Two 2")
        self.assertEqual(original[0]["display_text"], "One 1\nTwo 2")
        self.assertEqual(original[0]["raw_content"], raw[0]["content"])

if __name__ == "__main__":
    unittest.main()

