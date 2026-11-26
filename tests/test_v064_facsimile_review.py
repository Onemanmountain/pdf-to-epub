"""The real review loop with a controlled local classifier and a source PDF."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import pymupdf

from engine.v050.document import digest
from engine.v050.review import run_review
from engine.v060.local_protocol import decode, encode
from engine.v060.runtime_review import RuntimeProtocol


class FacsimileReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        pdf_path = self.root / "page.pdf"
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=200, height=300)
            page.insert_text((70, 120), "image fixture")
            pdf.save(pdf_path)
        blocks = [dict(source_id="line", page=0, role="body", text="abc" * 900, bbox=[.2,.3,.6,.5]),
                  dict(source_id="caption", page=0, role="body", text="Caption", bbox=[.3,.6,.5,.7])]
        item = dict(bbox=[.1,.2,.7,.55], source_ids=["line"], loop_source_id="line", caption_source_id="caption")
        self.doc = dict(blocks=blocks, page_count=1, input_digest="test", pdf=str(pdf_path),
                        input_hashes=dict(pdf=digest(pdf_path.read_bytes())))
        self.plan = dict(blocks=blocks, issues=[dict(issue_id="loop", kind="visual_facsimile", reason="extreme loop",
            page=0, source_ids=["line"], severity="high", visual_candidates=dict(kind="facsimile", items=[item]))])

    def review(self, callback, *, local=True):
        self.protocol = RuntimeProtocol(self.doc, self.root / "review")
        return run_review(self.doc, self.plan, self.root / "review", protocol=self.protocol, model="fixture",
                          callback=callback, local_queue=local, sample_pages=0, max_calls=1,
                          per_call_output_tokens=128, max_output_tokens=128)

    def classifier(self, answer):
        def respond(prompt, images, **kwargs):
            self.assertNotIn("abc", prompt)
            self.assertEqual([i["crop_box"] for i in images], [[.1,.2,.7,.55]])
            question, schema, state = encode(prompt)
            self.assertNotIn("abc", question)
            self.assertEqual(set(schema["properties"]), {"classification"})
            return decode(json.dumps({"classification": answer}), state)
        return respond

    def test_only_local_positive_classification_materializes_and_resumes(self):
        first = self.review(self.classifier("handwritten_facsimile"))
        self.assertEqual(first["pending"], [])
        replay = self.review(None)
        self.assertEqual(replay["stats"]["new_calls"], 0)
        doc, _, summary, _, pending = self.protocol.materialize(replay, self.root)
        self.assertEqual(pending, [])
        self.assertEqual(summary["facsimile_regions"], 1)
        item, = doc["facsimiles"]
        self.assertEqual(item["source_ids"], ["line"])
        self.assertEqual(item["caption_source_id"], "caption")
        self.assertEqual(item["evidence"]["sha256"], digest(Path(item["evidence"]["path"]).read_bytes()))
        replay["blocks"][0]["text"] = "changed since review"
        changed, _, _, _, pending = self.protocol.materialize(replay, self.root)
        self.assertNotIn("facsimiles", changed)
        self.assertEqual(pending[0]["status"], "runtime_extension_conflict")

    def test_nonlocal_provider_is_never_asked_even_with_a_cached_positive_answer(self):
        self.review(self.classifier("handwritten_facsimile"))
        callback = Mock()
        reviewed = self.review(callback, local=False)
        callback.assert_not_called()
        self.assertEqual(reviewed["pending"][0]["status"], "local_review_required")
        self.assertEqual(reviewed["decisions"], [])

    def test_negative_classification_preserves_text_and_leaves_loop_pending(self):
        reviewed = self.review(self.classifier("printed_text"))
        self.assertEqual(reviewed["blocks"], self.plan["blocks"])
        self.assertEqual(reviewed["pending"][0]["status"], "uncertain")
        doc, _, _, _, _ = self.protocol.materialize(reviewed, self.root)
        self.assertNotIn("facsimiles", doc)

    def test_positive_handwriting_judgment_on_unbounded_fragment_stays_pending(self):
        self.plan["issues"][0]["visual_candidates"]["items"][0]["extent_uncertain"] = True
        reviewed = self.review(self.classifier("handwritten_facsimile"))
        self.assertEqual(reviewed["stats"]["calls"], 1)
        self.assertEqual(reviewed["pending"][0]["status"], "uncertain")
        evidence = reviewed["decisions"][0]["extensions"]["facsimile_observation"]
        self.assertEqual(evidence["classification"], "handwritten_facsimile")
        doc, _, _, _, _ = self.protocol.materialize(reviewed, self.root)
        self.assertNotIn("facsimiles", doc)

    def test_malformed_or_extended_answer_cannot_replace_source(self):
        response = json.dumps(dict(classification="handwritten_facsimile", bbox=[0,0,1,1]))
        reviewed = self.review(lambda *args, **kwargs: response)
        self.assertEqual(reviewed["pending"][0]["status"], "rejected")
        self.assertEqual(reviewed["decisions"], [])
