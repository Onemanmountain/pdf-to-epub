import copy
import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

import pymupdf

from engine.v050.document import digest, load_document
from engine.v050.export import inline, _note_text
from engine.v060.layout import load_layout, attach_layout, _layout_text
from engine.v060.local import prepare
from engine.v060.export import render_book
from engine.v060.runner import run, _after_review
from engine.v060.augment import augment

XHTML = "{http://www.w3.org/1999/xhtml}"


def fixture(root, text="开头提问①\n回答的第一段。\n回答的末尾②，但", notes=True):
    folder = root / "input"
    extracted = folder / "extracted"
    extracted.mkdir(parents=True)
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        pdf.save(folder / "original.pdf")
    blocks = [dict(type="paragraph_title", content="章节", level=1, bbox=[.1,.1,.9,.15]),
              dict(type="text", content=text, bbox=[.1,.2,.9,.9])]
    if notes:
        blocks += [dict(type="page_footnote", content="① 第一注。", bbox=[.1,.91,.9,.94]),
                   dict(type="page_footnote", content="② 第二注。", bbox=[.1,.95,.9,.98])]
    pages = [dict(page_idx=0, blocks=blocks), dict(page_idx=1, blocks=[
        dict(type="text", content="后半句继续。", bbox=[.1,.2,.9,.4], continues_prev=True)])]
    (extracted / "middle_json.json").write_text(json.dumps(dict(pages=pages), ensure_ascii=False), encoding="utf-8")
    (extracted / "markdown.md").write_text("# 章节\n\n" + text + "后半句继续。", encoding="utf-8")
    doc = load_document(folder)
    source = doc["blocks"][1]
    image = root / "synthetic-original.png"
    image.write_bytes(b"synthetic original-image evidence fixture")
    boundaries = [dict(offset=i, before=text[:i].rsplit("\n",1)[-1], after=text[i+1:].split("\n",1)[0])
                  for i, char in enumerate(text) if char == "\n"]
    manifest = dict(schema="v060_source_layout_v1", parent_input_digest=doc["input_digest"],
        pdf_sha256=doc["input_hashes"]["pdf"], items=[dict(evidence_id="layout-proof", source_id=source["source_id"],
            source_text_sha256=digest(text), physical_page=1, source_bbox=source["bbox"], breaks=boundaries,
            origin="assistant_visual_review/manual_original_image", reviewer="synthetic image reviewer",
            evidence=dict(path=str(image), sha256=digest(image.read_bytes()), audit_reference="synthetic test"))])
    contract = root / "contract.md"
    contract.write_text("synthetic layout test contract", encoding="utf-8")
    path = root / "layout.json"
    return folder, doc, manifest, path, contract


def save(path, value):
    path.write_text(json.dumps(value,ensure_ascii=False),encoding="utf-8")
    return digest(path.read_bytes())


