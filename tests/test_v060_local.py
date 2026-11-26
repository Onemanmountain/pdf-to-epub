import copy
import unittest

from engine.v050.export import render_book
from engine.v050.local import prepare as base_prepare
from engine.v050.paragraphs import inherit
from engine.v060.local import prepare, sparse_furniture


def block(sid, page=2, order=0, kind="text", text="正文", box=(.15, .2, .85, .8), **extra):
    return dict(source_id=sid, page=page, order=order, kind=kind, text=text, bbox=list(box),
                level=extra.pop("level", None), continues_prev=extra.pop("continues_prev", False), raw={}, **extra)


def document(rows, markdown=""):
    return dict(blocks=rows, page_count=max(b["page"] for b in rows) + 1, markdown=markdown,
                input_digest="test-input", input_hashes={"assets": {}}, assets_root=".")


def furniture_document(*, terminal=False, hidden_barrier=False, hint=True):
    rows = []
    for page in range(2, 6):
        rows += [block("h" + str(page), page, 0, "header", "固定页眉", (.3, .08, .65, .1)),
                 block("b" + str(page), page, 1, text="足够多的页面正文。" * 20),
                 block("n" + str(page), page, 2, "page_number", str(page + 10), (.7, .92, .76, .94))]
    left_text = "这是页面末尾的长段落，应当保存所有原始字符，跨页关系还需要证据" + ("。" if terminal else "末")
    rows[-2].update(text=left_text, bbox=[.15, .2, .85, .9])
    rows += [block("sparse-header", 6, 0, "header", "固定页眉", (.3, .08, .65, .1), continues_prev=hint),
             block("sparse-body", 6, 1, text="继续这里的短段落。", box=(.18, .18, .88, .24)),
             block("sparse-folio", 6, 2, "page_number", "(1)6", (.7, .92, .76, .94))]
    gap = "固定页眉" + ("不明内容" if hidden_barrier else "") + "\n\n"
    return document(rows, left_text + gap + "继续这里的短段落。")


