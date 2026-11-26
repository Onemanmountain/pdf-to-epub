"""Reports must not turn overlapping model work into invented quality passes."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from engine.v060.reporting import classify_findings, refresh_saved_report, render_findings
from engine.v060.__main__ import result_summary
from engine.v060.runner import run
from tests.test_v060_runner import fixture


def furniture():
    raw = [dict(task_id="old", source_ids=["s"], status="low_priority_unreviewed")]
    reviewed = dict(tasks=[dict(task_id="old", kinds=["uncertain_furniture"], pages=[0], source_ids=["s"])],
        decisions=[dict(task_id="focused", origin="model", cache_key="receipt", decisions=[
            dict(source_id="s", status="edit", structure=dict(omitted=True))])],
        operations=[dict(kind="review_structure", task_id="focused", source_id="s", field="omitted", new=True)])
    final = dict(blocks=[dict(source_id="s", page=0, order=0, text="页眉", omitted=True)])
    return raw, reviewed, final


class FindingTests(unittest.TestCase):
    def test_applied_furniture_can_retire_stale_notice_without_mutating_evidence(self):
        args = furniture()
        before = copy.deepcopy(args)
        result = classify_findings(*args)
        self.assertEqual(result["summary"]["active_count"], 0)
        row = result["items"][0]
        self.assertEqual(row["category"], "resolved_elsewhere")
        self.assertEqual(row["quality_verdict"], "not_assessed")
        self.assertEqual(row["resolution_evidence"][0]["task_id"], "focused")
        self.assertEqual(args, before)

    def test_overlap_without_complete_applied_evidence_does_not_close(self):
        for mode in ("missing_decision", "missing_operation", "not_omitted", "different_source",
                     "different_issue", "partial_sources", "keep_decision", "rejected"):
            raw, review, final = furniture()
            if mode == "missing_decision":
                review["decisions"] = []
            elif mode == "missing_operation":
                review["operations"] = []
            elif mode == "not_omitted":
                final["blocks"][0]["omitted"] = False
            elif mode == "different_source":
                review["operations"][0]["source_id"] = "other"
            elif mode == "different_issue":
                review["tasks"][0]["kinds"] = ["paragraph_boundary"]
            elif mode == "partial_sources":
                raw[0]["source_ids"].append("missing")
            elif mode == "keep_decision":
                review["decisions"][0]["decisions"][0]["status"] = "keep"
            elif mode == "rejected":
                raw[0].update(status="rejected", origin="model")
            with self.subTest(mode=mode):
                result = classify_findings(raw, review, final)
                self.assertEqual(result["summary"]["active_count"], 1)
                self.assertEqual(result["items"][0]["resolution_evidence"], [])

    def test_contents_subset_retired_but_superset_remains_unresolved(self):
        raw = [dict(kind="contents_like_page", page=2, source_ids=["a"], status="low_priority_unreviewed"),
               dict(kind="contents_like_page", page=2, source_ids=["a", "b"], status="new_after_review")]
        final = dict(blocks=[dict(source_id=s, page=2, order=i, text=s) for i, s in enumerate(["a", "b"])])
        result = classify_findings(raw, {}, final)
        self.assertEqual(result["summary"]["raw_count"], 2)
        self.assertEqual(result["summary"]["active_count"], 1)
        self.assertEqual(result["items"][0]["duplicate_of"], "F002")
        self.assertEqual(result["items"][1]["category"], "new_notice")
        for change in ("different_kind", "different_page", "missing_source"):
            changed = copy.deepcopy(raw)
            if change == "different_kind":
                for row in changed:
                    row["kind"] = "paragraph_boundary"
            elif change == "different_page":
                changed[0]["page"] = 0
            else:
                changed[1]["source_ids"].append("absent")
            self.assertEqual(classify_findings(changed, {}, final)["summary"]["active_count"], 2)

    def test_failure_and_unknown_status_never_disappear(self):
        raw = [dict(status=s, origin="model", reason="preserved") for s in
               ["rejected", "runtime_extension_conflict", "future_status", "uncertain"]]
        result = classify_findings(raw, {}, {})
        self.assertEqual(result["summary"]["active_count"], 4)
        self.assertEqual([r["raw"] for r in result["items"]], raw)

    def test_renderer_escapes_source_table_markup(self):
        raw, review, final = furniture()
        final["blocks"][0]["text"] = "字|<tag>\n文"
        text = render_findings(classify_findings(raw, review, final), "书")
        self.assertIn("字&#124;&lt;tag&gt;<br>文", text)

    def test_daily_run_writes_reports_and_saved_refresh_does_not_touch_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, contract = fixture(root)
            report = run(folder, root / "run", title="试验", contract=contract, make_epub=False)
            self.assertIn("review_summary", result_summary(report, root / "run"))
            human = Path(report["review_report"]["markdown"])
            self.assertTrue(human.is_file())
            before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (root / "run").rglob("*") if p.is_file()}
            findings, paths = refresh_saved_report(root / "run/attempts/000001.json", root / "refresh")
            self.assertEqual(findings["summary"], report["review_summary"])
            self.assertEqual(findings["provenance"]["new_model_calls"], 0)
            self.assertEqual(findings["provenance"]["source_run_version"], report["version"])
            self.assertTrue(Path(paths["json"]).is_file())
            after = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (root / "run").rglob("*") if p.is_file()}
            self.assertEqual(before, after)
            with self.assertRaisesRegex(ValueError, "empty"):
                refresh_saved_report(root / "run/attempts/000001.json", root / "refresh")
            human.with_name("final-plan.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match"):
                refresh_saved_report(root / "run/attempts/000001.json", root / "tampered")


if __name__ == "__main__":
    unittest.main()
