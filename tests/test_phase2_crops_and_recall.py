import copy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from threading import Barrier, Event, Lock, get_ident
import unittest
from unittest.mock import patch

import pymupdf
from PIL import Image, ImageDraw

from engine.v050.review import plan_tasks, run_review
from engine.v060.focused_review import decode, encode
from engine.v060.local import ordinal_headings, prepare
from engine.v060.local_images import render_local_images
from engine.v060.runtime_review import RuntimeProtocol
from engine.v060.visual_candidates import _blank_evidence, _centered_gap_candidates, detect, nominate


def block(sid, order, text, bbox, *, page=0, role='body', **properties):
    kind = 'paragraph_title' if role == 'heading' else 'text'
    return dict(source_id=sid, page=page, order=order, text=text, bbox=bbox, role=role,
                kind=kind, omitted=False, level=None, continues_prev=False, raw={}) | properties


def issue(sid, page=0, kind='suspicious_text'):
    return dict(issue_id=sid, source_ids=[sid], page=page, kind=kind, severity='high', reason='fixture')


def task_from_prompt(prompt):
    return json.loads(prompt.split('REQUEST=', 1)[1])['task']


class BlankAndGapTests(unittest.TestCase):
    def test_blank_dust_vs_one_real_mark(self):
        mask = Image.new('L', (1000, 1400))
        d = ImageDraw.Draw(mask)
        d.point((70, 200), fill=255)
        d.point((907, 1100), fill=255)
        d.point((908, 1101), fill=255)
        blank = _blank_evidence(mask)
        self.assertEqual(blank['speck_pixels_removed'], 3)
        self.assertEqual(blank['significant_components'], 0)
        self.assertGreater(blank['ink_ratio'], 0)
        d.line((300, 350, 650, 350), fill=255)
        self.assertTrue(_blank_evidence(mask)['decorative_rule'])
        for rect in [(450, 400, 465, 402), (450, 400, 452, 403), (450, 400, 450, 405)]:
            with self.subTest(rect=rect):
                marked = mask.copy()
                ImageDraw.Draw(marked).rectangle(rect, fill=255)
                self.assertIsNone(_blank_evidence(marked))
        d.line((300, 370, 650, 370), fill=255)
        self.assertIsNone(_blank_evidence(mask))
        d.rectangle((200, 400, 500, 500), fill=255)
        with patch('engine.v060.visual_candidates._ink_components', side_effect=AssertionError('dense fast path')):
            self.assertIsNone(_blank_evidence(mask))

    def test_secondary_blank_threshold_tolerates_pale_dust_but_rejects_faint_glyphs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pale.pdf'
            with pymupdf.open() as pdf:
                dust_page = pdf.new_page(width=500, height=700)
                dust_page.draw_rect((100, 200, 101.5, 203.0), color=None, fill=(210 / 255, 210 / 255, 210 / 255))
                glyph_page = pdf.new_page(width=500, height=700)
                glyph_page.draw_rect((240, 340, 248, 348), color=None, fill=(200 / 255, 200 / 255, 200 / 255))
                pdf.save(path)
            document = dict(pdf=str(path), input_digest='pale', page_count=2, blocks=[], markdown='',
                            input_hashes=dict(pdf=sha256(path.read_bytes()).hexdigest(), assets={}))
            prepared = dict(blocks=[], issues=[
                dict(issue_id='u0', source_ids=[], page=0, kind='unparsed_page', severity='medium', reason='blank'),
                dict(issue_id='u1', source_ids=[], page=1, kind='unparsed_page', severity='medium', reason='faint'),
            ], stats={})
            inventory = detect(document, prepared)
            self.assertIn('0', inventory['blank_pages'])
            self.assertNotIn('1', inventory['blank_pages'])

    def test_centered_single_stroke_and_gap_filters(self):
        mask = Image.new('L', (1000, 1000))
        d = ImageDraw.Draw(mask)
        d.line((91, 0, 91, 999), fill=255)
        d.rectangle((489, 466, 510, 468), fill=255)
        d.point((482, 465), fill=255)
        upper = block('upper', 0, '前文', [.2, .35, .8, .40])
        lower = block('lower', 2, '后文', [.2, .55, .8, .60])
        rows = [upper, lower]
        result = _centered_gap_candidates(rows, mask)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['bbox'], [.489, .466, .511, .469])
        self.assertEqual(result[0]['cue']['ink_pixels'], 66)
        for tag in ('image', 'chart', 'figure'):
            self.assertEqual(_centered_gap_candidates(rows + [dict(kind=tag)], mask), [])
        self.assertEqual(_centered_gap_candidates([upper, dict(lower, omitted=True)], mask), [])
        covered = block('covered', 1, '已识别', [.48, .45, .52, .48], omitted=True)
        self.assertEqual(_centered_gap_candidates([upper, covered, lower], mask), [])
        for y, x in ((419, 490), (466, 260)):
            rejected = Image.new('L', mask.size)
            ImageDraw.Draw(rejected).rectangle((x, y, x + 21, y + 2), fill=255)
            short_gap = dict(lower, bbox=[.2, .439, .8, .60]) if y == 419 else lower
            self.assertEqual(_centered_gap_candidates([upper, short_gap], rejected), [])

    def test_raster_gap_to_validated_addition_and_promotion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'synthetic.pdf'
            with pymupdf.open() as pdf:
                page = pdf.new_page(width=500, height=500)
                page.draw_rect((46, 0, 46.5, 500), color=None, fill=(0, 0, 0))
                for rect in ((243, 231, 257, 233), (239, 237, 261, 239)):
                    page.draw_rect(rect, color=None, fill=(0, 0, 0))
                pdf.save(path)
            rows = [block('chapter', 0, '章节', [.3, .21, .7, .24], role='heading', level=1),
                    block('one', 1, '一', [.48, .30, .52, .31], role='heading', level=2),
                    block('upper', 2, '这是上一段。', [.2, .33, .8, .4]),
                    block('lower', 3, '这是下一段。', [.2, .53, .8, .62])]
            document = dict(pdf=str(path), input_digest='synthetic', page_count=1, blocks=rows, markdown='',
                            input_hashes=dict(pdf=sha256(path.read_bytes()).hexdigest(), assets={}))
            prepared = dict(blocks=rows, issues=[], stats={})
            inventory = detect(document, prepared)
            candidate, = inventory['pages'][0]['missing']
            self.assertTrue(candidate['centered_section_gap'])
            self.assertEqual((candidate['after'], candidate['before']), ('upper', 'lower'))
            self.assertEqual(candidate['cue']['components'], 2)
            task, = plan_tasks(document, nominate(prepared, inventory), sample_pages=0)
            self.assertEqual(task['image_regions'], [dict(page=0, crop_box=candidate['crop_box'])])
            box = task['image_regions'][0]['crop_box']
            self.assertLess(box[1], rows[2]['bbox'][3])
            self.assertGreater(box[3], rows[3]['bbox'][1])
            self.assertLess(box[2] - box[0], .18)

            def transcribe(prompt, images, **kwargs):
                focused, schema, state = encode(json.loads(prompt.split('REQUEST=', 1)[1]))
                self.assertIn('居中留白', focused)
                self.assertIn('continues_previous=false', focused)
                self.assertIn('literal=""', focused)
                self.assertEqual(set(schema['required']), {'literal', 'continues_previous', 'uncertain'})
                answer = dict(literal='', continues_previous=False, uncertain=False)
                self.assertEqual(json.loads(decode(json.dumps(answer), state))['source_additions'], [])
                return decode(json.dumps(dict(answer, literal='二')), state)

            protocol = RuntimeProtocol(document, root)
            reviewed = run_review(document, nominate(prepared, inventory), root / 'review', callback=transcribe,
                                  model='fixture', sample_pages=0, protocol=protocol, image_loader=render_local_images,
                                  max_calls=1, per_call_output_tokens=64, max_output_tokens=64)
            self.assertEqual(reviewed['pending'], [])
            augmented, _, stats, _, pending = protocol.materialize(reviewed, root)
            self.assertEqual((stats['added_sources'], pending), (1, []))
            self.assertEqual(document['blocks'], rows)
            final = prepare(augmented, ('ordinal_headings',))
            added, = [row for row in final['blocks'] if row.get('origin') == 'runtime_model']
            self.assertEqual((added['text'], added['role'], added['level']), ('二', 'heading', 2))


