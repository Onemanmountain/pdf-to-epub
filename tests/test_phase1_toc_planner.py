"""Deterministic context, one-call sparse planning, and unchanged source text."""
from copy import deepcopy
import json
from typing import Any
import unittest
from unittest.mock import Mock

from engine.v050.export import render_book
from engine.v050.local import prepare
from engine.v060.toc_planner import apply_toc_plan, collect_toc_context, plan_book_toc


LEFT = (.03, .2, .51, .23338)
CENTER = (.36, .25, .64, .30123)


def block(sid, page, order, text, *, role="body", level=None, bbox=LEFT, omitted=False):
    row: dict[str, Any] = dict(source_id=sid, page=page, order=order, text=text, role=role,
                kind={"body": "text", "heading": "title"}.get(role, role),
                level=level, bbox=bbox, omitted=omitted)
    return row


def chapter(sid, page, order, text, **kwargs):
    return block(sid, page, order, text, role="heading", level=kwargs.pop("level", 1), **kwargs)


def issue(kind, *ids):
    return dict(issue_id=kind, kind=kind, source_ids=list(ids))


def sample():
    rows = [
        chapter("title-cover", 0, 0, "风与石"),
        block("contents-label", 3, 0, "目 次："),
        chapter("contents-one", 3, 1, "第一章 石溪行旅…… 12"),
        block("contents-two", 3, 2, "归来的观测日记 ……… 19"),
        block("explicit-contents", 45, 0, "远方的候鸟记录 28", role="toc"),
        chapter("title-one", 14, 0, "第一章 石溪行旅", level=2),
        chapter("subtitle", 14, 1, "——早期旅行记"),
        block("omitted", 14, 2, "不应进入上下文", omitted=True),
        block("intro", 14, 3, "说明如下："),
        chapter("inset", 14, 4, "《岩石图说》"),
        chapter("dialogue", 14, 5, "“发生什么了？”"),
        block("section-number", 15, 0, "（一）"),
        block("toc-match", 20, 0, "归来的观测曰记"),
        block("centered", 25, 0, "静夜", bbox=CENTER),
        block("short-box", 26, 0, "双行标题\n另一行", bbox=(.34, .2, .66, .26)),
        block("not-heading", 26, 1, "这一块只是正文；", bbox=CENTER),
        block("three-lines", 27, 0, "一\n二\n三", bbox=CENTER),
        block("two-sentences", 28, 0, "今天阴天。明日放晴。", bbox=CENTER),
        block("tail", 98, 0, "尾章   32\n书后附表 ... 33\n末页记事……34"),
        chapter("omitted-heading", 99, 0, "不应成为候选", omitted=True),
    ]
    rows.sort(key=lambda row: (row["page"], row["order"]))
    return dict(blocks=deepcopy(rows), page_count=100), dict(blocks=rows, issues=[
        issue("contents_like_page", "contents-one", "contents-two"), issue("embedded_heading", "intro", "inset"),
        issue("dialogue_heading", "dialogue"), issue("paragraph_boundary", "intro", "inset")])


def reverse(context):
    return {sid: number for number, sid in context["source_ids"].items()}


