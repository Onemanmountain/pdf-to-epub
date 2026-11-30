"""Offline regressions for phase 1; rendered fixtures contain only synthetic ink."""
import base64
import copy
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

import pymupdf
from PIL import Image, ImageDraw

from engine.v050.document import digest
from engine.v050.review import plan_tasks
from engine.v060.focused_review import decode, encode
from engine.v060.local import PASSES, prepare, sparse_furniture
from engine.v060.printed_layout import intra_block_break_evidence
from engine.v060.punctuation import apply_punctuation_to_markdown, normalize_chinese_punctuation
from engine.v060.runtime_review import RuntimeProtocol
from engine.v060.visual_candidates import _blank_evidence, detect, nominate
from tests.test_v060_layout import fixture
from tests.test_v060_local import block as parser_block, document as parser_document
from tests.test_v060_runtime_review import response_for


def block(sid, page, text, *, role='body', kind='text', box=None, omitted=False) -> dict[str, Any]:
    return dict(source_id=sid, page=page, text=text, role=role, kind=kind, bbox=box,
                omitted=omitted, join_previous=False)


def issue(kind, iid, page, *ids):
    return dict(issue_id=iid, kind=kind, severity='low', page=page, source_ids=list(ids))


def plan(blocks, *issues) -> dict[str, Any]:
    return dict(blocks=blocks, issues=list(issues), operations=[], stats={})


class SparseFurnitureTests(unittest.TestCase):
    def test_illustrations_and_headings_are_substantive(self):
        self.assertEqual(PASSES, ('ordinal_headings', 'sparse_furniture', 'printed_toc'))
        box = [.1, .91, .14, .94]
        for content in (block('picture', 8, '', role='image'), block('title', 8, '小标题', role='heading')):
            with self.subTest(role=content['role']):
                peers = [block(str(p), p, str(p+20), kind='page_number', box=box if p%2==0 else [.8,.91,.84,.94],
                               omitted=True) for p in (2, 3, 4, 5)]
                target = block('folio', 8, '28', role='furniture_candidate', kind='page_number', box=box)
                caption = block('caption', 8, '图 28 实验装置', box=box)
                changes, events = sparse_furniture({}, plan(peers+[content, caption, target]))
                self.assertEqual(set(changes), {'folio'})
                self.assertEqual(changes['folio']['role'], 'running_furniture')
                self.assertTrue(changes['folio']['omitted'])
                self.assertIn('parity-specific', events[0]['evidence']['reason'])
                self.assertFalse(sparse_furniture({}, plan(peers+[content, dict(target, text='29')]))[0])

    def test_centered_series_or_adjacent_folio_needs_isolated_marginal_number(self):
        box = [.48, .91, .52, .94]
        content = block('picture', 8, '', role='image')
        target = block('folio', 8, '28', role='furniture_candidate', kind='page_number', box=box)
        for witness_pages, reason in [((3, 5, 11), 'single-position'), ((7,), 'adjacent')]:
            witnesses = [block(str(p), p, str(p+20), kind='page_number', box=box, omitted=True) for p in witness_pages]
            with self.subTest(reason=reason):
                _, events = sparse_furniture({}, plan(witnesses+[content, target]))
                self.assertIn(reason, events[0]['evidence']['reason'])
                for change in [dict(text='2 8'), dict(text='图 28'), dict(kind='text'), dict(bbox=[.48,.5,.52,.54])]:
                    self.assertFalse(sparse_furniture({}, plan(witnesses+[content, dict(target, **change)]))[0])
                prose = block('normal', 8, '正常正文'*40)
                self.assertFalse(sparse_furniture({}, plan(witnesses+[content, target, prose]))[0])


