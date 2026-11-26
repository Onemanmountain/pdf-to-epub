"""Synthetic layouts, independent of any book or physical page in acceptance."""
import unittest

from PIL import Image, ImageDraw

from engine.v060.printed_layout import classify_boundary, embedded_folios, folio_witnesses


class PrintedLayoutTests(unittest.TestCase):
    def test_boundary_requires_convergent_layout(self):
        first = dict(last_shortfall=.1, indented_starts=1)
        following = dict(first_indent=.05, indented_starts=0)
        def relation(text, a=first, b=following):
            return classify_boundary({'text':text},{},a,b)['supported_relation']
        self.assertEqual(relation('在他们出发之'), 'join')
        self.assertIsNone(relation('当晚就已经出发。'))
        self.assertIsNone(relation('在他们出发之',dict(first,indented_starts=0)))
        self.assertEqual(relation('当晚就已经出发。”②',dict(first,last_shortfall=4),
                                  dict(following,first_indent=1.85)), 'separate')

    def test_numeral_needs_sequence_and_matching_ink(self):
        width,height=600,800
        mask=Image.new('L',(width,height))
        ink=ImageDraw.Draw(mask)
        ink.rectangle((62,664,525,680),fill=255)
        ink.rectangle((63,710,78,720),fill=255)
        row=dict(source_id='body', role='body', kind='text', page=12, bbox=[.10,.82,.90,.91],text='他随后离开\n42')
        peers=[dict(source_id=str(p),page=p,kind='page_number',text=str(42+p-12),
                    bbox=[.10,.885,.136,.904] if p%2==0 else [.80,.885,.84,.904]) for p in (10,11,13,14)]
        witnesses=folio_witnesses(peers)
        self.assertEqual(embedded_folios(12,[row],mask,witnesses)[0]['printed_label'],'42')
        self.assertFalse(embedded_folios(12,[dict(row,text='他随后离开\n41')],mask,witnesses))
        self.assertFalse(embedded_folios(12,[row],mask,{p:v for p,v in witnesses.items() if p!=11}))
        ink.rectangle((82,710,300,720),fill=255)
        self.assertFalse(embedded_folios(12,[row],mask,witnesses))

    def test_quoted_question_respects_chapter_spacing(self):
        from engine.v060.printed_layout import heading_evidence
        def row(sid, role, box, text):
            return dict(source_id=sid,role=role,bbox=box,text=text,page=5)
        rows=[row('a','body',[.1,.2,.85,.46],'我们谈起了那份文稿。'),
              row('b','heading',[.15,.465,.41,.485],'“这是原稿吗？”'),
              row('c','body',[.1,.49,.86,.68],'是的，他把笔记翻到第一页。')]
        task=dict(kinds=['dialogue_heading'],page=5,source_ids=['b'])
        self.assertEqual(heading_evidence(task,rows)['role'],'body')
        rows[1]['bbox']=[.36,.465,.64,.485]
        self.assertIsNone(heading_evidence(task,rows))
        rows[1]['bbox']=[.15,.465,.41,.485]
        rows[2]['bbox']=[.1,.55,.86,.68]
        self.assertIsNone(heading_evidence(task,rows))