class TocContextTests(unittest.TestCase):
    def test_collects_printed_evidence_and_structural_candidates_in_reading_order(self):
        document, prepared = sample()
        prepared["blocks"].reverse()
        before = deepcopy(prepared)
        ctx = collect_toc_context(document, prepared, title="风与石", author="某作者")
        self.assertEqual(prepared, before)
        self.assertEqual((ctx["title"], ctx["author"]), ("风与石", "某作者"))
        self.assertEqual([page["page"] for page in ctx["printed_toc"]], [4, 46, 99])
        self.assertIn("远方的候鸟记录", ctx["printed_toc"][1]["text"])
        self.assertEqual(list(ctx["source_ids"]), list(range(len(ctx["candidates"]))))
        ids = reverse(ctx)
        for expected in ("title-cover", "contents-two", "section-number", "toc-match", "centered", "short-box"):
            self.assertIn(expected, ids)
        for excluded in ("omitted", "omitted-heading", "intro", "not-heading", "three-lines"):
            self.assertNotIn(excluded, ids)
        value = ctx["candidates"][ids["centered"]]
        self.assertEqual(set(value), {"id", "page", "role", "level", "text", "centered", "height", "prev_snippet", "next_snippet"})
        self.assertEqual((value["page"], value["height"], value["centered"]), (26, .0512, True))
        self.assertEqual(ctx["candidates"][ids["subtitle"]]["next_snippet"], "说明如下：")
        self.assertEqual(ctx["candidates"][ids["inset"]]["prev_snippet"], "说明如下：")

    def test_recalls_ordinal_singletons_and_limits_serialized_prompt(self):
        document, prepared = sample()
        rows = prepared["blocks"]
        rows.extend(block(f"regular-{i}", 62, i, "普通候选内容" * 5, bbox=CENTER) for i in range(2500))
        rows.extend(block(f"pos-{i}", 61, i, text) for i, text in enumerate(("一", "二", "1", "2", "附录", "序", "小引", "后记", "编后记")))
        rows.append(chapter("late-heading", 99, 1, "封底补记" + "字" * 160))
        ctx = collect_toc_context(document, prepared)
        ids = reverse(ctx)
        self.assertGreater(ctx["dropped_candidate_count"], 0)
        for expected in [f"pos-{i}" for i in range(9)] + ["late-heading", "toc-match"]:
            self.assertIn(expected, ids)
        self.assertEqual(len(ctx["candidates"][ids["late-heading"]]["text"]), 120)
        self.assertLessEqual(len(json.dumps(ctx["candidates"], separators=(",", ":"), ensure_ascii=False)), 80_000)
        self.assertLessEqual(max(len(c[edge]) for c in ctx["candidates"] for edge in ("prev_snippet", "next_snippet")), 40)

    def test_geometry_and_prose_filters_preserve_strong_structure_evidence(self):
        wide = (.15, .2, .85, .24)
        narrow_left = (.10, .2, .32, .24)
        rows = [block(sid, 20, i, text, bbox=box) for i, (sid, text, box) in enumerate([
            ('full-width', '普通文字不因中点在版心就成为标题', wide),
            ('left-dialogue', '“且慢”', narrow_left), ('left-plain', '普通短行', narrow_left),
            ('center-dialogue', '「且慢」', CENTER), ('center-sentence', '接着说下去！', CENTER),
            ('center-date', '2020 年秋', CENTER), ('center-number', '50 人', CENTER),
            ('center-title', '行旅纪事', CENTER), ('ordinal', '二', narrow_left),
            ('contents', '本行须由目录任务裁定。', wide), ('toc-match', '山中回声！', wide)])]
        rows += [chapter('existing-heading', 20, 30, '“仍是待判断标题”', bbox=wide),
                 block('printed', 1, 0, '山中回声！…… 17', role='toc')]
        context = collect_toc_context(dict(page_count=40), dict(blocks=rows, issues=[issue('contents_like_page', 'contents')]))
        self.assertEqual(set(reverse(context)), {'center-title', 'ordinal', 'contents', 'toc-match', 'existing-heading'})
        self.assertFalse(context['candidates'][reverse(context)['existing-heading']]['centered'])

    def test_printed_context_is_truncated_even_with_escaped_content(self):
        rows = [block(str(page), page, 0, '"\\目录长行' * 900, role="toc") for page in range(18)]
        ctx = collect_toc_context(dict(page_count=18), dict(blocks=rows))
        self.assertLessEqual(len(json.dumps(ctx["printed_toc"], separators=(",", ":"), ensure_ascii=False)), 14_000)
        self.assertTrue(ctx["printed_toc"])
        self.assertTrue(all(len(row["text"]) <= 2000 for row in ctx["printed_toc"]))