class FurnitureAndOrdinalTests(unittest.TestCase):
    def test_furniture_crop_formula_and_unchanged_response_schema(self):
        cases = [([.1, .03, .4, .06], [0., 0., 1., .24]),
                 ([.3, .19, .6, .22344], [0., 0., 1., .3234]),
                 ([.1, .3, .4, .33], [0., 0., 1., .35]),
                 ([.45, .93, .55, .95], [0., .76, 1., 1.]),
                 ([.45, .80344, .55, .84], [0., .7034, 1., 1.]),
                 ([.45, .67, .55, .70], [0., .65, 1., 1.]),
                 ([.45, .48, .55, .51], [0., 0., 1., 1.]), (None, [0., 0., 1., 1.])]
        for bbox, crop in cases:
            with self.subTest(bbox=bbox):
                source = block('target', 0, '边注', bbox, role='furniture_candidate')
                candidate = dict(source_id='target', bbox=bbox)
                concern = dict(issue('target', kind='visual_furniture'),
                               visual_candidates=dict(kind='furniture', items=[candidate]))
                task, = plan_tasks(dict(page_count=1), dict(blocks=[source], issues=[concern]), sample_pages=0)
                self.assertEqual(task['image_regions'], [dict(page=0, crop_box=crop)])
                request = dict(task=task, targets=[source])
                prompt, schema, state = encode(request)
                full_page = crop == [0., 0., 1., 1.]
                self.assertIn('附图是完整书页' if full_page else '包含页边区域及紧邻正文', prompt)
                self.assertEqual(schema['required'], ['answer'])
                self.assertIsNone(json.loads(decode('{"answer":"keep"}', state))['decisions'][0]['structure'])
                task['visual_candidates']['items'][0]['header_separator'] = {'bbox': [.1, .1, .9, .101]}
                prompt, schema, state = encode(request)
                self.assertEqual(schema['required'], ['position'])
                self.assertEqual('完整书页' in prompt, full_page)

    def test_bare_families_use_distinct_same_chapter_siblings(self):
        for numeral, first, second, family, height in [('一', '二', '三', 'bare_zh', .002),
                                                       ('1', '2', '3', 'bare_num', .02)]:
            with self.subTest(family=family):
                box = [.46, .50, .54, .50 + height]
                candidate = block('candidate', 1, numeral, box)
                chapter = block('chapter', 0, '章节', [.2, .22, .8, .25], role='heading', level=1)
                peer1 = block('peer1', 2, first, box, role='heading', level=2)
                peer2 = block('peer2', 3, second, box, role='heading', level=2)
                def changes(rows):
                    return ordinal_headings({}, dict(blocks=rows))

                self.assertFalse(changes([chapter, candidate, peer1])[0])
                self.assertFalse(changes([chapter, candidate, peer1, dict(peer2, text=first)])[0])
                self.assertFalse(changes([chapter, candidate, peer1, dict(peer2, level=3)])[0])
                self.assertFalse(changes([chapter, candidate, peer1, dict(peer2, omitted=True)])[0])
                runtime = dict(candidate, origin='runtime_model', relation={'kind': 'independent'})
                for source, peers in ((candidate, [peer1, peer2]), (runtime, [peer1])):
                    rows = [chapter, source, *peers]
                    original = copy.deepcopy(rows)
                    promoted, events = changes(rows)
                    self.assertEqual(promoted, {'candidate': dict(role='heading', level=2)})
                    self.assertEqual(events[0]['evidence']['family'], family)
                    self.assertEqual(rows, original)
                for mutation in (dict(bbox=[.46, .9, .54, .92]), dict(bbox=[.1, .5, .18, .52]),
                                 dict(bbox=[.1, .5, .9, .52]), dict(bbox=[.46, .5, .54, .501]),
                                 dict(join_previous=True), dict(omitted=True), dict(relation={'kind': 'continue'})):
                    self.assertFalse(changes([chapter, dict(runtime, **mutation), peer1, peer2])[0])
                another = dict(chapter, source_id='other', page=1)
                self.assertFalse(changes([chapter, candidate, another, dict(peer1, page=1), dict(peer2, page=1)])[0])


class ParallelReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.document = dict(pdf=str(self.root / 'unused.pdf'), input_digest='fixture', page_count=5)
        self.prepared = dict(blocks=[block(str(p), 0, 'before', [.2, .3, .8, .4], page=p) for p in range(5)],
                             issues=[issue(str(p), p) for p in range(5)])
        self.document['blocks'] = self.prepared['blocks']
        self.tasks = plan_tasks(self.document, self.prepared, sample_pages=0)

    def review(self, out, callback, **options):
        defaults = dict(callback=callback, model='fixture', max_calls=5, max_output_tokens=320,
                        per_call_output_tokens=64, sample_pages=0,
                        image_loader=lambda doc, task: [dict(page=p, base64_png='AA==') for p in task['pages']])
        return run_review(self.document, self.prepared, out, **(defaults | options))

    @staticmethod
    def answer(task):
        return dict(decisions=[dict(source_id=sid, status='edit', edits=[dict(old='before', new='after')],
                                    structure=None, reason='synthetic original reading') for sid in task['source_ids']],
                    systemic=None)

    def test_parallel_attempts_are_reserved_and_runtime_commits_follow_plan_order(self):
        main_thread = get_ident()
        validated = []
        test = self

        class OrderedProtocol(RuntimeProtocol):
            def validate(self, response, task, blocks, allowed, **kwargs):
                test.assertEqual(get_ident(), main_thread)
                test.assertEqual(task['page'], len(validated))
                test.assertEqual([b['text'] for b in blocks[:len(validated)]], ['after'] * len(validated))
                validated.append(task['page'])
                return super().validate(response, task, blocks, allowed, **kwargs)

        barrier, second_saved = Barrier(2), Event()
        out = self.root / 'parallel'
        def callback(prompt, images, *, max_output_tokens):
            task = task_from_prompt(prompt)
            page = task['page']
            receipt = json.loads((out / 'attempts' / f'{page + 1:06d}.json').read_bytes())
            self.assertEqual((receipt['status'], receipt['task_id'], receipt['request']['prompt']),
                             ('started', task['task_id'], prompt))
            if page in {0, 1}:
                barrier.wait(timeout=5)
            if page == 0:
                self.assertTrue(second_saved.wait(5))
            return self.answer(task)

        from engine.v050.review import _save
        def observe_save(path, value):
            _save(path, value)
            if Path(path).name == '000002.json' and value.get('status') == 'response_received':
                second_saved.set()

        with patch('engine.v050.review._save', side_effect=observe_save):
            concurrent = self.review(out, callback, max_workers=2, protocol=OrderedProtocol(self.document, out))
        self.assertEqual(validated, list(range(5)))
        serial = self.review(self.root / 'serial', lambda prompt, *a, **k: self.answer(task_from_prompt(prompt)),
                             protocol=RuntimeProtocol(self.document, self.root / 'serial'))
        for field in ('decisions', 'blocks', 'operations', 'pending', 'tasks'):
            self.assertEqual(concurrent[field], serial[field])
        self.assertEqual(concurrent['stats']['calls'], 5)
        self.assertEqual(concurrent['stats']['reserved_output_tokens'], 320)
        replay = self.review(out, self.fail, max_workers=3, protocol=RuntimeProtocol(self.document, out))
        self.assertEqual((replay['stats']['new_calls'], replay['stats']['cache_hits'], replay['pending']), (0, 5, []))

    def test_three_budget_limits_and_retry_receipt(self):
        good = lambda prompt, *a, **k: self.answer(task_from_prompt(prompt))
        first = self.review(self.root / 'first', good, max_calls=1)
        estimate = first['stats']['estimated_input_tokens']
        for limit, options in [('calls', dict(max_calls=1)), ('out', dict(max_output_tokens=64)),
                               ('in', dict(max_input_tokens=estimate))]:
            with self.subTest(limit=limit):
                result = self.review(self.root / limit, good, max_workers=3, **options)
                self.assertEqual(result['stats']['calls'], 1)
                self.assertEqual(result['stats']['estimated_input_tokens'], estimate)
                self.assertEqual(len(result['pending']), 4)
                self.assertEqual(result['pending'][0]['status'],
                                 'input_estimate_budget_exhausted' if limit == 'in' else 'budget_exhausted')

        out = self.root / 'retries'
        barrier = Barrier(2)
        test = self
        class RetryCallback:
            def review_with_retry_budget(self, prompt, images, *, max_output_tokens, before_retry):
                task = task_from_prompt(prompt)
                page = task['page']
                barrier.wait(timeout=5)
                test.assertTrue(before_retry(dict(kind='timeout')))
                receipt = json.loads((out / 'attempts' / f'{page + 1:06d}.json').read_bytes())
                test.assertEqual(receipt['transport_retries'], [{'kind': 'timeout'}])
                return test.answer(task)

        result = self.review(out, RetryCallback(), max_workers=2, max_calls=4, max_output_tokens=256,
                             task_ids=[task['task_id'] for task in self.tasks[:2]])
        self.assertEqual((result['stats']['calls'], result['stats']['reviewed_units']), (4, 2))
        self.assertEqual(result['stats']['reserved_output_tokens'], 256)

    def test_circuit_breaker_counts_consecutive_distinct_tasks(self):
        for workers, unavailable, sent in [(1, {0, 1}, {0}), (2, {0, 1}, {0, 1}),
                                            (3, {0, 1}, {0, 1, 2}), (2, {0, 2}, set(range(5)))]:
            with self.subTest(workers=workers, unavailable=unavailable):
                calls, lock = [], Lock()
                def callback(prompt, *args, **kwargs):
                    task = task_from_prompt(prompt)
                    with lock:
                        calls.append(task['page'])
                    if task['page'] in unavailable:
                        error = RuntimeError('mock transport unavailable')
                        setattr(error, 'review_backend_unavailable', True)
                        raise error
                    return self.answer(task)
                out = self.root / f'{workers}-{max(unavailable)}'
                reviewed = self.review(out, callback, max_workers=workers)
                self.assertCountEqual(calls, sent)
                self.assertEqual(reviewed['stats']['new_calls'], len(sent))
                self.assertEqual(sum(row['status'] == 'backend_unavailable' for row in reviewed['pending']), 5 - len(sent))


if __name__ == '__main__':
    unittest.main()