class LocalExperiments(unittest.TestCase):
    def test_none_is_exact_baseline_and_sources_remain_immutable(self):
        source = furniture_document()
        before = copy.deepcopy(source)
        self.assertEqual(prepare(source), inherit(source, base_prepare(source)))
        prepare(source, ("sparse_furniture",))
        self.assertEqual(source, before)

    def test_family_requires_two_distinct_local_siblings_with_geometry(self):
        rows = [block("parent", 2, 0, "paragraph_title", "章节甲", level=1),
                block("one", 2, 1, text="其一", box=(.44,.3,.56,.33)),
                block("two", 3, 0, "paragraph_title", "其二", (.44,.3,.56,.33), level=2),
                block("three", 4, 0, "paragraph_title", "其三", (.44,.3,.56,.33), level=2),
                block("other", 5, 0, "paragraph_title", "章节乙", level=1),
                block("unrelated", 5, 1, text="其一", box=(.44,.3,.56,.33))]
        source = document(rows)
        result = prepare(source, ("ordinal_headings",))
        by_id = {b["source_id"]: b for b in result["blocks"]}
        self.assertEqual((by_id["one"]["role"], by_id["one"]["level"]), ("heading", 2))
        self.assertEqual(by_id["unrelated"]["role"], "body")
        self.assertEqual(prepare(source, ("printed_toc",))["blocks"][1]["role"], "body")
        rows[3]["text"] = "其二"
        self.assertEqual(prepare(source, ("ordinal_headings",))["blocks"][1]["role"], "body")

    def test_multiline_printed_contents_preserves_text_without_chapter_nav(self):
        text = "第一篇 001\n第二篇 010\n第三篇 021\n第四篇 030"
        source = document([block("label", 2, 0, "paragraph_title", "目录", level=1),
                           block("entries", 2, 1, text=text)])
        result = prepare(source, ("printed_toc",))
        markdown, navigation, _ = render_book(source, result)
        self.assertFalse(navigation)
        self.assertEqual(result["blocks"][1]["text"], text)
        self.assertTrue(all(line in markdown for line in text.splitlines()))
        self.assertEqual(prepare(source)["blocks"][0]["role"], "heading")
        source["blocks"][1]["text"] = "只有正文中的一个数字 001"
        self.assertEqual(prepare(source, ("printed_toc",))["blocks"][0]["role"], "heading")

    def test_sparse_candidate_alerts_do_not_authorize_omission_and_are_pass_scoped(self):
        source = document([
            block("head", 4, 0, "header", "目录", (.43,.09,.53,.11)),
            block("contents-title", 4, 1, "paragraph_title", "第九部 新的章节", (.3,.18,.7,.20)),
            block("entries", 4, 2, "index", "第一项 010\n第二项 020\n第三项 030\n第四项 040", (.15,.23,.85,.4)),
            block("folio", 4, 3, "page_number", "3", (.79,.88,.81,.9))])
        before = copy.deepcopy(source)
        baseline = inherit(source, base_prepare(source))
        self.assertEqual(prepare(source), baseline)
        self.assertFalse([i for i in baseline["issues"] if i["kind"] == "uncertain_furniture"])
        for passes in [("sparse_furniture",), ("sparse_furniture", "printed_toc")]:
            with self.subTest(passes=passes):
                result = prepare(source, passes)
                by_id = {b["source_id"]: b for b in result["blocks"]}
                self.assertFalse(by_id["head"]["omitted"])
                self.assertFalse(by_id["folio"]["omitted"])
                self.assertEqual(by_id["head"]["role"], "furniture_candidate")
                issues = [i for i in result["issues"] if i["kind"] == "uncertain_furniture"]
                self.assertEqual({i["source_ids"][0] for i in issues}, {"head", "folio"})
                self.assertTrue(all(i["kind"] == "uncertain_furniture" and i["severity"] == "low"
                                    and i["origin_pass"] == "sparse_furniture" for i in issues))
        for passes in [("ordinal_headings",), ("printed_toc",)]:
            self.assertEqual(prepare(source, passes)["issues"], baseline["issues"])
        resolved = prepare(source, ("sparse_furniture",), structure_overrides={
            "head": {"omitted": True, "role": "running_furniture"},
            "folio": {"omitted": True, "role": "running_furniture"}})
        self.assertFalse([i for i in resolved["issues"] if i["kind"] == "uncertain_furniture"])
        self.assertEqual(source, before)

    def test_printed_contents_keeps_true_title_and_edge_header_distinct(self):
        entries = "第一项 010\n第二项 020\n第三项 030\n第四项 040"
        source = document([
            block("real-title", 2, 0, "paragraph_title", "目录", (.4,.22,.57,.25), level=1),
            block("entries", 2, 1, "index", entries, (.15,.33,.85,.8)),
            block("running-head", 3, 0, "header", "目录", (.43,.09,.53,.11)),
            block("continued-entries", 3, 1, "index", entries, (.15,.23,.85,.4))])
        result = prepare(source, ("printed_toc",))
        rows = {b["source_id"]: b for b in result["blocks"]}
        self.assertIn(rows["real-title"]["role"], {"toc", "toc_entry"})
        self.assertFalse(rows["real-title"]["omitted"])
        self.assertEqual(rows["running-head"]["role"], "furniture_candidate")
        self.assertFalse(rows["running-head"]["omitted"])
        self.assertEqual(rows["continued-entries"]["text"], entries)

    def test_sparse_alert_does_not_narrow_explicit_structure_or_publisher_protection(self):
        source = document([
            block("confirmed-body", 3, 0, "header", "目录", (.4,.09,.6,.11)),
            block("publisher", 3, 1, "footer", "责任编辑", (.2,.89,.4,.91)),
            block("ordinary-edge", 3, 2, "text", "正文边缘文字", (.2,.1,.8,.12)),
            block("body", 3, 3, text="简短但实质的正文。")])
        result = prepare(source, ("sparse_furniture",), structure_overrides={
            "confirmed-body": {"omitted": False, "role": "body"}})
        self.assertFalse([i for i in result["issues"] if i["kind"] == "uncertain_furniture"])
        self.assertTrue(all(not b["omitted"] for b in result["blocks"]))

    def test_parentless_ordinal_seeds_do_not_authorize_book_wide_family(self):
        source = document([block("seed1", 2, 0, "paragraph_title", "其二", (.44,.3,.56,.33), level=1),
                           block("seed2", 40, 0, "paragraph_title", "其三", (.44,.3,.56,.33), level=1),
                           block("unrelated", 70, 0, text="其一", box=(.44,.3,.56,.33))])
        self.assertEqual(prepare(source, ("ordinal_headings",))["blocks"][-1]["role"], "body")

    def test_sparse_inherits_established_furniture_and_classifies_literal_folio(self):
        source = furniture_document()
        result = prepare(source, ("sparse_furniture",))
        by_id = {b["source_id"]: b for b in result["blocks"]}
        self.assertTrue(by_id["sparse-header"]["omitted"])
        self.assertTrue(by_id["sparse-folio"]["omitted"])
        self.assertEqual(by_id["sparse-folio"]["text"], "(1)6")
        self.assertTrue(by_id["sparse-body"]["join_previous"])
        self.assertTrue(any(op["op"] == "v060_furniture_boundary" for op in result["operations"]))
        source["blocks"][-1]["bbox"] = [.1,.5,.16,.52]
        self.assertFalse(prepare(source, ("sparse_furniture",))["blocks"][-1]["omitted"])

    def test_sparse_does_not_merge_terminal_unknown_or_unhinted_blank_paragraphs(self):
        for options in ({"terminal": True}, {"hidden_barrier": True}, {"hint": False}):
            with self.subTest(options=options):
                result = prepare(furniture_document(**options), ("sparse_furniture",))
                self.assertFalse(result["blocks"][-2]["join_previous"])

    def test_explicit_image_decisions_win_over_automatic_structure(self):
        source = furniture_document()
        result = prepare(source, ("sparse_furniture",), structure_overrides={
            "sparse-body": {"join_previous": False}, "sparse-header": {"omitted": False, "role": "body"}})
        self.assertFalse(result["blocks"][-2]["join_previous"])
        self.assertFalse(result["blocks"][-3]["omitted"])

    def test_unestablished_margin_and_publisher_text_stay_visible(self):
        source = furniture_document()
        source["blocks"][-3]["text"] = "唯一页眉"
        self.assertFalse(prepare(source, ("sparse_furniture",))["blocks"][-3]["omitted"])

    def test_established_header_literal_cannot_override_explicit_structure_role(self):
        # A real contents entry can share both its text and top-margin location
        # with a repeated running head; the established baseline role wins.
        for role in ("toc", "toc_entry", "heading", "heading_prefix", "frontmatter", "caption", "footnote"):
            with self.subTest(role=role):
                source = furniture_document()
                baseline = base_prepare(source)
                candidate = next(b for b in baseline["blocks"] if b["source_id"] == "sparse-header")
                candidate.update(kind="text", role=role)
                changes, events = sparse_furniture(source, baseline)
                self.assertNotIn("sparse-header", changes)
                self.assertFalse(any(event["source_id"] == "sparse-header" for event in events))
        source["blocks"][-3]["text"] = "责任编辑"
        self.assertFalse(prepare(source, ("sparse_furniture",))["blocks"][-3]["omitted"])

    def test_no_semantic_replacement_and_invalid_switches_fail(self):
        source = document([block("a", text="荒芜人烟。领上。知人知出。记述过，那种。")])
        for passes in [(), ("ordinal_headings",), ("sparse_furniture",), ("printed_toc",),
                       ("ordinal_headings", "sparse_furniture", "printed_toc")]:
            result = prepare(source, passes)
            self.assertEqual(result["blocks"][0]["text"], source["blocks"][0]["text"])
        with self.assertRaises(ValueError):
            prepare(source, ("whole_book_ocr",))
        with self.assertRaises(ValueError):
            prepare(source, ("printed_toc", "printed_toc"))


if __name__ == "__main__":
    unittest.main()