class PunctuationTests(unittest.TestCase):
    def test_chinese_conversion_preserves_english_numbers_and_markdown_syntax(self):
        protected = ('A, B; 1,000; 12, 34; 12:30; `键名:值,字` [链接,字](https://example.org/a_(b)?q=a,b) '
                     '![图,字](illustration.png) <span data-key="键:字">内容</span> &amp; [^n] '
                     '$公式,字$ https://example.org/a?x=1,2 www.example.org/a?x=1 {#src-key}')
        prefix = '中文, 正文: 句子;句子!句子? (注释) 字 (附注) 字。'
        converted = '中文，正文：句子；句子！句子？ （注释）字（附注）字。'
        text = prefix+'\n\n'+protected+'\n\n```text\n中文,字:字\n```\n\nEnglish, text (note); question?'
        out, edits = normalize_chinese_punctuation(text)
        self.assertEqual(out, converted+text[len(prefix):])
        self.assertEqual(normalize_chinese_punctuation(out), (out, []))
        for edit in edits:
            self.assertEqual(text[edit['start']:edit['end']], edit['original'])
        self.assertEqual(normalize_chinese_punctuation('外(嵌(中文))文 (未闭合')[0], '外(嵌(中文))文 (未闭合')
        self.assertEqual(normalize_chinese_punctuation('中文正文, The English phrase 和数字 1,000')[0],
                         '中文正文， The English phrase 和数字 1,000')
        self.assertEqual(normalize_chinese_punctuation('This paragraph is English only, with 中文,字.')[1], [])

    def test_projection_updates_hashes_and_all_spans_without_editing_sources(self):
        heading = '## 附录前缀 正文\\: 插图 {#src-h}'
        body = '中文, 正文[^1]\n\n另一段?文字'
        entries = [f'词条{n}(entry), {n}' for n in range(4)]
        pieces = [heading, body, *entries, '参考文献,不改', '![图,字](image.png)', '[^1]: 注释,不改']
        sources = [block('h',0, '正文: 插图', role='heading'), block('b',0, '中文, 正文①\n另一段?文字'),
                   *(block(f'i{n}',1,t) for n,t in enumerate(entries)), block('r',2,pieces[-3],role='reference'),
                   block('fig',2,pieces[-2],role='image'), block('note',2,pieces[-1],role='footnote')]
        sources[1]['note_ref_spans'] = [dict(start=6,end=7,note_id='1',literal='①')]
        prepared = plan([*sources, block('prefix',0,'附录前缀',role='heading_prefix')])
        markdown = '\n\n'.join(pieces)+'\n'
        rows, cursor = [], 0
        for src, text in zip(sources, pieces):
            rows.append(dict(source_id=src['source_id'], role=src['role'], span=[cursor,cursor+len(text)],
                             disposition='footnote' if src['role']=='footnote' else 'rendered',
                             rendered_sha256=digest(text), original_text_sha256=digest(src['text'])))
            cursor += len(text)+2
        rows.insert(0, dict(source_id='prefix',role='heading_prefix',disposition='heading_member',
                            span=[3,7],rendered_sha256=digest('附录前缀')))
        rows[2]['source_layout'] = dict(breaks=[dict(before='正文①',after='另一段',offset=7)])
        ledger = dict(blocks=rows, markdown_sha256=digest(markdown))
        snapshot = copy.deepcopy((ledger, prepared))
        out, audit, stats = apply_punctuation_to_markdown(markdown, ledger, prepared)
        self.assertEqual((ledger, prepared), snapshot)
        self.assertEqual(out, markdown.replace('正文\\: 插图','正文：插图').replace(body,'中文，正文[^1]\n\n另一段？文字'))
        self.assertEqual(stats, dict(punctuation_changes=3, punctuation_changed_blocks=2))
        self.assertEqual(audit['markdown_sha256'], digest(out))
        self.assertEqual(audit['blocks'][2]['source_layout'], rows[2]['source_layout'])
        self.assertEqual([r.get('original_text_sha256') for r in audit['blocks']],
                         [r.get('original_text_sha256') for r in rows])
        for row in audit['blocks']:
            self.assertEqual(row['rendered_sha256'], digest(out[slice(*row['span'])]))