class SourceLayoutTests(unittest.TestCase):
    def test_multiple_breaks_keep_note_spans_original_text_ids_and_next_page_in_actual_epub(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, doc, manifest, path, contract = fixture(root)
            before = copy.deepcopy(doc)
            report = run(folder, root / "output", title="layout integration", contract=contract,
                layout_decisions=path, layout_decisions_sha256=save(path,manifest), sample_pages=0)
            final = json.loads(Path(report["artifacts"]["final_plan"]).read_text(encoding="utf-8"))
            target = final["blocks"][1]
            self.assertEqual(target["text"], doc["blocks"][1]["text"])
            self.assertEqual(doc,before)
            self.assertEqual(len(target["note_ref_spans"]),2)
            self.assertEqual(report["evaluation_layer"],"F")
            self.assertEqual(report["manual_evidence_summary"]["manual_layout_breaks"],2)
            self.assertTrue(report["package_verified"])
            rows=[]
            with zipfile.ZipFile(report["outputs"]["epub"]) as archive:
                for name in archive.namelist():
                    if name.endswith(".xhtml"):
                        rows.extend(ET.fromstring(archive.read(name)).iter(XHTML+"p"))
            question=next(p for p in rows if "开头提问" in "".join(p.itertext()))
            first=next(p for p in rows if "回答的第一段" in "".join(p.itertext()))
            last=next(p for p in rows if "回答的末尾" in "".join(p.itertext()))
            self.assertIsNot(question,first)
            self.assertIsNot(first,last)
            self.assertEqual([a.get("href") for a in question.iter(XHTML+"a") if a.get("role")=="doc-noteref"],["#fn1"])
            self.assertEqual([a.get("href") for a in last.iter(XHTML+"a") if a.get("role")=="doc-noteref"],["#fn2"])
            self.assertIn("但后半句继续。","".join(last.itertext()))
            ledger=json.loads(Path(report["outputs"]["sources"]).read_text(encoding="utf-8"))
            self.assertEqual({b["source_id"] for b in ledger["blocks"]},{b["source_id"] for b in doc["blocks"]})
            self.assertEqual(ledger["manual_layout_breaks"],2)
            markdown=Path(report["outputs"]["markdown"]).read_text(encoding="utf-8")
            for row in ledger["blocks"]:
                if "span" in row:
                    self.assertEqual(digest(markdown[slice(*row["span"])]),row["rendered_sha256"])

    def test_no_notes_or_augmentation_still_maps_escaped_literals_and_reflowed_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,doc,manifest,path,_=fixture(Path(tmp),text="甲#&\n乙_~\n丙。",notes=False)
            receipt=load_layout(doc,path,save(path,manifest))
            baseline=prepare(doc)
            self.assertNotIn("\n",baseline["blocks"][1]["display_text"])
            planned=attach_layout(doc,baseline,receipt)
            md,_,ledger=render_book(doc,planned)
            self.assertIn("甲\\#&amp;\n\n乙\\_\\~\n\n丙。",md)
            self.assertEqual(planned["blocks"][1]["text"],doc["blocks"][1]["text"])
            with self.assertRaisesRegex(ValueError,"already applied"):
                attach_layout(doc,planned,receipt)
            self.assertEqual(render_book(doc,planned)[0],md,"render is deterministic and never reapplies onto saved output")

    def test_recompute_keeps_layout_but_reviewed_text_changes_reject_stale_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,doc,manifest,path,_=fixture(Path(tmp))
            receipt=load_layout(doc,path,save(path,manifest))
            planned=attach_layout(doc,prepare(doc),receipt)
            reviewed=dict(blocks=copy.deepcopy(planned["blocks"]),operations=[],source_layout=receipt)
            final=_after_review(doc,(),reviewed)
            self.assertEqual(final["source_layout"],receipt)
            self.assertIn("\n\n",render_book(doc,final)[0])
            reviewed["blocks"][1]["text"]="改字"+reviewed["blocks"][1]["text"]
            reviewed["operations"]=[dict(kind="review_text",source_id=doc["blocks"][1]["source_id"])]
            with self.assertRaisesRegex(ValueError,"final source text/location"):
                _after_review(doc,(),reviewed)

    def test_wrong_parent_source_evidence_anchor_offsets_and_duplicate_entries_reject(self):
        mutations=[lambda m:m.update(parent_input_digest="wrong"),
            lambda m:m.update(pdf_sha256="wrong"),
            lambda m:m["items"][0].update(source_text_sha256="wrong"),
            lambda m:m["items"][0].update(physical_page=True),
            lambda m:m["items"][0].update(source_bbox=[.1,.2,float("nan"),.9]),
            lambda m:m["items"][0]["breaks"][0].update(offset=True),
            lambda m:m["items"][0]["breaks"][0].update(offset=1),
            lambda m:m["items"][0]["breaks"][0].update(before="wrong"),
            lambda m:m["items"][0]["breaks"].append(copy.deepcopy(m["items"][0]["breaks"][0])),
            lambda m:m["items"].append(copy.deepcopy(m["items"][0])),
            lambda m:m["items"][0]["evidence"].update(sha256="wrong")]
        for mutate in mutations:
            with self.subTest(mutate=mutate),tempfile.TemporaryDirectory() as tmp:
                _,doc,manifest,path,_=fixture(Path(tmp))
                mutate(manifest)
                with self.assertRaises(ValueError):
                    load_layout(doc,path,save(path,manifest))

    def test_evidence_manifest_and_image_changes_after_attach_reject_at_export(self):
        for changed in ("manifest","image"):
            with self.subTest(changed=changed),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                _,doc,manifest,path,_=fixture(root)
                receipt=load_layout(doc,path,save(path,manifest))
                plan=attach_layout(doc,prepare(doc),receipt)
                (path if changed=="manifest" else root/"synthetic-original.png").write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError,"changed during"):
                    render_book(doc,plan)

    def test_in_memory_receipt_cannot_drop_an_approved_break_while_retaining_manifest_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,doc,manifest,path,_=fixture(Path(tmp))
            receipt=load_layout(doc,path,save(path,manifest))
            receipt["items"][0]["breaks"].pop()
            with self.assertRaisesRegex(ValueError,"bound evidence manifest"):
                attach_layout(doc,prepare(doc),receipt)

    def test_break_inside_protected_sup_or_note_marker_mapping_rejects(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,doc,manifest,path,_=fixture(Path(tmp),text="<sup>①\n</sup>回答",notes=False)
            with self.assertRaisesRegex(ValueError,"protected inline"):
                load_layout(doc,path,save(path,manifest))
        source=dict(text="提问①\n回答",note_ref_spans=[dict(start=2,end=4,literal="①\n",note_id="n")])
        existing=inline(_note_text(source))
        with self.assertRaisesRegex(ValueError,"footnote marker"):
            _layout_text(source,existing,[dict(offset=3,before="提问①",after="回答")])

    def test_layout_binds_original_parent_when_augmented_document_has_a_derived_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            _,doc,manifest,path,_=fixture(root)
            receipt=load_layout(doc,path,save(path,manifest))
            rows=[b for b in doc["blocks"] if b["page"]==0]
            anchor=lambda b:dict(source_id=b["source_id"],text_sha256=digest(b["text"]))
            items=[]
            for i,left in enumerate(rows):
                right=rows[i+1] if i+1<len(rows) else None
                items.append(dict(evidence_id=f"extra-{i}",origin="manual_original_image",reviewer="synthetic",
                    physical_page=1,bbox=[.1,.3+i*.1,.8,.32+i*.1],literal="独立补入"+str(i),
                    evidence=manifest["items"][0]["evidence"],
                    anchors=dict(after=anchor(left),before=anchor(right) if right else None),page_end=right is None,
                    relation=dict(kind="independent")))
            additions=dict(schema="v060_manual_augmentation_v1",parent_input_digest=doc["input_digest"],
                           pdf_sha256=doc["input_hashes"]["pdf"],items=items)
            augment_path=root/"augment.json"
            derived=augment(doc,augment_path,save(augment_path,additions))
            planned=attach_layout(derived,prepare(derived),receipt)
            _,_,ledger=render_book(derived,planned)
            self.assertNotEqual(derived["input_digest"],doc["input_digest"])
            self.assertEqual(ledger["source_layout_parent_input_digest"],doc["input_digest"])
            self.assertEqual(ledger["derived_input_digest"],derived["input_digest"])
            self.assertEqual(ledger["manual_source_count"],4)
            self.assertEqual(ledger["manual_layout_sources"],1)


if __name__=="__main__":
    unittest.main()