class TocPlanningTests(unittest.TestCase):
    def setUp(self):
        self.document, self.prepared = sample()
        self.context = collect_toc_context(self.document, self.prepared)
        self.ids = reverse(self.context)

    def action(self, source, **fields):
        return dict(id=self.ids[source], reason="可由全书结构与目录证据判断", **fields)

    def test_one_call_sparse_overrides_and_explicit_resolved_issues(self):
        plan = dict(demote_to_body=[self.action("title-cover"), self.action("inset")],
                    demote_to_subtitle=[self.action("subtitle", parent_id=self.ids["title-one"])],
                    set_heading=[self.action("title-one", level=1), self.action("section-number", level=2),
                                 self.action("toc-match", level=1), self.action("dialogue", level=1)],
                    set_toc=[self.action("contents-one"), self.action("contents-two")])
        usage = dict(input_tokens=823, output_tokens=132, total_tokens=955)
        stub = Mock(return_value=dict(raw=json.dumps(plan), parsed=plan, model="stub-model", usage=usage, elapsed_seconds=.33))
        before = deepcopy((self.document, self.prepared))
        result = plan_book_toc(self.document, self.prepared, stub, title="风与石", author="某作者", max_output_tokens=1024)
        self.assertEqual((self.document, self.prepared), before)
        stub.assert_called_once()
        self.assertEqual(stub.call_args.kwargs, dict(json_mode=True, max_output_tokens=1024))
        prompt = stub.call_args.args[0]
        self.assertNotIn("source_id", prompt)
        self.assertNotIn("title-cover", prompt)
        evidence = json.loads(prompt.split("\nBOOK=", 1)[1])
        self.assertEqual(evidence["title"], "风与石")
        self.assertEqual(evidence["candidates"], self.context["candidates"])
        changes = result["overrides"]
        self.assertEqual(changes["subtitle"], dict(role="body", level=None, subtitle_of="title-one"))
        self.assertEqual(changes["section-number"], dict(role="heading", level=2))
        self.assertEqual(changes["contents-one"], dict(role="toc", level=None))
        self.assertEqual(changes["inset"], dict(role="body", level=None))
        self.assertNotIn("dialogue", changes)
        self.assertTrue(all(set(fields) <= {"role", "level", "subtitle_of"} for fields in changes.values()))
        self.assertEqual(result["resolved_issue_ids"], ["contents_like_page", "dialogue_heading", "embedded_heading"])
        report = result["report"]
        self.assertEqual((report["status"], report["model"], report["usage"], report["elapsed_seconds"]),
                         ("completed", "stub-model", usage, .33))
        self.assertEqual(report["candidate_count"], len(self.ids))
        self.assertEqual(len(report["changes"]), len(changes))
        self.assertEqual(report["confirmations"][0]["source_id"], "dialogue")
        self.assertEqual(report["rejected_changes"], [])

    def test_sparse_plan_rejects_conflicts_forbidden_fields_levels_and_prose(self):
        # Exercise the consumer's independent defense with an intentionally stale candidate map.
        prose_id = len(self.context['candidates'])
        self.context['source_ids'][prose_id] = 'two-sentences'
        self.ids['two-sentences'] = prose_id
        plan = dict(demote_to_body=[self.action("inset"), self.action("dialogue", text="改写"), {"id": True, "reason": "bool"}],
                    set_heading=[self.action("inset", level=2), self.action("section-number", level=True),
                                 self.action("centered", level=5), self.action("two-sentences", level=1),
                                 dict(id=12345, level=2, reason="unknown")],
                    set_toc=[self.action("contents-one")],
                    demote_to_subtitle=[self.action("subtitle", parent_id=self.ids["subtitle"])])
        result = apply_toc_plan(self.prepared, self.context, plan)
        self.assertEqual(result["overrides"], {"contents-one": dict(role="toc", level=None)})
        self.assertEqual(result["resolved_issue_ids"], [])
        self.assertEqual(result["report"]["status"], "partial")
        self.assertEqual(len(result["report"]["rejected_changes"]), 9)
        for invalid in ({"set_heading": {}}, {"remove": []}, {"set_toc": [], "text": "rewrite"}, []):
            with self.subTest(invalid=invalid):
                rejected = apply_toc_plan(self.prepared, self.context, invalid)
                self.assertEqual((rejected["overrides"], rejected["report"]["status"]), ({}, "invalid_plan"))

    def test_promotion_rechecks_untruncated_text_and_omission(self):
        context = deepcopy(self.context)
        # Simulate a stale context: decision bounds must be checked on the current source.
        for source in self.prepared["blocks"]:
            if source["source_id"] == "toc-match":
                source["text"] = "字" * 61
            if source["source_id"] == "section-number":
                source["omitted"] = True
        result = apply_toc_plan(self.prepared, context, dict(set_heading=[self.action("toc-match", level=2),
                                                                         self.action("section-number", level=2)]))
        self.assertEqual(result["overrides"], {})
        self.assertEqual(result["report"]["status"], "invalid_plan")
        self.assertEqual(len(result["report"]["rejected_changes"]), 2)

    def test_subtitle_parent_must_remain_a_heading_and_can_be_null(self):
        # When the parent heading is demoted to body in the same plan, its subtitle
        # is also demoted to body without dangling subtitle_of instead of remaining a heading.
        demotion = dict(demote_to_body=[self.action("title-one")],
                        demote_to_subtitle=[self.action("subtitle", parent_id=self.ids["title-one"])])
        result = apply_toc_plan(self.prepared, self.context, demotion)
        self.assertEqual(result["overrides"]["title-one"], dict(role="body", level=None))
        self.assertEqual(result["overrides"]["subtitle"], dict(role="body", level=None))
        self.assertEqual(result["report"]["status"], "completed")
        self.assertEqual(result["report"]["rejected_changes"], [])

        # Parent demoted to toc (not body) or originally non-heading is still rejected.
        toc_parent = dict(set_toc=[self.action("contents-one")],
                          demote_to_subtitle=[self.action("subtitle", parent_id=self.ids["contents-one"])])
        toc_res = apply_toc_plan(self.prepared, self.context, toc_parent)
        self.assertNotIn("subtitle", toc_res["overrides"])
        self.assertEqual(toc_res["report"]["status"], "partial")

        chained = dict(demote_to_body=[self.action("title-one")],
                       demote_to_subtitle=[self.action("subtitle", parent_id=self.ids["title-one"]),
                                           self.action("inset", parent_id=self.ids["subtitle"])])
        chain_res = apply_toc_plan(self.prepared, self.context, chained)
        self.assertIn("subtitle", chain_res["overrides"])
        self.assertNotIn("inset", chain_res["overrides"])
        self.assertEqual(chain_res["report"]["status"], "partial")

        body_sub = dict(demote_to_body=[self.action("title-one")],
                        demote_to_subtitle=[self.action("centered", parent_id=self.ids["title-one"])])
        body_sub_res = apply_toc_plan(self.prepared, self.context, body_sub)
        self.assertNotIn("centered", body_sub_res["overrides"])
        self.assertEqual(body_sub_res["report"]["status"], "completed")

        for parent in (True, -1, 20000, self.ids["centered"]):
            result = apply_toc_plan(self.prepared, self.context, dict(demote_to_subtitle=[self.action("subtitle", parent_id=parent)]))
            self.assertEqual(result["overrides"], {})
        result = apply_toc_plan(self.prepared, self.context, dict(demote_to_subtitle=[self.action("subtitle", parent_id=None)]))
        self.assertIsNone(result["overrides"]["subtitle"]["subtitle_of"])
        result = apply_toc_plan(self.prepared, self.context, dict(demote_to_subtitle=[self.action("centered", parent_id=None)]))
        self.assertEqual(result["overrides"]["centered"], dict(role="body", level=None, subtitle_of=None))

    def test_invalid_json_and_call_failure_keep_cost_without_retry(self):
        usage = dict(input_tokens=20, output_tokens=3, total_tokens=23)
        for raw in ('truncated {', '{"set_toc":[],"set_toc":[]}', '{"set_toc":NaN}'):
            stub = Mock(return_value=dict(raw=raw, parsed={}, usage=usage, model="stub-model", elapsed_seconds=.2))
            result = plan_book_toc(self.document, self.prepared, stub)
            stub.assert_called_once()
            self.assertEqual(result["overrides"], {})
            self.assertEqual(result["resolved_issue_ids"], [])
            self.assertEqual(result["report"]["status"], "invalid_json")
            self.assertEqual(result["report"]["elapsed_seconds"], .2)
            self.assertEqual(result["report"]["usage"], usage)
        exc = ValueError("did not finish normally")
        vars(exc).update(review_request={"model": "stub-model"}, review_usage=usage, review_elapsed_seconds=.3)
        stub = Mock(side_effect=exc)
        result = plan_book_toc(self.document, self.prepared, stub)
        stub.assert_called_once()
        self.assertEqual(result["overrides"], {})
        self.assertEqual(result["report"]["status"], "call_failed")
        self.assertIn("did not finish normally", result["report"]["error"])
        self.assertEqual((result["report"]["model"], result["report"]["usage"], result["report"]["elapsed_seconds"]),
                         ("stub-model", usage, .3))
        empty = plan_book_toc(self.document, {"blocks": []}, stub)
        self.assertEqual(stub.call_count, 1)
        self.assertEqual(empty["report"]["status"], "skipped_no_candidates")

    def test_validated_overrides_replay_through_prepare_and_export(self):
        blocks = [chapter("main", 0, 0, "原主标题"), chapter("sub", 0, 1, "——原副标题"),
                  block("number", 1, 0, "2"), block("prose", 1, 1, "正文照录。")]
        document = dict(input_digest="fixture", page_count=2, blocks=blocks)
        prepared = prepare(document)
        context = collect_toc_context(document, prepared)
        ids = reverse(context)
        plan = dict(demote_to_subtitle=[dict(id=ids["sub"], parent_id=ids["main"], reason="同页副题")],
                    set_heading=[dict(id=ids["number"], level=2, reason="编号小节")])
        result = apply_toc_plan(prepared, context, plan)
        replayed: dict[str, Any] = prepare(document, structure_overrides=result["overrides"])
        self.assertEqual([r["text"] for r in blocks], [r["text"] for r in replayed["blocks"]])
        self.assertEqual(replayed["blocks"][1]["subtitle_of"], "main")
        markdown, navigation, ledger = render_book(document, replayed)
        self.assertIn("——原副标题", markdown)
        self.assertEqual([h["source_id"] for h in navigation], ["main", "number"])
        self.assertEqual(ledger["source_count"], len(blocks))
