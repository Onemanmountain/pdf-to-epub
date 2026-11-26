import copy
import json
from pathlib import Path
import tempfile
import unittest

import pymupdf

from engine.v050.document import digest, load_document
from engine.v060.augment import augment
from engine.v060.export import render_book, export_book
from engine.v060.local import prepare


def fixture(root):
    source = root / "input"
    extracted = source / "extracted"
    extracted.mkdir(parents=True)
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(source / "original.pdf")
    blocks = [dict(type="text", content=f"原始条目{n}，", bbox=[.1,.1+n*.08,.8,.15+n*.08]) for n in range(8)]
    (extracted / "middle_json.json").write_text(json.dumps(dict(pages=[dict(page_idx=0,blocks=blocks)])), encoding="utf-8")
    (extracted / "markdown.md").write_text("\n\n".join(b["content"] for b in blocks), encoding="utf-8")
    doc = load_document(source)
    image = root / "evidence.png"
    image.write_bytes(b"synthetic-evidence-fixture")
    anchor = lambda n: dict(source_id=doc["blocks"][n]["source_id"], text_sha256=digest(doc["blocks"][n]["text"]))
    items = []
    for n in range(4):
        items.append(dict(evidence_id=f"proof-{n}", origin="assistant_visual_review/manual_original_image",
            reviewer="synthetic reviewer", physical_page=1, bbox=[.1,.15+n*.16,.8,.17+n*.16], literal=f"补行{n}",
            evidence=dict(path=str(image),sha256=digest(image.read_bytes()),audit_reference="synthetic"),
            anchors=dict(after=anchor(n*2),before=anchor(n*2+1)),
            relation=dict(kind="continue" if n<3 else "independent", anchor_source_id=doc["blocks"][n*2]["source_id"],separator="")))
    manifest = dict(schema="v060_manual_augmentation_v1",parent_input_digest=doc["input_digest"],pdf_sha256=doc["input_hashes"]["pdf"],items=items)
    path = root / "augmentation.json"
    return source, doc, path, manifest


def save(path, manifest):
    path.write_text(json.dumps(manifest,ensure_ascii=False), encoding="utf-8")
    return digest(path.read_bytes())


class ManualAugmentationTests(unittest.TestCase):
    def test_origins_and_exact_continuation_spans_survive_actual_epub(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            _, original, path, manifest = fixture(root)
            before=copy.deepcopy(original)
            derived=augment(original,path,save(path,manifest))
            self.assertEqual(original,before)
            self.assertEqual([b for b in derived["blocks"] if not b.get("origin")], original["blocks"])
            plan=prepare(derived)
            markdown,_,ledger=render_book(derived,plan)
            self.assertIn("原始条目0，补行0",markdown)
            self.assertIn("原始条目4，补行2",markdown)
            self.assertEqual(ledger["manual_source_count"],4)
            self.assertEqual(ledger["original_input_digest"],original["input_digest"])
            self.assertEqual(sum(b.get("origin")=="assistant_visual_review/manual_original_image" for b in ledger["blocks"]),4)
            result=export_book(derived,plan,root/"output",title="synthetic derived")
            self.assertTrue(result["package_verified"])
            with self.assertRaisesRegex(ValueError,"twice"):
                augment(derived,path,digest(path.read_bytes()))

    def test_wrong_identity_hash_geometry_anchor_and_duplicate_are_rejected(self):
        mutations=[lambda m:m.update(parent_input_digest="wrong"),
            lambda m:m["items"][0].update(physical_page=True),
            lambda m:m["items"][0].update(bbox=[0,0,float("nan"),1]),
            lambda m:m["items"][0]["anchors"]["after"].update(text_sha256="wrong"),
            lambda m:m["items"][0]["anchors"].update(before=m["items"][1]["anchors"]["before"]),
            lambda m:m["items"][1].update(evidence_id=m["items"][0]["evidence_id"]),
            lambda m:m["items"].pop(),lambda m:m["items"][0]["evidence"].update(sha256="wrong")]
        for mutation in mutations:
            with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as tmp:
                _,original,path,manifest=fixture(Path(tmp))
                mutation(manifest)
                with self.assertRaises(ValueError):
                    augment(original,path,save(path,manifest))

    def test_role_barrier_and_manifest_tampering_block_continuation(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,original,path,manifest=fixture(Path(tmp))
            derived=augment(original,path,save(path,manifest))
            anchor=manifest["items"][0]["anchors"]["after"]["source_id"]
            protected=prepare(derived,structure_overrides={anchor:dict(role="heading",level=1)})
            with self.assertRaisesRegex(ValueError,"protected"):
                render_book(derived,protected)
            path.write_text("{}",encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"changed"):
                render_book(derived,prepare(derived))


if __name__ == "__main__":
    unittest.main()
