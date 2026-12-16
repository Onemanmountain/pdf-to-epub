import copy
from pathlib import Path
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET

from engine.v050.export import export_book, render_book


def fixture():
    blocks = [dict(source_id="a" * 64, page=0, order=0, kind="paragraph_title", text="标题", bbox=[.1,.1,.8,.2], role="heading", level=1),
              dict(source_id="b" * 64, page=0, order=1, kind="text", text="原文①与字面 * 符号。", bbox=[.1,.3,.8,.7], role="body"),
              dict(source_id="c" * 64, page=0, order=2, kind="page_footnote", text="① 注释原文。", bbox=[.1,.8,.8,.9], role="footnote")]
    document = dict(blocks=copy.deepcopy(blocks), input_digest="fixed", assets_root=".", input_hashes={"assets": {}})
    blocks[1]["note_ref_spans"] = [dict(start=2, end=3, literal="①", note_id="n1", note_source_id=blocks[2]["source_id"])]
    blocks[2]["footnote"] = dict(note_id="n1", body_start=2)
    return document, dict(blocks=blocks)


class ExportTests(unittest.TestCase):
    def test_actual_epub_preserves_literal_glyphs_note_links_and_navigation(self):
        document, prepared = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            result = export_book(document, prepared, tmp, title="样本")
            self.assertTrue(result["package_verified"])
            self.assertEqual(result["note_count"], 1)
            self.assertEqual(result["navigation_count"], 1)
            self.assertIn(r"\*", Path(result["markdown"]).read_text(encoding="utf-8"))

    def test_lost_reordered_and_substantively_deleted_sources_rejected(self):
        for operation in (lambda b: b.pop(), lambda b: b.reverse(),
                          lambda b: b[1].update(omitted=True, omission_reason="guess")):
            with self.subTest(operation=operation):
                document, prepared = fixture()
                operation(prepared["blocks"])
                with self.assertRaises(ValueError):
                    render_book(document, prepared)

    def test_changed_reference_and_unreviewed_text_cannot_pass(self):
        document, prepared = fixture()
        prepared["blocks"][1]["text"] = "错误" + prepared["blocks"][1]["text"][2:]
        with self.assertRaisesRegex(ValueError, "reviewed patch"):
            render_book(document, prepared)
        document, prepared = fixture()
        prepared["blocks"][1]["note_ref_spans"][0]["start"] = 0
        with self.assertRaisesRegex(ValueError, "literal changed"):
            render_book(document, prepared)

    def test_layout_cleanup_may_not_substitute_a_homograph(self):
        document, prepared = fixture()
        prepared["blocks"][0]["display_text"] = "错题"
        with self.assertRaisesRegex(ValueError, "substantive"):
            render_book(document, prepared)

    def test_inherited_separator_keeps_english_word_and_word_space_distinct(self):
        for left, right, gap, expected in [('revo', 'lution', '', 'revolution'),
                                           ('two', 'words', ' ', 'two words')]:
            with self.subTest(expected=expected):
                document, prepared = fixture()
                document['blocks'] = document['blocks'][:2]
                for block, value in zip(document['blocks'], (left, right)):
                    block.update(role='body', text=value)
                prepared = dict(blocks=copy.deepcopy(document['blocks']))
                prepared['blocks'][1].update(join_previous=True, join_separator=gap)
                markdown, _, _ = render_book(document, prepared)
                self.assertEqual(markdown.strip(), expected)
                prepared['blocks'][1]['join_separator'] = 'injected text'
                with self.assertRaisesRegex(ValueError, 'separator'):
                    render_book(document, prepared)
                prepared['blocks'][1]['join_separator'] = '\n \n'
                with self.assertRaisesRegex(ValueError, 'separator'):
                    render_book(document, prepared)

    def test_literal_entities_and_markdown_control_lines_survive_actual_epub(self):
        literal = '---\nsecret: retained-word\n---\n&copy; &amp;\n~~~\nVisible body\n~~~\n% literal title\n::: literal div'
        document, _ = fixture()
        document['blocks'] = [dict(document['blocks'][1], text=literal)]
        prepared = dict(blocks=copy.deepcopy(document['blocks']))
        with tempfile.TemporaryDirectory() as tmp:
            result = export_book(document, prepared, tmp, title='literal')
            self.assertTrue(result['package_verified'])
            with zipfile.ZipFile(result['epub']) as archive:
                visible = '\n'.join(''.join(ET.fromstring(archive.read(name)).itertext())
                                    for name in archive.namelist() if name.endswith('.xhtml'))
            for exact in ['secret: retained-word', '&copy;', '&amp;', '~~~', '% literal title', '::: literal div']:
                self.assertIn(exact, visible)

    def test_leading_or_skipped_subheading_levels_normalize_into_verified_epub(self):
        blocks = [
            dict(source_id="0" * 64, page=0, order=0, kind="text", text="版权页与出版说明。", bbox=[.1,.1,.8,.2], role="body"),
            dict(source_id="1" * 64, page=0, order=1, kind="paragraph_title", text="卷首导语甲", bbox=[.1,.25,.8,.3], role="heading", level=2),
            dict(source_id="2" * 64, page=0, order=2, kind="paragraph_title", text="卷首导语乙", bbox=[.1,.35,.8,.4], role="heading", level=2),
            dict(source_id="3" * 64, page=1, order=0, kind="paragraph_title", text="第一章", bbox=[.1,.1,.8,.2], role="heading", level=1),
            dict(source_id="4" * 64, page=1, order=1, kind="paragraph_title", text="跳级子节", bbox=[.1,.25,.8,.3], role="heading", level=3),
            dict(source_id="5" * 64, page=1, order=2, kind="text", text="正文内容。", bbox=[.1,.35,.8,.5], role="body"),
        ]
        document = dict(blocks=copy.deepcopy(blocks), input_digest="fixed", assets_root=".", input_hashes={"assets": {}})
        prepared = dict(blocks=blocks)
        with tempfile.TemporaryDirectory() as tmp:
            result = export_book(document, prepared, tmp, title="测试书名")
            self.assertTrue(result["package_verified"])
            self.assertEqual(result["navigation_count"], 4)
            md = Path(result["markdown"]).read_text(encoding="utf-8")
            self.assertIn("# 卷首导语甲", md)
            self.assertIn("# 卷首导语乙", md)
            self.assertIn("## 跳级子节", md)


if __name__ == "__main__":
    unittest.main()
