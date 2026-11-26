import base64
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from engine.v050 import review


def images(document, task):
    return [dict(page=p, width=600, height=800, base64_png=base64.b64encode(b"test-image").decode())
            for p in task["pages"]]


def response(prompt, *, edits=None, status=None, structure=None, systemic=None):
    request = json.loads(prompt.split("\nREQUEST=", 1)[1])
    return dict(decisions=[dict(source_id=t["source_id"], status=status or ("edit" if edits or structure else "no_change"),
                               edits=edits or [], structure=structure, reason="Original pixels checked.")
                           for t in request["targets"]], systemic=systemic)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "review"
        self.document = dict(input_digest="input-v1", document_id="doc", pdf=str(Path(self.tmp.name) / "original.pdf"), page_count=5)
        self.prepared = dict(blocks=[dict(source_id=f"s{i}", page=i, order=0, kind="text", role="body", text="甲错乙。",
                                         bbox=[.1, .1, .9, .8], level=0, omitted=False, join_previous=False)
                                    for i in range(5)], issues=[dict(issue_id="i0", kind="suspicious_glyph", page=0,
                                                                   source_ids=["s0"], severity="high", reason="glyph uncertain")])

    def run_review(self, callback=None, **kwargs):
        options = dict(model="fake-model" if callback else "offline", max_calls=10, max_output_tokens=10000,
                       per_call_output_tokens=1000, sample_pages=0, image_loader=images)
        options.update(kwargs)
        return review.run_review(self.document, self.prepared, self.out, callback=callback, **options)

    @staticmethod
    def unchanged(prompt, pictures, *, max_output_tokens):
        return dict(raw=json.dumps(response(prompt)), usage={"prompt_tokens": 80, "completion_tokens": 20}, response={"id": "fake"})

    def test_offline_has_no_network_or_images_and_is_not_reviewed(self):
        with patch.object(review, "render_images", side_effect=AssertionError("must not render")):
            result = review.run_review(self.document, self.prepared, self.out)
        self.assertEqual(result["stats"]["calls"], 0)
        self.assertEqual(result["stats"]["reviewed_units"], 0)
        self.assertEqual(len(result["pending"]), 4)
        self.assertTrue(all(p["status"] == "offline_unreviewed" for p in result["pending"]))

    def test_unflagged_boundary_can_be_explicitly_reviewed_with_budget_and_cached(self):
        self.prepared['issues'] = []
        callback = Mock(side_effect=self.unchanged)
        first = self.run_review(callback, review_boundaries=[1], max_calls=1, max_output_tokens=1000)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(first['tasks'][0]['pages'], [1, 2])
        self.assertEqual(set(first['tasks'][0]['source_ids']), {'s1','s2'})
        self.assertFalse(first['pending'])
        second = self.run_review(callback, review_boundaries=[1], max_calls=1, max_output_tokens=1000)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(second['stats']['cache_hits'], 1)
        self.assertEqual(second['stats']['new_calls'], 0)

    def test_requested_existing_low_boundary_keeps_task_identity_and_is_not_duplicated(self):
        self.prepared['issues'] = [dict(issue_id='edge', kind='paragraph_boundary', page=1,
                                       source_ids=['s2','s1'], severity='low', reason='uncertain')]
        before = review.plan_tasks(self.document, self.prepared, 0, include_low=True)
        after = review.plan_tasks(self.document, self.prepared, 0, include_low=True, review_boundaries=[1])
        self.assertEqual(before, after)
        result = self.run_review(self.unchanged, review_boundaries=[1], max_calls=1, max_output_tokens=1000)
        self.assertEqual(result['stats']['new_calls'], 1)
        self.assertFalse(result['pending'])

    def test_explicit_page_is_full_image_and_offline_never_requests_it(self):
        self.prepared['issues'] = []
        result = self.run_review(review_pages=[3])
        self.assertEqual(result['stats']['new_calls'], 0)
        self.assertEqual(result['tasks'][0]['image_regions'], [dict(page=3,crop_box=[0.,0.,1.,1.])])
        self.assertEqual(result['pending'][0]['status'], 'offline_unreviewed')

    def test_invalid_or_obstructed_explicit_boundary_stops_before_a_request(self):
        callback = Mock(side_effect=self.unchanged)
        for boundary in [-1, 4, True]:
            with self.subTest(boundary=boundary), self.assertRaises(ValueError):
                self.run_review(callback, review_boundaries=[boundary])
        self.prepared['blocks'][2]['role'] = 'heading'
        with self.assertRaisesRegex(ValueError, 'adjacent visible body'):
            self.run_review(callback, review_boundaries=[1])
        callback.assert_not_called()

    def test_requested_scopes_accumulate_and_replay_without_more_budget(self):
        self.prepared['issues'] = []
        def join(prompt, pictures, **kwargs):
            answer = response(prompt)
            next(v for v in answer['decisions'] if v['source_id'] == 's2').update(
                status='edit', structure={'join_previous': True})
            return answer
        callback = Mock(side_effect=join)
        first = self.run_review(callback, review_boundaries=[1], max_calls=1, max_output_tokens=1000)
        self.assertTrue(first['blocks'][2]['join_previous'])
        second = self.run_review(callback, review_pages=[4], max_calls=1, max_output_tokens=1000)
        self.assertTrue(second['blocks'][2]['join_previous'])
        self.assertEqual(second['stats']['new_calls'], 0)
        self.assertEqual(second['stats']['calls'], 1)
        self.assertEqual(second['stats']['reserved_output_tokens'], 1000)
        self.assertEqual(second['stats']['cache_hits'], 1)
        self.assertEqual(second['pending'][0]['status'], 'budget_exhausted')
        self.assertIn(first['tasks'][0]['task_id'], [t['task_id'] for t in second['tasks']])
        third = self.run_review(callback, max_calls=1, max_output_tokens=1000)
        self.assertTrue(third['blocks'][2]['join_previous'])
        self.assertEqual(third['tasks'], second['tasks'])
        callback.assert_called_once()

    def test_requested_manual_task_survives_omitted_scope_flags(self):
        self.prepared['issues'] = []
        task = review.plan_tasks(self.document, self.prepared, 0, review_boundaries=[1])[0]
        answer = response(review._prompt(task, self.prepared['blocks']))
        next(v for v in answer['decisions'] if v['source_id'] == 's2').update(
            status='edit', structure={'join_previous': True})
        manual = {task['task_id']: dict(reviewer='test', evidence='Both original pages inspected.', response=answer)}
        first = self.run_review(review_boundaries=[1], manual_decisions=manual, max_calls=0, max_output_tokens=0)
        second = self.run_review(review_pages=[4], manual_decisions=manual, max_calls=0, max_output_tokens=0)
        self.assertTrue(first['blocks'][2]['join_previous'])
        self.assertTrue(second['blocks'][2]['join_previous'])
        self.assertEqual(second['stats']['calls'], 0)
        self.assertEqual(second['stats']['cache_hits'], 1)
        self.assertEqual(second['decisions'][0]['origin'], 'manual')

    def test_saved_requested_scopes_reject_different_input_identity(self):
        self.prepared['issues'] = []
        callback = Mock(side_effect=self.unchanged)
        self.run_review(callback, review_boundaries=[1], max_calls=1)
        before = (self.out / 'requested-scopes.json').read_bytes()
        original = copy.deepcopy(self.document)
        for field, value in [('input_digest', 'changed'), ('page_count', 6)]:
            with self.subTest(field=field):
                self.document[field] = value
                with self.assertRaisesRegex(ValueError, 'different original inputs'):
                    self.run_review(callback)
                self.document = copy.deepcopy(original)
        Path(self.document['pdf']).write_bytes(b'changed original PDF')
        with self.assertRaisesRegex(ValueError, 'different original inputs'):
            self.run_review(callback)
        self.assertEqual((self.out / 'requested-scopes.json').read_bytes(), before)
        callback.assert_called_once()

    def test_page_request_upgrades_existing_issue_without_duplicate_call(self):
        self.prepared['issues'][0]['severity'] = 'medium'
        original = review.plan_tasks(self.document, self.prepared, 0)[0]
        callback = Mock(side_effect=self.unchanged)
        result = self.run_review(callback, review_pages=[0], max_calls=1)
        self.assertEqual(len(result['tasks']), 1)
        task = result['tasks'][0]
        self.assertEqual(task['task_id'], original['task_id'])
        self.assertIn('requested_page', task['kinds'])
        self.assertEqual(task['image_regions'], [dict(page=0, crop_box=[0., 0., 1., 1.])])
        self.assertIn('entire original page', task['reason'])
        self.assertFalse(result['pending'])
        callback.assert_called_once()

    def test_full_page_upgrade_cannot_reuse_previous_cropped_cache(self):
        callback = Mock(side_effect=self.unchanged)
        cropped = self.run_review(callback, max_calls=2)
        full = self.run_review(callback, review_pages=[0], max_calls=2)
        self.assertEqual(cropped['tasks'][0]['task_id'], full['tasks'][0]['task_id'])
        self.assertNotEqual(cropped['decisions'][0]['cache_key'], full['decisions'][0]['cache_key'])
        self.assertEqual(full['stats']['new_calls'], 1)
        self.assertEqual(full['stats']['cache_hits'], 0)
        resumed = self.run_review(callback, max_calls=2)
        self.assertEqual(resumed['stats']['cache_hits'], 1)
        self.assertEqual(resumed['stats']['new_calls'], 0)
        self.assertEqual(callback.call_count, 2)

    def test_full_page_upgrade_keeps_manual_task_id(self):
        task = review.plan_tasks(self.document, self.prepared, 0)[0]
        answer = response(review._prompt(task, self.prepared['blocks']))
        manual = {task['task_id']: dict(reviewer='test', evidence='Entire original page inspected, including outside source bbox.', response=answer)}
        result = self.run_review(review_pages=[0], manual_decisions=manual, max_calls=0, max_output_tokens=0)
        self.assertFalse(result['pending'])
        self.assertEqual(result['stats']['calls'], 0)
        self.assertEqual(result['decisions'][0]['task_id'], task['task_id'])
        self.assertEqual(result['decisions'][0]['origin'], 'manual')

    def test_requested_boundary_skips_only_strictly_paired_notes(self):
        self.prepared['issues'] = []
        note = dict(source_id='note', page=1, order=1, role='footnote', text='Synthetic note',
                    footnote=dict(note_id='n', reference_source_id='s1'))
        self.prepared['blocks'].insert(2, note)
        callback = Mock(side_effect=self.unchanged)
        with self.assertRaisesRegex(ValueError, 'adjacent visible body'):
            self.run_review(callback, review_boundaries=[1])
        callback.assert_not_called()
        self.assertFalse((self.out / 'attempts').exists())
        ref = dict(note_source_id='note', note_id='n')
        self.prepared['blocks'][1]['note_ref_spans'] = [ref, ref]
        with self.assertRaisesRegex(ValueError, 'adjacent visible body'):
            self.run_review(callback, review_boundaries=[1])
        callback.assert_not_called()
        self.prepared['blocks'][1]['note_ref_spans'] = [ref]
        result = self.run_review(callback, review_boundaries=[1], max_calls=1)
        self.assertEqual(result['tasks'][0]['source_ids'], ['s1', 's2'])
        self.assertFalse(result['pending'])
        callback.assert_called_once()

    def test_precise_edit_and_cached_resume(self):
        self.prepared["blocks"][0]["display_text"] = "stale"
        callback = Mock(side_effect=lambda p, i, **k: response(p, edits=[dict(old="错", new="正")]))
        first = self.run_review(callback)
        self.assertEqual(first["blocks"][0]["text"], "甲正乙。")
        self.assertNotIn("display_text", first["blocks"][0])
        self.assertEqual(self.prepared["blocks"][0]["text"], "甲错乙。")
        self.assertEqual(first["operations"][0]["start"], 1)
        second = self.run_review(callback)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(second["blocks"], first["blocks"])
        self.assertEqual(second["stats"]["cache_hits"], 1)
        self.assertEqual(second["stats"]["unknown_usage_calls"], 1)
        self.assertEqual(second["stats"]["new_calls"], 0)

    def test_calls_and_output_ceilings_are_cumulative_and_reserved(self):
        callback = Mock(side_effect=self.unchanged)
        result = self.run_review(callback, sample_pages=2, max_calls=1, max_output_tokens=1000)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(callback.call_args.kwargs["max_output_tokens"], 1000)
        self.assertEqual(result["stats"]["reserved_output_tokens"], 1000)
        self.assertEqual(sum(p["status"] == "budget_exhausted" for p in result["pending"]), 2)
        second = self.run_review(callback, sample_pages=2, max_calls=10, max_output_tokens=1000)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(second["stats"]["input_tokens"], 80)
        self.assertEqual(second["stats"]["output_tokens"], 20)

    def test_zero_default_budget_never_calls_callback(self):
        callback = Mock(side_effect=AssertionError("unbudgeted call"))
        result = review.run_review(self.document, self.prepared, self.out, callback=callback, model="fake")
        callback.assert_not_called()
        self.assertTrue(all(p["status"] == "budget_exhausted" for p in result["pending"]))

    def test_input_estimate_limit_blocks_request(self):
        callback = Mock(side_effect=self.unchanged)
        result = self.run_review(callback, max_input_tokens=1)
        callback.assert_not_called()
        self.assertEqual(result["pending"][0]["status"], "input_estimate_budget_exhausted")

    def test_failed_attempt_has_request_response_time_and_keeps_reservation(self):
        error = RuntimeError("simulated upstream failure")
        error.review_response = {"error": "failed", "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
        callback = Mock(side_effect=error)
        result = self.run_review(callback, max_calls=1, max_output_tokens=1000)
        saved = json.loads(next((self.out / "attempts").glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(saved["request"]["max_output_tokens"], 1000)
        self.assertIn("images", saved["request"])
        self.assertEqual(saved["response"]["error"], "failed")
        self.assertGreaterEqual(saved["duration_seconds"], 0)
        self.assertEqual(result["stats"]["failed_calls"], 1)
        self.assertEqual(result["stats"]["output_tokens"], 2)
        second = self.run_review(callback)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(second["pending"][0]["status"], "previous_failure_or_interruption")

    def test_wrong_source_missing_source_and_duplicate_json_are_rejected(self):
        def wrong(prompt, _, **kwargs):
            value = response(prompt)
            value["decisions"][0]["source_id"] = "elsewhere"
            return value
        for callback in (wrong, lambda *a, **k: {"decisions": [], "systemic": None},
                         lambda *a, **k: '{"decisions":[],"decisions":[],"systemic":null}'):
            with self.subTest(callback=callback):
                self.out = Path(self.tmp.name) / str(id(callback))
                result = self.run_review(callback)
                self.assertEqual(result["pending"][0]["status"], "rejected")
                self.assertEqual(result["operations"], [])

    def test_prompt_lists_roles_and_invalid_alias_is_not_silently_converted(self):
        task = review.plan_tasks(self.document, self.prepared, sample_pages=0)[0]
        instructions = review._prompt(task, self.prepared["blocks"]).split("\nREQUEST=", 1)[0]
        self.assertIn("Allowed role values: " + json.dumps(sorted(review.ROLES)), instructions)
        self.assertIn("Use body for ordinary paragraphs", instructions)
        result = self.run_review(lambda p, i, **k: response(p, structure={"role": "paragraph"}))
        self.assertEqual(result["blocks"][0]["role"], "body")
        self.assertEqual(result["operations"], [])
        self.assertEqual(result["pending"][0]["status"], "rejected")
        self.assertEqual(result["stats"]["failed_calls"], 1)

    def test_ambiguous_empty_or_protected_literal_never_changes_source(self):
        cases = [("错错", "错", "正"), ("正文", "", "添"), ("e\u0301字", "e", "a"),
                 ("👍🏽字", "👍", "字"), ("🇨🇳字", "🇨", "字"),
                 ("前$^{①}$后", "①", "②"), ("甲正文", "正文", "[链接]"),
                 ("正文", "正文", ""), ("a" * 120, "a" * 120, "b")]
        for number, (text, old, new) in enumerate(cases):
            with self.subTest(text=text):
                self.out = Path(self.tmp.name) / f"invalid-{number}"
                self.prepared["blocks"][0]["text"] = text
                result = self.run_review(lambda p, i, **k: response(p, edits=[dict(old=old, new=new)]))
                self.assertEqual(result["blocks"][0]["text"], text)
                self.assertEqual(result["pending"][0]["status"], "rejected")

    def test_model_offsets_and_partial_application_rejected(self):
        result = self.run_review(lambda p, i, **k: response(p, edits=[dict(old="错", new="正", start=1)]))
        self.assertEqual(result["operations"], [])
        self.out = Path(self.tmp.name) / "partial"
        self.prepared["issues"][0]["source_ids"] = ["s0", "s1"]
        def invalid_second(prompt, pictures, **kwargs):
            answer = response(prompt, edits=[dict(old="错", new="正")])
            answer["decisions"][1]["edits"] = [dict(old="absent", new="x")]
            return answer
        result = self.run_review(invalid_second)
        self.assertEqual(result["operations"], [])
        self.assertTrue(all(b["text"] == "甲错乙。" for b in result["blocks"]))

    def test_ordinary_body_cannot_be_deleted_or_reclassified_as_furniture(self):
        for structure in ({"omitted": True}, {"role": "running_header"}, {"role": "non_text"}):
            self.out = Path(self.tmp.name) / next(iter(structure)) / str(next(iter(structure.values())))
            result = self.run_review(lambda p, i, **k: response(p, structure=structure))
            self.assertEqual(result["operations"], [])
            self.assertFalse(result["blocks"][0]["omitted"])

    def test_explicit_furniture_can_be_omitted(self):
        self.prepared["blocks"][0]["role"] = "running_header"
        self.prepared["issues"][0]["kind"] = "furniture_candidate"
        result = self.run_review(lambda p, i, **k: response(p, structure={"omitted": True}))
        self.assertTrue(result["blocks"][0]["omitted"])
        self.assertTrue(result["blocks"][0]["omission_reason"])
        self.assertEqual(result["blocks"][0]["role"], "running_furniture")

    def test_cross_page_task_supplies_both_original_pages(self):
        self.prepared["issues"][0]["source_ids"] = ["s0", "s1"]
        seen = []
        def check(prompt, pictures, **kwargs):
            seen.extend(p["page"] for p in pictures)
            answer = response(prompt)
            answer["decisions"][1].update(status="edit", structure={"join_previous": True})
            return answer
        result = self.run_review(check)
        self.assertEqual(seen, [0, 1])
        self.assertTrue(result["blocks"][1]["join_previous"])

    def test_uncertain_is_cached_but_remains_pending(self):
        callback = Mock(side_effect=lambda p, i, **k: response(p, status="uncertain"))
        result = self.run_review(callback)
        self.assertEqual(result["pending"][0]["status"], "uncertain")
        self.assertEqual(self.run_review(callback)["pending"][0]["status"], "uncertain")
        self.assertEqual(callback.call_count, 1)

    def test_input_pdf_text_model_and_schema_invalidate_cache(self):
        callback = Mock(side_effect=self.unchanged)
        self.run_review(callback)
        self.document["input_digest"] = "input-v2"
        self.run_review(callback)
        self.prepared["blocks"][0]["text"] += "改"
        self.run_review(callback)
        Path(self.document["pdf"]).write_bytes(b"changed original")
        self.run_review(callback)
        self.run_review(callback, model="another-model")
        with patch.object(review, "SCHEMA", "new-schema"):
            self.run_review(callback)
        self.assertEqual(callback.call_count, 6)

    def test_manual_is_distinct_from_model_and_needs_provenance(self):
        task = review.plan_tasks(self.document, self.prepared, sample_pages=0)[0]
        answer = response(review._prompt(task, self.prepared["blocks"]), edits=[dict(old="错", new="正")])
        manual = {task["task_id"]: dict(reviewer="human-reviewer", evidence="Original PDF page 1 inspected.", response=answer)}
        result = self.run_review(manual_decisions=manual)
        self.assertEqual(result["stats"]["calls"], 0)
        self.assertEqual(result["decisions"][0]["origin"], "manual")
        self.assertEqual(result["operations"][0]["origin"], "manual")
        self.assertEqual(result["blocks"][0]["text"], "甲正乙。")

    def test_sampling_is_deterministic_unflagged_and_systemic_does_not_expand(self):
        first = review.plan_tasks(self.document, self.prepared, sample_pages=2, seed=123)
        second = review.plan_tasks(self.document, self.prepared, sample_pages=2, seed=123)
        self.assertEqual(first, second)
        self.assertNotIn(0, [t["page"] for t in first if t["sample"]])
        callback = Mock(side_effect=lambda p, i, **k: response(p, systemic={"kind": "recurring", "reason": "Multiple similar visible defects."}))
        result = self.run_review(callback, sample_pages=2, max_calls=1)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(len(result["expansion_proposals"]), 1)
        self.assertFalse(result["expansion_proposals"][0]["executed"])

    def test_local_queue_spends_remaining_budget_on_low_tasks_and_replays(self):
        self.prepared['issues'].insert(0, dict(issue_id='later', kind='paragraph_boundary', page=2,
            source_ids=['s1', 's2'], severity='low', reason='Check the printed paragraph boundary'))
        callback = Mock(side_effect=self.unchanged)
        first = self.run_review(callback, local_queue=True, max_calls=1)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(first['tasks'][0]['issue_ids'], ['i0'])
        self.assertEqual(first['pending'][0]['status'], 'budget_exhausted')
        second = self.run_review(callback, local_queue=True, max_calls=2)
        self.assertEqual(second['stats']['new_calls'], 1)
        self.assertEqual(second['pending'], [])
        third = self.run_review(callback, local_queue=True, max_calls=2)
        self.assertEqual(third['stats']['new_calls'], 0)
        self.assertEqual(third['stats']['reviewed_units'], 2)

    def test_low_priority_issues_are_reported_without_requests(self):
        self.prepared["issues"][0]["severity"] = "low"
        callback = Mock(side_effect=self.unchanged)
        result = self.run_review(callback)
        callback.assert_not_called()
        self.assertEqual(len(result["tasks"]), 1)
        self.assertEqual(len(result["pending"]), 1)
        self.assertEqual(result["tasks"][0]["severity"], "low")
        self.assertEqual(result["stats"]["selected_units"], 0)
        self.assertEqual(result["pending"][0]["status"], "low_priority_unreviewed")
        self.assertEqual(result["pending"][0]["task_id"], result["tasks"][0]["task_id"])
        self.assertEqual(review.plan_tasks(self.document, self.prepared, sample_pages=0), [])

    def test_low_tasks_append_without_changing_existing_tasks_or_random_eligibility(self):
        original = review.plan_tasks(self.document, self.prepared, sample_pages=3)
        self.prepared["issues"].append(dict(issue_id="low", kind="paragraph_boundary", page=0,
                                           source_ids=["s0"], severity="low", reason="boundary uncertain"))
        expanded = review.plan_tasks(self.document, self.prepared, sample_pages=3, include_low=True)
        self.assertEqual(expanded[:-1], original)
        self.assertEqual(expanded[-1]["severity"], "low")
        self.prepared["issues"] = self.prepared["issues"][1:]
        sampled = review.plan_tasks(self.document, self.prepared, sample_pages=5, include_low=True)
        self.assertIn(0, [t["page"] for t in sampled if t["sample"]])

    def test_explicit_low_task_selection_and_cached_default_resume(self):
        self.prepared["issues"][0]["severity"] = "low"
        task = review.plan_tasks(self.document, self.prepared, sample_pages=0, include_low=True)[0]
        callback = Mock(side_effect=self.unchanged)
        first = self.run_review(callback, task_ids=[task["task_id"]])
        self.assertFalse(first["pending"])
        self.assertEqual(callback.call_count, 1)
        resumed = self.run_review(callback)
        self.assertFalse(resumed["pending"])
        self.assertEqual(resumed["stats"]["cache_hits"], 1)
        self.assertEqual(callback.call_count, 1)

    def test_manual_cross_page_join_skips_paired_note_omitted_header_and_empty_block(self):
        from engine.v050.local import prepare
        rows = []
        for page in range(2, 5):
            rows.extend([
                dict(source_id=f"h{page}", page=page, order=0, kind="header", text="共同页眉",
                     bbox=[.3, .08, .7, .105], level=0, continues_prev=False),
                dict(source_id=f"b{page}", page=page, order=2 if page == 3 else 1, kind="text",
                     text="合成测试正文" * 25 + ("①继续" if page == 2 else "。"),
                     bbox=[.1, .2, .9, .78], level=0, continues_prev=False)])
            if page == 2:
                rows.append(dict(source_id="note", page=page, order=2, kind="page_footnote", text="① 合成测试注体。",
                                 bbox=[.1, .85, .9, .9], level=0, continues_prev=False))
            if page == 3:
                rows.insert(-1, dict(source_id="empty", page=page, order=1, kind="text", text="  ",
                                     bbox=[.1, .15, .9, .18], level=0, continues_prev=False))
        self.document["blocks"] = rows
        self.prepared = prepare(self.document)
        sources = {b["source_id"]: b for b in self.prepared["blocks"]}
        self.assertTrue(sources["note"]["footnote"])
        self.assertTrue(sources["h3"]["omitted"])
        self.assertFalse(sources["b3"]["join_previous"])
        task = next(t for t in review.plan_tasks(self.document, self.prepared, sample_pages=0, include_low=True)
                    if set(t["source_ids"]) == {"b2", "b3"})
        answer = response(review._prompt(task, self.prepared["blocks"]))
        next(v for v in answer["decisions"] if v["source_id"] == "b3").update(
            status="edit", structure={"join_previous": True})
        manual = {task["task_id"]: dict(reviewer="test-reviewer", evidence="Synthetic original page boundary inspected.", response=answer)}
        result = self.run_review(manual_decisions=manual)
        self.assertEqual(result["stats"]["calls"], 0)
        self.assertTrue(next(b for b in result["blocks"] if b["source_id"] == "b3")["join_previous"])
        self.assertTrue(all(p.get("task_id") != task["task_id"] for p in result["pending"]))
        self.assertEqual(result["decisions"][0]["origin"], "manual")
        # An unpaired note, including stale note metadata without its reference,
        # must remain a visible boundary and cannot be silently crossed.
        for stale_metadata in (False, True):
            self.out = Path(self.tmp.name) / f"unpaired-{stale_metadata}"
            sources["b2"].pop("note_ref_spans", None)
            if not stale_metadata:
                sources["note"].pop("footnote", None)
            else:
                sources["note"]["footnote"] = dict(note_id="stale", reference_source_id="b2")
            rejected = self.run_review(manual_decisions=manual)
            self.assertFalse(next(b for b in rejected["blocks"] if b["source_id"] == "b3")["join_previous"])
            self.assertTrue(any(p.get("task_id") == task["task_id"] and p["status"] == "rejected"
                                for p in rejected["pending"]))

    def test_real_process_exit_after_response_recovers_without_call(self):
        # Terminate the actual subprocess between response durability and unit commit.
        script = "\n".join([
            "import json, os", "from pathlib import Path", "from engine.v050 import review",
            "from tests.test_v050_review import images, response",
            "document=" + repr(self.document), "prepared=" + repr(self.prepared),
            "save=review._save", "def interrupted(path, value):",
            "    if Path(path).parent.name == 'units': os._exit(31)",
            "    save(path, value)", "review._save=interrupted",
            "def callback(prompt, pictures, **kwargs): return response(prompt)",
            "review.run_review(document, prepared, " + repr(str(self.out)) + ", callback=callback, model='fake-model', max_calls=10, max_output_tokens=10000, per_call_output_tokens=1000, sample_pages=0, image_loader=images)"])
        result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1], capture_output=True)
        self.assertEqual(result.returncode, 31, result.stderr.decode(errors="replace"))
        callback = Mock(side_effect=AssertionError("paid response must not be requested again"))
        resumed = self.run_review(callback)
        callback.assert_not_called()
        self.assertEqual(resumed["stats"]["calls"], 1)
        self.assertEqual(resumed["stats"]["cache_hits"], 1)
        self.assertFalse(resumed["pending"])

    def test_real_process_exit_during_request_keeps_ambiguous_reservation(self):
        script = "\n".join([
            "import os", "from engine.v050 import review", "from tests.test_v050_review import images",
            "document=" + repr(self.document), "prepared=" + repr(self.prepared),
            "def callback(prompt, pictures, **kwargs): os._exit(32)",
            "review.run_review(document, prepared, " + repr(str(self.out)) + ", callback=callback, model='fake-model', max_calls=1, max_output_tokens=1000, per_call_output_tokens=1000, sample_pages=0, image_loader=images)"])
        result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1], capture_output=True)
        self.assertEqual(result.returncode, 32, result.stderr.decode(errors="replace"))
        callback = Mock(side_effect=AssertionError("ambiguous paid request must not be retried"))
        resumed = self.run_review(callback)
        callback.assert_not_called()
        self.assertEqual(resumed["pending"][0]["status"], "previous_failure_or_interruption")
        self.assertEqual(resumed["stats"]["reserved_output_tokens"], 1000)
        self.assertEqual(resumed["stats"]["unknown_usage_calls"], 1)

    def test_nous_adapter_makes_one_physical_attempt_even_on_transport_failure(self):
        client = Mock(model="fake-model", _send_lock=threading.Lock(), record=None)
        client._send_once.side_effect = RuntimeError("upstream timeout")
        adapter = review.NousAdapter(client)
        result = self.run_review(adapter, max_calls=1, max_output_tokens=1000)
        self.assertEqual(client._send_once.call_count, 1)
        client._send.assert_not_called()
        self.assertEqual(client._send_once.call_args.args[1]["max_completion_tokens"], 1000)
        self.assertEqual(result["stats"]["calls"], 1)
        self.assertEqual(result["stats"]["failed_calls"], 1)

    def test_page_without_sources_is_inspected_without_synthesizing_content(self):
        self.prepared["blocks"] = [b for b in self.prepared["blocks"] if b["page"] != 0]
        self.prepared["issues"][0].update(source_ids=[], kind="unparsed_page")
        seen = []
        def missing(prompt, pictures, **kwargs):
            seen.extend(p["page"] for p in pictures)
            return {"decisions": [], "systemic": {"kind": "missing_source_content", "reason": "Visible paragraph has no parser block."}}
        result = self.run_review(missing)
        self.assertEqual(seen, [0])
        self.assertEqual(len(result["blocks"]), 4)
        self.assertFalse(result["operations"])
        self.assertEqual(result["pending"][0]["status"], "expansion_proposed")
        self.assertLessEqual(len(result["expansion_proposals"][0]["proposed_pages"]), 4)

    def test_blank_unmapped_page_can_receive_an_empty_decision(self):
        self.prepared["issues"][0].update(source_ids=[], kind="unparsed_page")
        result = self.run_review(lambda *a, **k: {"decisions": [], "systemic": None})
        self.assertFalse(result["pending"])
        self.assertEqual(result["stats"]["confirmed_units"], 1)

    def test_combined_edits_cannot_delete_whole_source(self):
        self.prepared["blocks"][0]["text"] = "甲乙"
        result = self.run_review(lambda p, i, **k: response(p, edits=[dict(old="甲", new=""), dict(old="乙", new="")]))
        self.assertEqual(result["blocks"][0]["text"], "甲乙")
        self.assertEqual(result["pending"][0]["status"], "rejected")

    def test_full_provider_response_and_adapter_timeout(self):
        def full(prompt, pictures, **kwargs):
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(response(prompt))}}],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 11}}
        result = self.run_review(full)
        self.assertEqual(result["stats"]["input_tokens"], 7)
        self.assertEqual(result["stats"]["output_tokens"], 11)
        client = Mock(model="fake-model", _send_lock=threading.Lock(), record=None, timeout=300)
        def send(action, body):
            self.assertEqual(client.timeout, 15)
            return {"model": "fake-model", "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
        client._send_once.side_effect = send
        review.NousAdapter(client, timeout=15)("prompt", [], max_output_tokens=100)
        self.assertEqual(client.timeout, 300)

    def test_failed_unit_write_recovers_recorded_response_without_call(self):
        callback = Mock(side_effect=self.unchanged)
        original_save = review._save
        def disk_failure(path, value):
            if Path(path).parent.name == "units":
                raise OSError("disk temporarily unavailable")
            return original_save(path, value)
        with patch.object(review, "_save", side_effect=disk_failure):
            first = self.run_review(callback)
        self.assertEqual(first["pending"][0]["status"], "rejected")
        second = self.run_review(callback)
        self.assertEqual(callback.call_count, 1)
        self.assertFalse(second["pending"])

    def test_schedule_prioritizes_nominated_problems_then_samples_then_empty_pages(self):
        self.prepared["issues"].append(dict(issue_id="empty", kind="unparsed_page", page=1,
                                             source_ids=[], severity="medium", reason="No registered parser sources."))
        tasks = review.plan_tasks(self.document, self.prepared, sample_pages=2)
        self.assertEqual(tasks[0]["kind"], "suspicious_glyph")
        self.assertTrue(tasks[1]["sample"])
        self.assertTrue(tasks[2]["sample"])
        self.assertEqual(tasks[-1]["kind"], "unparsed_page")
        seen = []
        def checked(prompt, pictures, **kwargs):
            seen.append(json.loads(prompt.split("\nREQUEST=", 1)[1])["task"]["kind"])
            return response(prompt)
        result = self.run_review(checked, sample_pages=2, max_calls=2)
        self.assertEqual(seen, ["suspicious_glyph", "page_sample"])
        self.assertEqual(sum(p["status"] == "budget_exhausted" for p in result["pending"]), 2)

    def test_crop_geometry_preserves_original_page_mapping_and_fallbacks(self):
        self.prepared["blocks"][0]["bbox"] = [.3, .4, .6, .5]
        task = review.plan_tasks(self.document, self.prepared, sample_pages=0)[0]
        self.assertEqual(task["image_regions"], [{"page": 0, "crop_box": [.25, .34, .65, .56]}])
        self.assertIn("original full-page coordinates", review._prompt(task, self.prepared["blocks"]))
        self.prepared["blocks"][0]["bbox"] = None
        fallback = review.plan_tasks(self.document, self.prepared, sample_pages=0)[0]
        self.assertEqual(fallback["image_regions"][0]["crop_box"], [0, 0, 1, 1])
        sampled = review.plan_tasks(self.document, self.prepared, sample_pages=1)[1]
        self.assertEqual(sampled["image_regions"][0]["crop_box"], [0, 0, 1, 1])

    def test_cross_page_crops_are_separate_and_use_each_pages_original_boxes(self):
        self.prepared["issues"][0]["source_ids"] = ["s0", "s1"]
        self.prepared["blocks"][0]["bbox"] = [.1, .7, .9, .95]
        self.prepared["blocks"][1]["bbox"] = [.1, .05, .9, .3]
        task = review.plan_tasks(self.document, self.prepared, sample_pages=0)[0]
        self.assertEqual(task["image_regions"], [
            {"page": 0, "crop_box": [.05, .64, .95, 1.]},
            {"page": 1, "crop_box": [.05, 0., .95, .36]},
        ])

    def test_actual_pdf_crop_is_smaller_and_samples_keep_full_page(self):
        import pymupdf
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=600, height=800)
            page.insert_text((200, 350), "original pixels")
            pdf.save(self.document["pdf"])
        self.prepared["blocks"][0]["bbox"] = [.3, .4, .6, .5]
        self.document["blocks"] = copy.deepcopy(self.prepared["blocks"][:1])
        task = review.plan_tasks(self.document, self.prepared, sample_pages=0)[0]
        cropped = review.render_images(self.document, task)[0]
        sampled_task = dict(task, sample=True)
        sampled_task["image_regions"] = review._image_regions(self.document["blocks"], sampled_task)
        sampled = review.render_images(self.document, sampled_task)[0]
        self.assertEqual(cropped["page"], 0)
        self.assertEqual(cropped["crop_box"], [.25, .34, .65, .56])
        self.assertLess(cropped["width"], sampled["width"])
        self.assertLess(cropped["height"], sampled["height"])
        self.assertEqual((sampled["width"], sampled["height"]), (1200, 1600))
        self.assertEqual(sampled["crop_box"], [0, 0, 1, 1])

    def test_task_selection_preserves_full_plan_and_out_of_scope_pending(self):
        tasks = review.plan_tasks(self.document, self.prepared, sample_pages=2)
        chosen = tasks[1]["task_id"]
        callback = Mock(side_effect=self.unchanged)
        result = self.run_review(callback, sample_pages=2, task_ids=[chosen])
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(result["tasks"], tasks)
        self.assertEqual(result["decisions"][0]["task_id"], chosen)
        self.assertEqual(sum(p["status"] == "outside_selected_scope" for p in result["pending"]), 2)
        empty = self.run_review(callback, sample_pages=2, task_ids=[])
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(len(empty["pending"]), 2)
        self.assertEqual(empty["stats"]["cache_hits"], 1)

    def test_unknown_task_selection_is_rejected_before_any_request(self):
        callback = Mock(side_effect=self.unchanged)
        with self.assertRaisesRegex(ValueError, "unknown task IDs"):
            self.run_review(callback, task_ids=["misspelled-task"])
        callback.assert_not_called()
        self.assertFalse((self.out / "attempts").exists())

    def test_selection_does_not_reset_ledger_or_change_a_units_cache_key(self):
        tasks = review.plan_tasks(self.document, self.prepared, sample_pages=1)
        callback = Mock(side_effect=self.unchanged)
        first = self.run_review(callback, sample_pages=1, task_ids=[tasks[0]["task_id"]], max_calls=1)
        again = self.run_review(callback, sample_pages=1, task_ids=None, max_calls=1)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(first["decisions"][0]["cache_key"], again["decisions"][0]["cache_key"])
        self.assertEqual(again["stats"]["cache_hits"], 1)
        self.assertEqual(again["stats"]["calls"], 1)
        self.assertEqual(again["pending"][0]["status"], "budget_exhausted")

    def test_unselected_manual_decision_is_not_applied(self):
        task = review.plan_tasks(self.document, self.prepared, sample_pages=0)[0]
        answer = response(review._prompt(task, self.prepared["blocks"]), edits=[dict(old="错", new="正")])
        manual = {task["task_id"]: dict(reviewer="human", evidence="Original pixels", response=answer)}
        result = self.run_review(manual_decisions=manual, task_ids=[])
        self.assertFalse(result["operations"])
        self.assertEqual(result["blocks"][0]["text"], "甲错乙。")
        self.assertEqual(result["pending"][0]["status"], "outside_selected_scope")

    def test_completed_edit_is_retained_when_later_selection_targets_another_page(self):
        tasks = review.plan_tasks(self.document, self.prepared, sample_pages=1)
        def checked(prompt, pictures, **kwargs):
            task = json.loads(prompt.split("\nREQUEST=", 1)[1])["task"]
            return response(prompt, edits=[dict(old="错", new="正")] if not task["sample"] else None)
        callback = Mock(side_effect=checked)
        first = self.run_review(callback, sample_pages=1, task_ids=[tasks[0]["task_id"]], max_calls=2)
        self.assertEqual(first["blocks"][0]["text"], "甲正乙。")
        second = self.run_review(callback, sample_pages=1, task_ids=[tasks[1]["task_id"]], max_calls=2)
        self.assertEqual(second["blocks"][0]["text"], "甲正乙。")
        self.assertEqual(callback.call_count, 2)
        self.assertEqual(second["stats"]["cache_hits"], 1)


if __name__ == "__main__":
    unittest.main()
