"""Independent integration regressions for review/derivation and export boundaries."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import pymupdf

from engine.v050 import runner
from engine.v050.export import export_book, render_book
from engine.v050.local import prepare
from engine.v050.paragraphs import inherit
from tests.test_v050_review import images


def block(sid, page, order, kind, text, bbox, **extra):
    return dict(source_id=sid, page=page, order=order, kind=kind, text=text,
                bbox=bbox, level=None, continues_prev=False, raw={}, **extra)


def document(blocks, page_count=1):
    return dict(blocks=blocks, page_count=page_count, warnings=[], input_digest="synthetic-input",
                assets_root=".", input_hashes={"assets": {}})


class ReviewIntegrationTests(unittest.TestCase):
    def test_explicit_reviewed_break_wins_over_mineru_paragraph_inheritance(self):
        doc = document([
            block('left', 0, 0, 'text', 'This is the first half of a sentence', [.1,.1,.9,.9]),
            block('right', 1, 0, 'text', 'and this is the second half of it.', [.1,.1,.9,.7]),
        ], page_count=2)
        doc['markdown'] = doc['blocks'][0]['text'] + ' ' + doc['blocks'][1]['text'] + '\n'
        initial = inherit(doc, prepare(doc))
        self.assertTrue(initial['blocks'][1]['join_previous'])
        reviewed = dict(blocks=copy.deepcopy(initial['blocks']), operations=[
            dict(kind='review_structure', source_id='right', field='join_previous', old=True, new=False)])
        reviewed['blocks'][1]['join_previous'] = False
        final = runner._after_review(doc, initial, reviewed)
        self.assertFalse(final['blocks'][1]['join_previous'])
        markdown, _, _ = render_book(doc, final)
        self.assertIn('\n\n', markdown)

    def test_reviewed_footnote_to_body_removes_derived_note_links(self):
        doc = document([
            block("body", 0, 0, "text", "正文①。", [.1, .1, .9, .7]),
            block("note", 0, 1, "page_footnote", "① 注释。", [.1, .8, .9, .9]),
        ])
        initial = prepare(doc)
        self.assertIn("footnote", initial["blocks"][1])
        reviewed = dict(blocks=copy.deepcopy(initial["blocks"]), operations=[
            dict(kind="review_structure", source_id="note", field="role", old="footnote", new="body")])
        reviewed["blocks"][1]["role"] = "body"
        final = runner._after_review(doc, initial, reviewed)
        self.assertEqual(final["blocks"][1]["role"], "body")
        self.assertNotIn("footnote", final["blocks"][1], "reviewed body is still exported as a footnote")
        self.assertFalse(final["blocks"][0].get("note_ref_spans"), "stale references survived reclassification")
        _, _, ledger = render_book(doc, final)
        self.assertEqual(ledger["note_count"], 0)

    def test_reviewed_heading_invalidates_previous_automatic_body_join(self):
        doc = document([
            block("left", 0, 0, "text", "原始正文末尾", [.1, .1, .9, .9]),
            block("right", 1, 0, "text", "章节标题", [.1, .1, .9, .6]),
        ], page_count=2)
        doc["blocks"][1]["continues_prev"] = True
        initial = prepare(doc)
        self.assertTrue(initial["blocks"][1]["join_previous"])
        reviewed = dict(blocks=copy.deepcopy(initial["blocks"]), operations=[
            dict(kind="review_structure", source_id="right", field="role", old="body", new="heading"),
            dict(kind="review_structure", source_id="right", field="level", old=None, new=1)])
        reviewed["blocks"][1].update(role="heading", level=1)
        final = runner._after_review(doc, initial, reviewed)
        self.assertFalse(final["blocks"][1]["join_previous"], "body continuation was retained on a reviewed heading")
        markdown, navigation, _ = render_book(doc, final)
        self.assertEqual(len(navigation), 1)
        self.assertIn("# 章节标题", markdown)

    def test_new_post_review_local_issue_prevents_complete_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input"
            extracted = source / "extracted"
            extracted.mkdir(parents=True)
            with pymupdf.open() as pdf:
                pdf.new_page()
                pdf.save(source / "original.pdf")
            raw = dict(pages=[dict(page_idx=0, blocks=[
                dict(type="text", content="�正文①。", bbox=[.1, .1, .9, .7]),
                dict(type="page_footnote", content="① 注释。", bbox=[.1, .8, .9, .9]),
            ])])
            (extracted / "middle_json.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            (extracted / "markdown.md").write_text("�正文①。\n\n① 注释。", encoding="utf-8")
            def checked(prompt, pictures, *, max_output_tokens):
                request = json.loads(prompt.split("\nREQUEST=", 1)[1])
                return dict(decisions=[dict(source_id=t["source_id"], status="edit",
                                           edits=[dict(old="�", new="字"), dict(old="①", new="②")],
                                           structure=None, reason="Synthetic image review fixture.")
                                       for t in request["targets"]], systemic=None)
            report = runner.run(source, root / "output", title="synthetic", callback=checked,
                                model="fake", max_calls=1, max_output_tokens=1000,
                                per_call_output_tokens=1000, sample_pages=0, make_epub=False, image_loader=images)
            final = json.loads((root / "output/final-plan.json").read_text(encoding="utf-8"))
            self.assertTrue(any(i["kind"] == "footnote_pairing" for i in final["issues"]))
            self.assertNotEqual(report["status"], "complete", "new unresolved local issue was omitted from final status")
            self.assertTrue(report["pending_review"])

    def test_markdown_only_does_not_succeed_with_a_missing_image(self):
        doc = document([block("image", 0, 0, "image", "![](images/missing.png)", [.1, .1, .9, .9])])
        prepared = prepare(doc)
        with tempfile.TemporaryDirectory() as tmp:
            doc["assets_root"] = str(Path(tmp) / "absent-original-assets")
            with self.assertRaises((ValueError, FileNotFoundError)):
                export_book(doc, prepared, Path(tmp) / "output", title="synthetic", make_epub=False)

    def test_supported_html_table_is_not_serialized_as_visible_markup(self):
        markup = "<table><tr><td>甲</td><td>乙</td></tr></table>"
        doc = document([block("table", 0, 0, "table", markup, [.1, .1, .9, .9])])
        markdown, _, _ = render_book(doc, prepare(doc))
        self.assertIn("<table>", markdown)
        self.assertNotIn(r"\<table", markdown, "table markup became visible OCR text")

    def test_part_label_and_isolated_body_title_form_one_source_accounted_heading(self):
        doc = document([
            block('prefix', 0, 0, 'text', '第三编', [.4,.2,.6,.25]),
            block('title', 0, 1, 'text', '新的章节', [.3,.28,.7,.32]),
        ])
        prepared = prepare(doc)
        markdown, navigation, ledger = render_book(doc, prepared)
        self.assertEqual([n['text'] for n in navigation], ['第三编 新的章节'])
        self.assertEqual(markdown.count('第三编'), 1)
        self.assertEqual(ledger['source_count'], 2)
        self.assertEqual({b['source_id'] for b in ledger['blocks']}, {'prefix', 'title'})

    def test_quoted_question_is_only_flagged_when_embedded_in_long_prose(self):
        doc = document([
            block('body', 0, 0, 'text', '叙述正文。' * 30, [.1,.1,.9,.5]),
            block('question', 0, 1, 'paragraph_title', '“为什么这样？”', [.2,.55,.7,.58]),
        ])
        result = prepare(doc)
        self.assertEqual(result['blocks'][1]['role'], 'heading')
        self.assertTrue(any(i['kind'] == 'dialogue_heading' for i in result['issues']))
        isolated = document([block('title', 0, 0, 'paragraph_title', '“为什么这样？”', [.2,.55,.7,.58])])
        self.assertFalse(any(i['kind'] == 'dialogue_heading' for i in prepare(isolated)['issues']))

    def test_table_semantics_survive_actual_epub_and_active_html_is_rejected(self):
        markup = '<table><tr><td rowspan="2">甲</td><td>乙</td></tr><tr><td>丙</td></tr></table>'
        doc = document([block('table', 0, 0, 'table', markup, [.1,.1,.9,.9])])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(export_book(doc, prepare(doc), tmp, title='table')['package_verified'])
        doc['blocks'][0]['text'] = '<table onclick="bad()"><tr><td>甲</td></tr></table>'
        with self.assertRaisesRegex(ValueError, 'unsupported'):
            render_book(doc, prepare(doc))


if __name__ == "__main__":
    unittest.main()
