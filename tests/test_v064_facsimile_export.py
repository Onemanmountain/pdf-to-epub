import copy
import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

import pymupdf

from engine.v050.document import digest, load_document
from engine.v050.review import run_review
from engine.v060.export import export_book, render_book
from engine.v060.local import prepare
from engine.v060.local_protocol import decode, encode
from engine.v060.runner import _after_review
from engine.v060.runtime_review import RuntimeProtocol


def fixture(root):
    extracted = root / "extracted"
    extracted.mkdir()
    pdf_path = root / "scan.pdf"
    box = [.2, .25, .8, .65]
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=240, height=420)
        page.draw_line((77, 120), (145, 188), color=(0, 0, 0), width=3)
        pdf.save(pdf_path)
        crop = pymupdf.Rect(48, 105, 192, 273)
        evidence_path = root / "review.png"
        page.get_pixmap(clip=crop).save(evidence_path)
        pixels = page.get_pixmap(clip=crop, matrix=pymupdf.Matrix(300/72, 300/72)).tobytes("png")
    blocks = [
        dict(type="paragraph_title", level=1, bbox=[.1,.08,.5,.11], content="正常章名"),
        dict(type="text", bbox=[.1,.14,.9,.2], content="前面的正文。"),
        dict(type="paragraph_title", level=2, bbox=[.35,.27,.65,.3], content="伪造章名"),
        dict(type="text", bbox=[.24,.34,.75,.6], content="错误循环文字" * 30),
        dict(type="text", bbox=[.36,.7,.62,.75], content="信件原稿"),
        dict(type="text", bbox=[.1,.8,.9,.88], content="后面的正文。"),
    ]
    (extracted / "middle.json").write_text(json.dumps(dict(pages=[dict(page_idx=0, blocks=blocks)])), encoding="utf-8")
    (extracted / "markdown.md").write_text("\n\n".join(b["content"] for b in blocks), encoding="utf-8")
    document = load_document(root)
    plan = prepare(document)
    members = document["blocks"][2:4]
    ids = [b["source_id"] for b in members]
    image_hash = digest(evidence_path.read_bytes())
    document["facsimiles"] = [dict(classification="handwritten_facsimile", physical_page=1, bbox=box,
        source_ids=ids, source_text_sha256={b["source_id"]: digest(b["text"]) for b in members},
        loop_source_id=ids[-1], caption_source_id=document["blocks"][4]["source_id"],
        evidence=dict(path=str(evidence_path), sha256=image_hash),
        runtime_provenance=dict(origin="runtime_model", physical_page=1, pdf_sha256=document["input_hashes"]["pdf"],
                                image_sha256=image_hash, crop_box=box))]
    return document, plan, pixels


class FacsimileExportTests(unittest.TestCase):
    def test_caption_continuation_survives_conflicting_figure_and_exports(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            doc, plan, _ = fixture(root)
            figure, = doc.pop("facsimiles")
            after, before = [row["source_id"] for row in doc["blocks"][4:6]]
            plan["issues"] = [
                dict(issue_id="image", kind="visual_facsimile", page=0, source_ids=figure["source_ids"],
                     severity="high", reason="loop", visual_candidates=dict(kind="facsimile", items=[figure])),
                dict(issue_id="line", kind="visual_missing", page=0, source_ids=[after,before], severity="high",
                     reason="missing line", visual_candidates=dict(kind="missing", items=[
                        dict(bbox=[.36,.76,.62,.78], after=after, before=before)])),
            ]

            def answers(prompt, images, **kwargs):
                _, _, state = encode(prompt)
                answer = (dict(classification="handwritten_facsimile") if state["kind"] == "facsimile"
                          else dict(literal="第二行", continues_previous=True, uncertain=False))
                return decode(json.dumps(answer), state)

            runtime = RuntimeProtocol(doc, root / "review")
            reviewed = run_review(doc, plan, root / "review", protocol=runtime, model="fixture",
                                  callback=answers, local_queue=True, sample_pages=0, max_calls=2,
                                  per_call_output_tokens=128, max_output_tokens=256)
            self.assertEqual(reviewed["pending"], [])
            derived, layout, summary, _, pending = runtime.materialize(reviewed, root)
            self.assertEqual(summary["facsimile_regions"], 0)
            self.assertEqual(summary["added_sources"], 1)
            self.assertEqual([p["status"] for p in pending], ["runtime_extension_conflict"])
            out = export_book(derived, _after_review(derived, (), reviewed, layout), root / "out", title="图注续行")
            with zipfile.ZipFile(out["epub"]) as archive:
                text = "".join("".join(ET.fromstring(archive.read(n)).itertext())
                               for n in archive.namelist() if n.endswith(".xhtml"))
            self.assertIn("信件原稿第二行", text)
            self.assertIn("错误循环文字", text)

    def test_actual_epub_has_original_pixels_one_caption_intact_neighbors_and_clean_navigation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            doc, plan, expected = fixture(root)
            out = export_book(doc, plan, root / "out", title="投影测试")
            with zipfile.ZipFile(out["epub"]) as book:
                self.assertEqual([book.read(n) for n in book.namelist() if n.endswith(".png")], [expected])
                pages = [ET.fromstring(book.read(n)) for n in book.namelist() if n.endswith(".xhtml")]
            figures = [f for page in pages for f in page.findall(".//{*}figure")]
            self.assertEqual(len(figures), 1)
            self.assertIn("max-height:75vh", figures[0].find(".//{*}img").get("style", ""))
            self.assertEqual("".join(figures[0].find("{*}figcaption").itertext()), "信件原稿")
            text = "".join("".join(p.itertext()) for p in pages)
            for retained in ("前面的正文。", "后面的正文。", "正常章名"):
                self.assertIn(retained, text)
            self.assertEqual(text.count("信件原稿"), 1)
            self.assertNotIn("伪造章名", text)
            self.assertNotIn("错误循环", text)
            ledger = json.loads(Path(out["sources"]).read_bytes())
            self.assertEqual(ledger["facsimiles"][0]["image_sha256"], digest(expected))
            markdown = Path(out["markdown"]).read_text(encoding="utf-8")
            for row in ledger["blocks"]:
                if "span" in row:
                    self.assertEqual(digest(markdown[slice(*row["span"])]), row["rendered_sha256"])

    def test_no_caption_and_refuses_unreviewed_sources_or_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            doc, plan, _ = fixture(Path(temp))
            group = doc["facsimiles"][0]
            group["caption_source_id"] = None
            markdown, _, _ = render_book(doc, plan)
            self.assertIn("![](", markdown)
            self.assertEqual(markdown.count("信件原稿"), 1)
            for change in (dict(bbox=[.18,.2,.9,.7]), dict(source_ids=group["source_ids"][::-1]),
                           dict(source_text_sha256={}), dict(classification="uncertain")):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    render_book(dict(doc, facsimiles=[dict(group, **change)]), plan)
            modified = copy.deepcopy(plan)
            modified["blocks"][3]["text"] += "新"
            with self.assertRaises(ValueError):
                render_book(doc, modified)

    def test_frontmatter_and_reference_roles_project_but_a_neighbor_caption_stays_separate(self):
        with tempfile.TemporaryDirectory() as temp:
            doc, plan, _ = fixture(Path(temp))
            plan["blocks"][2]["role"] = "frontmatter"
            plan["blocks"][3]["role"] = "reference"
            self.assertNotIn("错误循环", render_book(doc, plan)[0])
            plan["blocks"][2]["role"] = "caption"
            with self.assertRaises(ValueError):
                render_book(doc, plan)
