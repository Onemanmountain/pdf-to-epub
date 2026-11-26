import json
import unittest
from PIL import Image, ImageDraw
from engine.v060.visual_candidates import paragraph_candidates, missing_candidates, nominate, header_separator
from engine.v060.focused_review import encode, decode


class VisualCandidatesTests(unittest.TestCase):
    def test_missing_text_signal_excludes_rules_and_existing_boxes(self):
        mask=Image.new('L',(600,800));draw=ImageDraw.Draw(mask)
        for x in range(100,300,12):draw.rectangle((x,200,x+6,213),fill=255)
        for x in range(100,180,12):draw.rectangle((x,250,x+6,263),fill=255)
        draw.rectangle((70,180,500,182),fill=255)
        rows=[dict(source_id='a',text='known',order=0,bbox=[.15,.24,.51,.27])]
        result=missing_candidates(rows,mask)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['after'],'a')
        self.assertTrue(.30<result[0]['bbox'][1]<.34)

    def test_original_newline_is_needed_for_paragraph_nomination(self):
        mask=Image.new('L',(600,400));draw=ImageDraw.Draw(mask)
        for x0,y in [(110,100),(80,130),(110,160)]:
            for x in range(x0,480,12):draw.rectangle((x,y,x+7,y+12),fill=255)
        block=dict(source_id='a',text='a'*62+'\n'+'b'*30,role='body',bbox=[.1,.2,.9,.45])
        self.assertEqual(len(paragraph_candidates(block,mask)),1)
        block['text']=block['text'].replace('\n','')
        self.assertEqual(paragraph_candidates(block,mask),[])

    def request(self,kind='paragraph'):
        items=[dict(source_id='a',before='Question.',after='Answer.',bbox=[.1,.2,.8,.4])] if kind=='paragraph' else [
            dict(after='a',before=None,bbox=[.1,.5,.3,.55])]
        return dict(task=dict(page=2,source_ids=['a'],image_regions=[dict(page=2,crop_box=[0,0,1,1])],
                             visual_candidates=dict(kind=kind,items=items)),
                    targets=[dict(source_id='a',text='Question.\nAnswer.')])

    def test_focused_answer_uses_program_anchors_and_preserves_text(self):
        _,_,state=encode(self.request())
        out=json.loads(decode(json.dumps(dict(results=[dict(candidate=0,answer='split',reason='visible indentation')])),state))
        self.assertEqual(out['source_layouts'][0]['breaks'],[dict(before='Question.',after='Answer.')])
        self.assertEqual(out['decisions'][0]['edits'],[])
        for results in [[],[dict(candidate=True,answer='split',reason='bad')],
                        [dict(candidate=1,answer='split',reason='bad')]]:
            with self.assertRaises(ValueError):decode(json.dumps(dict(results=results)),state)

    def test_missing_line_requires_explicit_text_and_relation(self):
        _,_,state=encode(self.request('missing'))
        answer=dict(literal='Index',continues_previous=False,uncertain=False)
        out=json.loads(decode(json.dumps(answer),state))
        self.assertEqual(out['source_additions'][0]['physical_page'],3)
        self.assertTrue(out['source_additions'][0]['page_end'])
        answer['uncertain']=True
        uncertain=json.loads(decode(json.dumps(answer),state))
        self.assertEqual(uncertain['source_additions'],[])
        self.assertEqual(uncertain['decisions'][0]['status'],'uncertain')
        answer['uncertain']='false'
        with self.assertRaises(ValueError):decode(json.dumps(answer),state)
        with self.assertRaises(ValueError):decode('{"results":[],"results":[]}',state)

    def test_nomination_does_not_mutate_sources(self):
        p=dict(blocks=[dict(source_id='a',text='keep')],issues=[],stats={})
        out=nominate(p,dict(pages=[dict(page=1,paragraph=[dict(source_id='a')],missing=[])]))
        self.assertEqual(p['issues'],[])
        self.assertEqual(out['blocks'],p['blocks'])
        self.assertEqual(out['issues'][0]['severity'],'high')

    def test_numeric_index_relation_is_narrow_and_auditable(self):
        request=self.request('missing')
        request['task']['visual_candidates']['items'][0]['numeric_index_continuation']=True
        _,_,state=encode(request)
        response=dict(literal='123, 140',continues_previous=False,uncertain=False)
        result=json.loads(decode(json.dumps(response),state))
        self.assertEqual(result['source_additions'][0]['relation']['kind'],'continue')
        self.assertIn('Program-derived',result['source_additions'][0]['reason'])
        response['literal']='A new heading'
        result=json.loads(decode(json.dumps(response),state))
        self.assertEqual(result['source_additions'][0]['relation']['kind'],'independent')

    def test_furniture_requires_explicit_model_judgment(self):
        request=self.request()
        request['task']['visual_candidates']['kind']='furniture'
        _,_,state=encode(request)
        result=json.loads(decode('{"answer":"header"}',state))
        self.assertEqual(result['decisions'][0]['structure'],dict(role='running_header',omitted=True))
        result=json.loads(decode('{"answer":"keep"}',state))
        self.assertIsNone(result['decisions'][0]['structure'])
        with self.assertRaises(ValueError):decode('{"answer":"body","omitted":true}',state)

    def test_header_rule_requires_neighbor_band_and_visual_confirmation(self):
        mask=Image.new('L',(600,800));draw=ImageDraw.Draw(mask)
        draw.rectangle((0,0,0,799),fill=255)  # Scanner edge cannot join all rows.
        draw.line((70,98,520,101),fill=255,width=1)  # Thin, slightly skewed rule.
        label=dict(source_id='a',page=4,bbox=[.4,.08,.6,.11])
        rows=[label,dict(source_id='b',bbox=[.15,.18,.85,.8])]
        peers=[dict(source_id='other',page=3,bbox=[.3,.08,.7,.11])]
        separator=header_separator(label,rows,mask,peers)
        self.assertIsNotNone(separator)
        self.assertIsNone(header_separator(label,rows,mask,[]))
        self.assertIsNone(header_separator(dict(label,bbox=[.4,.2,.6,.23]),rows,mask,peers))
        request=self.request();request['task']['visual_candidates']['kind']='furniture'
        request['task']['visual_candidates']['items'][0]['header_separator']=separator
        _,_,state=encode(request)
        above=json.loads(decode('{"position":"above"}',state))
        below=json.loads(decode('{"position":"below"}',state))
        self.assertTrue(above['decisions'][0]['structure']['omitted'])
        self.assertIsNone(below['decisions'][0]['structure'])
        with self.assertRaises(ValueError):decode('{"answer":"header"}',state)
