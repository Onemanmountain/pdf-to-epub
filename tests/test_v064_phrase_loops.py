import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import pymupdf

from engine.v060.phrase_loops import facsimile_candidates, phrase_loop, record_loops
from engine.v060.visual_candidates import nominate
from engine.v050.review import run_review


def row(sid, order, bbox, text, role='body'):
    return dict(source_id=sid, page=0, order=order, bbox=bbox, text=text, role=role, omitted=False)


class PhraseLoopTests(unittest.TestCase):
    def test_extreme_exact_period_not_ordinary_repetition(self):
        self.assertIsNone(phrase_loop('轮到你，轮到我。' * 4))
        self.assertIsNone(phrase_loop(('还在走。' + '沿河很远。') * 8 + '到了。'))
        self.assertIsNone(phrase_loop('甲' * 230))
        self.assertIsNone(phrase_loop('……——' * 100))
        for motif in ('天地', 'migration;', 'が続いた。'):
            cue = phrase_loop('前言' + (motif + '\n') * 80 + '结语')
            self.assertIsNotNone(cue)
            self.assertEqual(cue['repetitions'], 80)

    def test_geometric_group_preserves_whole_paper_and_excludes_printed_neighbors(self):
        rows = [
            row('above', 0, [.12, .07, .7, .11], 'A printed paragraph'),
            row('heading', 1, [.3, .28, .44, .31], 'a false title', 'heading'),
            row('loop1', 2, [.29, .32, .68, .49], 'before.' * 90),
            row('loop2', 3, [.28, .50, .69, .68], 'after.' * 90),
            row('caption', 4, [.42, .76, .59, .79], 'The original drawing'),
            row('below', 5, [.12, .83, .83, .89], 'Another printed paragraph'),
        ]
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=400, height=500)
            page.draw_rect(pymupdf.Rect(100, 125, 300, 355), fill=(.77,)*3)
            for source in rows:
                page.insert_text((400*source['bbox'][0], 500*source['bbox'][3]), 'sample', fontsize=8)
            prepared = record_loops(dict(blocks=rows, issues=[], stats={}))
            loops = {i['source_ids'][0]: i['loop_evidence'] for i in prepared['issues']}
            candidates = facsimile_candidates(page, rows, loops)
        self.assertEqual(len(candidates), 1)
        detection = candidates[0]
        self.assertEqual(detection['source_ids'], ['heading', 'loop1', 'loop2'])
        self.assertEqual(detection['caption_source_id'], 'caption')
        x0,y0,x1,y1 = detection['bbox']
        self.assertLessEqual(x0, .25)
        self.assertLessEqual(y0, .25)
        self.assertGreaterEqual(x1, .75)
        self.assertGreaterEqual(y1, .71)
        self.assertLess(y1, .76)
        self.assertEqual([r['source_id'] for r in rows], ['above','heading','loop1','loop2','caption','below'])
        planned = nominate(prepared, dict(pages=[dict(page=0, facsimile=candidates, paragraph=[], missing=[])]))
        self.assertEqual([i['kind'] for i in planned['issues']], ['visual_facsimile'])
        self.assertEqual(planned['issues'][0]['raw_loop_issue_ids'], [i['issue_id'] for i in prepared['issues']])

    def test_white_paper_with_and_without_a_closed_frame(self):
        rows = [
            row('above', 0, [.12,.10,.83,.14], 'Adjacent printed body'),
            row('title', 1, [.22,.19,.47,.23], 'OCR heading', 'heading'),
            row('upper', 2, [.21,.28,.72,.46], 'Unreliable top half'),
            row('loop', 3, [.21,.53,.72,.71], 'ab' * 200),
            row('caption', 4, [.41,.74,.55,.77], 'Author manuscript'),
            row('below', 5, [.12,.83,.83,.89], 'Adjacent printed body'),
        ]
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=400, height=600)
            for source in rows:
                rect = source['bbox']
                page.insert_text((400*rect[0], 600*rect[3]-2), 'Sparse black ink on white', fontsize=8)
            loops = {'loop': phrase_loop(rows[3]['text'])}
            partial, = facsimile_candidates(page, rows, loops)
            self.assertTrue(partial['extent_uncertain'])
            self.assertIsNone(partial['caption_source_id'])
            frame = [.1875, 103/600, .7375, .725]
            page.draw_rect(pymupdf.Rect(75,103,295,435), width=1)
            whole, = facsimile_candidates(page, rows, loops)
        self.assertFalse(whole.get('extent_uncertain'))
        self.assertEqual(whole['source_ids'], ['title','upper','loop'])
        self.assertEqual(whole['caption_source_id'], 'caption')
        box = whole['bbox']
        self.assertTrue(box[0] <= frame[0] and box[1] <= frame[1] and box[2] >= frame[2] and box[3] >= frame[3])

    def test_connected_strokes_near_another_source_do_not_define_a_sheet(self):
        rows = [row('upper', 0, [.2,.29,.7,.45], 'Other lines'),
                row('lower', 1, [.2,.50,.7,.70], 'ab' * 200)]
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=400, height=500)
            page.insert_text((86,200), 'more writing')
            page.draw_line((80,250), (280,350), width=4)
            page.draw_line((80,350), (280,250), width=4)
            suspect, = facsimile_candidates(page, rows, {'lower': phrase_loop(rows[1]['text'])})
        self.assertTrue(suspect['extent_uncertain'])

    def test_unlocated_loop_remains_an_issue(self):
        source = row('missing-box', 0, None, 'ab.' * 55)
        prepared = record_loops(dict(blocks=[source], issues=[], stats={}))
        loops = {source['source_id']: prepared['issues'][0]['loop_evidence']}
        self.assertEqual(facsimile_candidates(None, [source], loops), [])
        self.assertEqual(nominate(prepared, dict(pages=[]))['issues'][0]['kind'], 'ocr_phrase_loop')
        with TemporaryDirectory() as directory:
            document = dict(input_digest='synthetic', page_count=1, pdf=str(Path(directory)/'unavailable.pdf'))
            for mode, local_queue, callback in [('offline', False, None), ('local', True, Mock()), ('external', False, Mock())]:
                result = run_review(document, prepared, Path(directory)/mode, callback=callback, model=mode,
                                    sample_pages=0, local_queue=local_queue)
                self.assertEqual([p['status'] for p in result['pending']], ['local_review_required'])
                self.assertEqual(result['stats']['calls'], 0)
                if callback is not None:
                    callback.assert_not_called()
