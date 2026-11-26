import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pymupdf

from engine.v050.document import load_document
from engine.v050.review import plan_tasks
from engine.v060.local import prepare
from engine.v060.runner import _after_review, run
from tests.test_v060_local import block, document


def fixture(root, damaged=False):
    folder = root / "input"
    extracted = folder / "extracted"
    extracted.mkdir(parents=True)
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(folder / "original.pdf")
    body = ("�" if damaged else "原") + "始正文①。"
    raw = dict(pages=[dict(page_idx=0, blocks=[
        dict(type="paragraph_title", content="试验标题", bbox=[.15,.2,.85,.25], level=1),
        dict(type="text", content=body, bbox=[.15,.3,.85,.7]),
        dict(type="page_footnote", content="① 注释原文。", bbox=[.15,.8,.85,.85])])])
    (extracted / "middle_json.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    (extracted / "markdown.md").write_text("# 试验标题\n\n" + body + "\n\n① 注释原文。", encoding="utf-8")
    contract = root / "contract.md"
    contract.write_text("Synthetic test contract, not the acceptance labels.", encoding="utf-8")
    return folder, contract


class OfflineRunnerTests(unittest.TestCase):
    def test_actual_epub_and_receipt_have_sources_dependencies_contract_and_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, contract = fixture(root)
            result = run(folder, root / "output", title="试验", contract=contract)
            self.assertTrue(result["package_verified"])
            self.assertTrue(Path(result["outputs"]["epub"]).is_file())
            self.assertEqual(result["outputs"]["note_count"], 1)
            self.assertEqual(result["evaluation_layer"], "A")
            self.assertEqual(result["review_origins"], {"manual": 0, "model": 0})
            self.assertTrue(result["identity"]["input_hashes"]["middle"])
            self.assertTrue(result["identity"]["acceptance_contract"]["sha256"])
            self.assertTrue(result["identity"]["pandoc"]["sha256"])
            self.assertIn("engine/v060/runner.py", result["identity"]["dependencies"]["files"])
            self.assertEqual(result["costs"]["human_review_seconds"], "unknown")
            self.assertFalse(result["original_image_transcription_verified"])

    def test_failed_export_is_retained_and_configuration_mismatch_does_not_overwrite_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, contract = fixture(root)
            destination = root / "output"
            with patch("engine.v060.runner.export_book", side_effect=RuntimeError("synthetic export failure")):
                with self.assertRaisesRegex(RuntimeError, "synthetic export failure"):
                    run(folder, destination, title="试验", contract=contract, make_epub=False)
            first = json.loads((destination / "attempts/000001.json").read_text(encoding="utf-8"))
            self.assertEqual(first["status"], "failed")
            self.assertGreaterEqual(first["elapsed_seconds"], 0)
            result = run(folder, destination, title="试验", contract=contract, make_epub=False)
            self.assertIn("complete", result["status"])
            original_receipt = (destination / "job.json").read_bytes()
            with self.assertRaisesRegex(ValueError, "identity differs"):
                run(folder, destination, title="试验", contract=contract, make_epub=False, passes="printed_toc")
            self.assertEqual((destination / "job.json").read_bytes(), original_receipt)
            self.assertEqual(json.loads((destination / "attempts/000001.json").read_text(encoding="utf-8")), first)
            self.assertEqual(len(list((destination / "attempts").glob("*.json"))), 3)
            failed_report = Path(first["artifacts"]) / "job.json"
            self.assertEqual(json.loads(failed_report.read_text(encoding="utf-8"))["status"], "failed")
            self.assertTrue((Path(first["artifacts"]) / "final-plan.json").is_file())
            self.assertIn("final-plan.json", first["artifact_sha256"])
            self.assertNotEqual(Path(result["artifacts"]["directory"]), Path(first["artifacts"]))

    def test_manual_review_is_recorded_separately_without_api_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, contract = fixture(root, damaged=True)
            source = load_document(folder)
            prepared = prepare(source)
            task = next(t for t in plan_tasks(source, prepared, 0) if t["kind"] == "damaged_text")
            response = dict(decisions=[dict(source_id=sid, status="edit", edits=[dict(old="�", new="原")],
                structure=None, reason="Synthetic evidence fixture.") for sid in task["source_ids"]], systemic=None)
            manual = {task["task_id"]: dict(reviewer="test-human", evidence="Synthetic original-image test receipt.", response=response)}
            result = run(folder, root / "manual", title="试验", contract=contract, make_epub=False, manual_decisions=manual)
            self.assertEqual(result["evaluation_layer"], "F")
            self.assertEqual(result["review_origins"], {"manual": 1, "model": 0})
            self.assertEqual(result["stages"]["review"]["new_calls"], 0)
            final = json.loads(Path(result["artifacts"]["final_plan"]).read_text(encoding="utf-8"))
            self.assertTrue(any(op.get("origin") == "manual" for op in final["operations"]))

    def test_after_review_replays_selected_pass_and_reviewed_override_last(self):
        source = document([block("chapter", 2, 0, "paragraph_title", "章节", level=1),
            block("one", 2, 1, text="其一", box=(.44,.3,.56,.33)),
            block("two", 3, 0, "paragraph_title", "其二", (.44,.3,.56,.33), level=2),
            block("three", 4, 0, "paragraph_title", "其三", (.44,.3,.56,.33), level=2)])
        initial = prepare(source, ("ordinal_headings",))
        reviewed = dict(blocks=copy.deepcopy(initial["blocks"]), operations=[dict(kind="review_structure",
            source_id="three", field="level", new=3, origin="manual")])
        final = _after_review(source, ("ordinal_headings",), reviewed)
        self.assertEqual(final["blocks"][1]["role"], "heading")
        self.assertEqual(final["blocks"][-1]["level"], 3)


if __name__ == "__main__":
    unittest.main()