class RuntimeFixTests(unittest.TestCase):
    def test_focused_middle_match_and_repeated_short_edge_are_not_swallowed(self):
        for previous, literal, continues, expected in [
            ('文本中的重复名字之后还有正文', '重复名字', True, 'addition'),
            ('末尾也写过 42', '42', False, 'addition'), ('42', '42', False, 'uncertain'),
            ('前面正文真正已经收录该印刷行', '真正已经收录该印刷行', True, 'no_change')]:
            with self.subTest(literal=literal, previous=previous):
                region = dict(after='a', before='b', bbox=[.1,.5,.3,.55])
                request = dict(task=dict(page=0, source_ids=['a','b'], image_regions=[],
                                         visual_candidates=dict(kind='missing',items=[region])),
                               targets=[dict(source_id='a',text=previous),dict(source_id='b',text='下一块正文')])
                _, _, state = encode(request)
                result = json.loads(decode(json.dumps(dict(literal=literal,continues_previous=continues,uncertain=False)), state))
                if expected == 'addition':
                    self.assertEqual(result['source_additions'][0]['literal'], literal)
                else:
                    self.assertEqual(result['source_additions'], [])
                    self.assertEqual(result['decisions'][0]['status'], expected)

    def setup_runtime(self, root, document):
        prepared = prepare(document)
        task = next(t for t in plan_tasks(document, prepared, 0, include_low=True, review_pages=[0])
                    if t['page'] == 0 and t['image_regions'] == [dict(page=0,crop_box=[0,0,1,1])])
        with pymupdf.open(document['pdf']) as pdf:
            pix = pdf[0].get_pixmap()
        request_image = dict(page=0,crop_box=[0,0,1,1],width=pix.width,height=pix.height,
                             base64_png=base64.b64encode(pix.tobytes('png')).decode())
        runtime = RuntimeProtocol(document, root/'review')
        return runtime, task, prepared['blocks'], dict(prompt=runtime.prompt(task,prepared['blocks']),images=[request_image])

    def test_runtime_only_deduplicates_on_a_direct_seam(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, doc, *_ = fixture(root, text='正文中间可见复述词并非同一行\n其他正文结尾', notes=False)
            runtime, task, blocks, request = self.setup_runtime(root, doc)
            payload = response_for(request['prompt'],doc, layout=False)
            added = payload['source_additions'][0]
            added.update(literal='复述词', page_end=True)
            added['anchors']['before'] = None
            _, _, extension = runtime.validate(payload,task,blocks,set(),request=request,cache_key='addition',attempt_number=1)
            self.assertEqual(extension['additions'][0]['literal'], '复述词')
            added['literal'] = '其他正文结尾'
            clean_runtime, *_ = self.setup_runtime(root, doc)
            with self.assertRaisesRegex(ValueError,'duplicates an adjacent seam'):
                clean_runtime.validate(payload,task,blocks,set(),request=request,cache_key='duplicate',attempt_number=2)
            # The exact same title occurs on the page, but outside this insertion slot.
            added['literal'] = '章节'
            _, _, extension = clean_runtime.validate(payload,task,blocks,set(),request=request,cache_key='nonlocal',attempt_number=3)
            self.assertEqual(extension['additions'][0]['literal'], '章节')

    def test_two_runtime_units_for_same_source_merge_in_source_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, doc, *_ = fixture(root)
            runtime, task, blocks, request = self.setup_runtime(root, doc)
            payload = response_for(request['prompt'],doc,addition=False)
            item = payload['source_layouts'][0]
            first, second = item['breaks']
            decisions = []
            for n, seam in enumerate([second,first],1):
                item['breaks'] = [seam]
                _, _, extension = runtime.validate(payload,task,blocks,set(),request=request,cache_key=f'unit-{n}',attempt_number=n)
                decisions.append(dict(task_id=f'task-{n}',extensions=extension))
            item['breaks'] = [dict(before=first['before'][-2:], after=first['after'][:2])]
            with self.assertRaisesRegex(ValueError,'duplicate runtime paragraph seam'):
                runtime.validate(payload,task,blocks,set(),request=request,cache_key='duplicate',attempt_number=3)
            _, receipt, stats, _, pending = runtime.materialize(dict(blocks=blocks,decisions=decisions),root)
            self.assertEqual(pending,[])
            self.assertEqual((stats['layout_sources'],stats['layout_breaks']),(1,2))
            merged = receipt['items'][0]
            self.assertEqual([b['before'] for b in merged['breaks']],[first['before'],second['before']])
            self.assertEqual(merged['additional_layout_evidence'][0]['runtime_provenance']['attempt_number'],2)

    def test_printed_full_flush_ordinary_leading_vetoes_split_not_indented_neighbor(self):
        lines = [c*24 for c in '甲乙丙丁戊己']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, doc, *_ = fixture(root, text='\n'.join(lines), notes=False)
            with pymupdf.open() as pdf:
                page = pdf.new_page(width=600,height=800)
                for index in range(6):
                    x0 = 90 if index==3 else 65
                    y0 = 200+index*24
                    for x in range(x0,525,19):
                        page.draw_rect(pymupdf.Rect(x,y0,x+12,y0+14),color=None,fill=(0,0,0))
                pdf.new_page(width=600,height=800)
                path = root/'printed.pdf'
                pdf.save(path)
            doc.update(pdf=str(path), input_hashes=dict(doc['input_hashes'],pdf=digest(path.read_bytes())))
            src = doc['blocks'][1]
            measured = intra_block_break_evidence(path,0,src,*lines[:2])
            assert measured is not None
            self.assertTrue(measured['contradicts_split'])
            self.assertEqual([measured[k] for k in ('prev_shortfall','next_indent','extra_gap_ratio')],[0,0,0])
            supported = intra_block_break_evidence(path,0,src,*lines[2:4])
            self.assertIsNotNone(supported)
            assert supported is not None
            self.assertTrue(supported['supports_split'])
            self.assertIsNone(intra_block_break_evidence(path,1,src,*lines[:2]))
            runtime, task, blocks, request = self.setup_runtime(root, doc)
            payload = response_for(request['prompt'],doc,addition=False)
            payload['source_layouts'][0]['breaks'] = [dict(before=lines[i],after=lines[i+1]) for i in (0,2)]
            values, _, extension = runtime.validate(payload,task,blocks,set(),request=request,cache_key='geometry',attempt_number=1)
            self.assertEqual(next(v['status'] for v in values if v['source_id']==src['source_id']), 'uncertain')
            self.assertEqual([b['before'] for b in extension['layouts'][0]['breaks']], [lines[2]])
            _, receipt, stats, _, pending = runtime.materialize(
                dict(blocks=blocks,decisions=[dict(task_id=task['task_id'],extensions=extension)]),root)
            self.assertEqual(receipt['items'][0]['breaks'][0]['before'],lines[2])
            self.assertEqual(stats['rejected_extensions'],1)
            self.assertEqual(pending[0]['status'],'runtime_layout_geometry_veto')
            self.assertEqual(src['text'],'\n'.join(lines))


class VisualQueueTests(unittest.TestCase):
    def test_empty_page_with_scan_edges_is_removed_but_real_ink_is_retained(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'original.pdf'
            with pymupdf.open() as pdf:
                blank = pdf.new_page(width=600,height=800)
                blank.draw_rect(pymupdf.Rect(0,0,10,800),color=None,fill=(0,0,0))
                content = pdf.new_page(width=600,height=800)
                content.insert_text((150,200),'One missed printed line',color=(.72,.72,.72))
                faint = pdf.new_page(width=600,height=800)
                for x in range(200,260,12):
                    faint.draw_rect(pymupdf.Rect(x,200,x+6,210),color=None,fill=(.76,.76,.76))
                pdf.save(path)
            prepared = plan([],*(issue('unparsed_page',str(p),p) for p in range(3)))
            inventory = detect(dict(pdf=str(path),input_digest='sample'), prepared)
            result = nominate(prepared, json.loads(json.dumps(inventory)))
            self.assertEqual([i['page'] for i in result['issues']], [1,2])
            self.assertEqual([o['op'] for o in result['operations']], ['blank_unparsed_page'])
            self.assertEqual(len(prepared['issues']),3)
            self.assertEqual(len(nominate(prepared,detect(dict(input_digest='sample'),prepared))['issues']),3)
        mask = Image.new('L',(600,800))
        ImageDraw.Draw(mask).line((150,200,350,200), fill=255)
        decoration = _blank_evidence(mask)
        self.assertIsNotNone(decoration)
        assert decoration is not None
        self.assertTrue(decoration['decorative_rule'])

    def test_index_new_entry_is_separate_but_hanging_numbers_are_not_resolved(self):
        a = [block(f'l{n}',0,f'左词条{n}(term), 20–24') for n in range(4)]
        b = [block(f'r{n}',1,f'右词条{n}(term), 35, 40') for n in range(4)]
        prepared = plan(a+b,issue('paragraph_boundary','seam',1,'l3','r0'))
        result = nominate(prepared,dict(pages=[]))
        self.assertEqual(result['issues'],[])
        self.assertFalse(result['blocks'][4]['join_previous'])
        self.assertEqual(result['operations'][0]['relation'],'separate')
        prepared['blocks'].insert(4,block('hanging',1,'25, 26'))
        prepared['issues'][0]['source_ids'][1]='hanging'
        self.assertEqual(len(nominate(prepared,dict(pages=[]))['issues']),1)

    def test_geometry_only_resolves_unobstructed_cross_page_boundaries(self):
        left, right = block('l',0,'他们正往山中走去'), block('r',1,'然后到达村庄。')
        evidence = dict(previous=dict(last_shortfall=.8,reference_lines=5,indented_starts=1),
                        following=dict(first_indent=.4,reference_lines=6,indented_starts=0))
        seam = issue('paragraph_boundary','seam',1,'l','r')
        inventory = dict(pages=[],boundaries={'seam':evidence})
        out = nominate(plan([left,right],seam),inventory)
        self.assertTrue(out['blocks'][1]['join_previous'])
        self.assertEqual(out['blocks'][1]['join_previous_source_id'],'l')
        self.assertFalse(right['join_previous'])
        terminal = dict(left,text='他们到了。”[^n]')
        separated = dict(previous=dict(evidence['previous'],last_shortfall=2.2),
                         following=dict(evidence['following'],first_indent=1.4))
        out = nominate(plan([terminal,dict(right,join_previous=True)],seam),dict(inventory,boundaries={'seam':separated}))
        self.assertFalse(out['blocks'][1]['join_previous'])
        self.assertEqual(out['operations'][0]['relation'],'separate')
        for rows, cues in [([left,right],dict(evidence,previous=dict(evidence['previous'],indented_starts=0))),
                           ([left,right],dict(evidence,printed_folio='20')),
                           ([dict(left,text=left['text']+'\n20'),right],evidence),
                           ([left,block('note',0,'未配对脚注',role='footnote'),right],evidence),
                           ([left,block('heading',1,'新章节',role='heading'),right],evidence)]:
            self.assertEqual(len(nominate(plan(rows,seam),dict(inventory,boundaries={'seam':cues}))['issues']),1)

    def test_duplicate_furniture_is_replaced_only_for_exact_source(self):
        prepared = plan([],issue('uncertain_furniture','same',3,'a'),issue('uncertain_furniture','other',3,'b'),
                        issue('uncertain_furniture','group',3,'a','b'))
        inventory = dict(pages=[dict(page=3,furniture=[dict(source_id='a',bbox=[.1,.9,.2,.95])])])
        result = nominate(prepared,inventory)
        self.assertEqual(result['stats']['issue_kinds'],{'uncertain_furniture':2,'visual_furniture':1})
        self.assertEqual([i['issue_id'] for i in result['issues'][:2]],['other','group'])

    def test_raster_cross_page_decision_survives_runtime_repreparation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/'pages.pdf'
            with pymupdf.open() as pdf:
                first = pdf.new_page(width=600,height=800)
                for x0,y in [(99,544),(65,569),(65,594),(65,619)]:
                    first.draw_rect(pymupdf.Rect(x0,y,530,y+14),color=None,fill=(0,0,0))
                second = pdf.new_page(width=600,height=800)
                for y in (148,173,198,223):
                    second.draw_rect(pymupdf.Rect(65,y,530,y+14),color=None,fill=(0,0,0))
                pdf.save(path)
            rows = [parser_block('left',0,text='有人看到他们一路向远方走去',box=(.1,.67,.9,.80)),
                    parser_block('right',1,text='之后一直走到天亮才停歇。',box=(.1,.17,.9,.31))]
            doc = dict(parser_document(rows), pdf=str(path))
            prepared = prepare(doc)
            self.assertTrue(any(i['kind']=='paragraph_boundary' for i in prepared['issues']))
            automatic = nominate(prepared,detect(doc,prepared))
            self.assertFalse(any(i['kind']=='paragraph_boundary' for i in automatic['issues']))
            self.assertTrue(automatic['blocks'][1]['join_previous'])
            runtime = RuntimeProtocol(doc, root)
            reviewed, *_ = runtime.materialize(dict(blocks=automatic['blocks'],decisions=[]),root)
            final = prepare(reviewed)
            self.assertTrue(final['blocks'][1]['join_previous'])
            self.assertEqual(reviewed['blocks'], doc['blocks'])
            overridden = prepare(reviewed, structure_overrides={'right': {'join_previous': False}})
            self.assertFalse(overridden['blocks'][1]['join_previous'])


if __name__ == '__main__':
    unittest.main()
