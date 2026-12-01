"""One visual question per automatically detected candidate.

The model selects paragraph status or transcribes a nominated missing line;
source IDs, exact anchors, coordinates and insertion slots remain program data.
"""
import json
import re

POLICY='focused_visual_candidates_v4'
FACSIMILE_ANSWERS = ('handwritten_facsimile', 'printed_text', 'uncertain')


class FocusedMap(dict):
    pass


def encode(request):
    task=request['task']; candidates=task['visual_candidates']
    targets={t['source_id']:t for t in request['targets']}
    state=FocusedMap(kind=candidates['kind'], targets=targets, task=task)
    state['items']=candidates['items']
    if candidates['kind'] == 'facsimile':
        question = ('这张原图裁片里的主要内容是什么？只判断图像，不转写文字。'
                    '如果整块是手写原稿的影印或照片，能看到笔迹、连笔或手写修改，选 handwritten_facsimile。'
                    '如果是普通排印文字，选 printed_text。若有混合内容、区域不完整或看不清，选 uncertain。')
        schema = {'type': 'object', 'additionalProperties': False, 'required': ['classification'],
                  'properties': {'classification': {'type': 'string', 'enum': list(FACSIMILE_ANSWERS)}}}
        return question, schema, state
    items=[]
    for number,c in enumerate(candidates['items']):
        item=dict(candidate=number, bbox=c['bbox'], image_index=number)
        if candidates['kind']=='furniture':
            item.update(text=targets[c['source_id']]['text'])
        elif candidates['kind']=='paragraph':
            item.update(before=c['before'],after=c['after'],source_text=targets[c['source_id']]['text'])
        else:
            item.update(preceding_text=targets[c['after']]['text'] if c['after'] else None,
                        following_text=targets[c['before']]['text'] if c['before'] else None)
            if c.get('centered_section_gap'):
                item['centered_section_gap'] = True
        items.append(item)
    common=('你是扫描书籍的局部视觉检查员。只回答列出的疑点。附图是当前candidate的局部放大图，没有其他图。'
            '请直接看图，不要把归一化坐标当作图内像素。'
            '图像是原页裁图；bbox和crop_box均为原页归一化坐标。'
            '依据实际图像，不能根据常识猜字。每个candidate必须回答一次。reason用一句短话。')
    if candidates['kind']=='furniture':
        cropped = any(list(r['crop_box']) != [0., 0., 1., 1.] for r in task['image_regions'])
        view = ('附图是原书页顶部或底部的局部裁片，包含页边区域及紧邻正文。' if cropped
                else '附图是完整书页。')
        separator=candidates['items'][0].get('header_separator')
        if separator:
            # Established header band + independently detected separator select
            # this geometric question; the model still has to confirm the pixels.
            prompt=(view+'只判断位置，不判断文字的含义。指定文字是：'+items[0]['text']+
                    '。它是否在上方细横线的上面，并与横线下方的正文分开？'
                    'position只回答above（在横线上方）、below（在横线下方）或uncertain（看不清）。')
            schema={'type':'object','additionalProperties':False,'required':['position'],
                    'properties':{'position':{'enum':['above','below','uncertain']}}}
            state['separator_judgment']=True
            state['furniture']=True
            return prompt,schema,state
        prompt=(view+'判断指定文字是否仅是页眉或页码/页脚，还是正文、章标题、目录内容。'
                '只看原图中的位置和排版。页眉应与正文区分离，通常位于上页边；页码在下页边。'
                '上页边与正文分隔横线之间的栏目文字属于页眉；横线下方的章标题不能据此删除。'
                '不能因文字短或像标题就删除。answer选header、footer、keep或uncertain。\n'
                '指定文字：'+items[0]['text']+'\n原页位置：'+str(items[0]['bbox']))
        schema={'type':'object','additionalProperties':False,'required':['answer'],
                'properties':{'answer':{'enum':['header','footer','keep','uncertain']}}}
        state['furniture']=True
        return prompt,schema,state
    if candidates['kind']=='paragraph':
        instruction=('判断before末尾与after开头之间是否有真实新段落。只依据原图首行缩进和段间留白；'
                     '句号、分号、引语结束、另见提示本身都不是分段证据。普通印刷折行不算新段。'
                     'answer只选split（新段）、keep（同段）或uncertain（不确定）。不修改文字。')
        properties={'candidate':{'type':'integer','enum':list(range(len(items)))},
                    'answer':{'enum':['split','keep','uncertain']},'reason':{'type':'string','maxLength':120}}
    else:
        instruction=('逐个读出候选局部图里的文字，不判断初稿是否遗漏，程序将自行比较。'
                     'answer选text（图里有可读文字，包括仅数字）、no_text（仅线条或噪点）或uncertain（看不清）。'
                     'text时literal必须抄写该候选图中的全部可读文字，最多200字，不抄上下文图。'
                     'relation选continue（属于preceding_text同一项或段的续行）或independent（独立行/条目）。'
                     'no_text和uncertain时literal为空，relation为none。不得因为文字短、只有数字或看起来完整而跳过抄写。')
        if any(item.get('centered_section_gap') for item in items):
            instruction += '标记centered_section_gap的图只抄留白处的居中字符，不抄上下方正文；此类分节号通常为independent。'
        properties={'candidate':{'type':'integer','enum':list(range(len(items)))},
                    'answer':{'enum':['text','no_text','uncertain']},'literal':{'type':'string','maxLength':200},
                    'relation':{'enum':['continue','independent','none']},'reason':{'type':'string','maxLength':120}}
    schema={'type':'object','additionalProperties':False,'required':['results'],'properties':{
        'results':{'type':'array','minItems':len(items),'maxItems':len(items),'items':{
            'type':'object','additionalProperties':False,'required':list(properties),'properties':properties}}}}
    payload=dict(image_regions=task['image_regions'],candidates=items)
    if candidates['kind']=='missing' and len(items)==1:
        item=items[0]
        if item.get('centered_section_gap'):
            instruction = ('附图位于章节标题或段落之间的居中留白处。中间可能是单独的汉字、阿拉伯分节数字（如一、二、1、2）或独立符号。'
                           '请照实转写留白处居中的字符到literal，不抄图中上下方的正文。独立分节号通常continues_previous=false。'
                           '若仅为污点或装饰线，literal=""；看不清则uncertain=true。')
        else:
            instruction = ('请准确抄写附图中的文字到literal。只抄图片，不抄下面的相邻原文；无文字则为空，看不清则uncertain=true。'
                '再判断它是否接在前文后面、属于同一条目或段落：是则continues_previous=true，否则false。'
                '前文未完的句子、数字列表或页码范围，其下一行仍属于同一条目。独立标题属于新条目。')
        prompt = instruction+'\n前文：'+str(item['preceding_text'])+'\n后文：'+str(item['following_text'])
        schema={'type':'object','additionalProperties':False,'required':['literal','continues_previous','uncertain'],
                'properties':{'literal':{'type':'string','maxLength':200},'continues_previous':{'type':'boolean'},'uncertain':{'type':'boolean'}}}
        state['simple_transcription']=True
        return prompt,schema,state
    return common+instruction+'\n'+json.dumps(payload,ensure_ascii=False,separators=(',',':')),schema,state


def _unique(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise ValueError('duplicate focused response field')
        result[key]=value
    return result


def missing_line_match(literal, relation, previous=None, following=None):
    """Only direct anchors can show that the nominated ink is already covered."""
    compact = lambda s: ''.join(s.split())
    value = compact(literal)
    if not value:
        return None
    # An independent short line or a page reference can legitimately recur at
    # a different physical position. An exact block match then needs review.
    repeatable = (relation == 'independent' and len(value) <= 12
                  or bool(re.fullmatch(r'[\d,，、—–-]{1,24}', value)))
    left, right = compact(previous or ''), compact(following or '')
    if value in (left, right):
        return 'uncertain' if repeatable else 'duplicate'
    if not repeatable and (left.endswith(value) or right.startswith(value)):
        return 'duplicate'
    return None


def decode(raw,state):
    response=json.loads(raw,object_pairs_hook=_unique)
    if state['kind'] == 'facsimile':
        if (not isinstance(response,dict) or set(response) != {'classification'}
                or response['classification'] not in FACSIMILE_ANSWERS):
            raise ValueError('invalid facsimile classification')
        return json.dumps(response)
    if state.get('furniture'):
        if state.get('separator_judgment'):
            if (not isinstance(response,dict) or set(response)!={'position'}
                    or response['position'] not in {'above','below','uncertain'}):
                raise ValueError('invalid header separator judgment')
            response={'answer':{'above':'header','below':'keep','uncertain':'uncertain'}[response['position']]}
        if not isinstance(response,dict) or set(response)!={'answer'} or response['answer'] not in {'header','footer','keep','uncertain'}:
            raise ValueError('invalid furniture judgment')
        answer=response['answer'];c=state['items'][0];sid=c['source_id']
        structure=dict(role='running_'+answer,omitted=True) if answer in {'header','footer'} else None
        decision=dict(source_id=sid,status='edit' if structure else 'uncertain' if answer=='uncertain' else 'no_change',
                      edits=[],structure=structure,reason='Local model judged the pre-nominated margin text against the supplied original page image.')
        return json.dumps(dict(decisions=[decision],systemic=None,source_layouts=[],source_additions=[]),ensure_ascii=False)
    if state.get('simple_transcription'):
        if (not isinstance(response,dict) or set(response)!={'literal','continues_previous','uncertain'}
                or type(response['continues_previous']) is not bool or type(response['uncertain']) is not bool
                or not isinstance(response['literal'],str)):
            raise ValueError('invalid focused transcription fields')
        if response['uncertain']:
            # Preserve the uncertain literal in the original provider response,
            # never apply it as a confirmed transcription.
            answer,literal,relation='uncertain','','none'
        elif response['literal'].strip():
            answer,literal,relation='text',response['literal'],'continue' if response['continues_previous'] else 'independent'
        else:
            answer,literal,relation='no_text','','none'
        response={'results':[dict(candidate=0,answer=answer,literal=literal,relation=relation,
                                  reason='Local model transcribed this nominated image and judged its relation to the supplied adjacent source.') ]}
    if not isinstance(response,dict) or set(response)!={'results'} or not isinstance(response['results'],list):
        raise ValueError('invalid focused response')
    items=state['items']; kind=state['kind'];targets=state['targets'];task=state['task']
    expected=set(range(len(items)));seen=set();layouts={};additions=[];uncertain=set()
    for answer in response['results']:
        fields={'candidate','answer','reason'} | ({'literal','relation'} if kind=='missing' else set())
        if not isinstance(answer,dict) or set(answer)!=fields:raise ValueError('invalid focused answer fields')
        index=answer['candidate']
        if type(index) is not int or index not in expected or index in seen:raise ValueError('invalid focused candidate identity')
        seen.add(index); c=items[index]
        reason=answer['reason']
        if not isinstance(reason,str) or not reason.strip() or len(reason)>120:raise ValueError('invalid focused reason')
        image_index=index
        if kind=='paragraph':
            if answer['answer'] not in {'split','keep','uncertain'}:raise ValueError('invalid paragraph answer')
            if answer['answer']=='split':
                layout=layouts.setdefault(c['source_id'],dict(source_id=c['source_id'],breaks=[],image_index=image_index,reason=reason))
                layout['breaks'].append(dict(before=c['before'],after=c['after']))
            elif answer['answer']=='uncertain':uncertain.add(c['source_id'])
        else:
            if answer['answer'] not in {'text','no_text','uncertain'}:raise ValueError('invalid missing-line answer')
            literal,relation=answer['literal'],answer['relation']
            if answer['answer']!='text':
                if literal!='' or relation!='none':raise ValueError('non-edit missing answer contains a change')
                if answer['answer']=='uncertain':uncertain.update(task['source_ids'])
                continue
            if not isinstance(literal,str) or not literal.strip() or len(literal)>200 or '\n' in literal or '\r' in literal:
                raise ValueError('missing literal must be one bounded visible line')
            if relation not in {'continue','independent'} or relation=='continue' and not c['after']:
                raise ValueError('invalid missing-line relationship')
            if (c.get('numeric_index_continuation') is True and re.fullmatch(r'[\d\s,，、—–-]+',literal)
                    and re.search(r'\d',literal)):
                relation='continue'
                reason='Program-derived numeric-index continuation: visible digits follow an unfinished numbered entry at its hanging margin.'
            match = missing_line_match(literal, relation, *(targets[s]['text'] if s else None
                                                           for s in (c['after'], c['before'])))
            if match == 'uncertain':
                uncertain.update(task['source_ids'])
            if match:
                continue
            def anchor(sid,side):
                if sid is None:return None
                text=targets[sid]['text'];piece=text[-48:] if side=='after' else text[:48]
                if not piece.strip() or text.count(piece)!=1:raise ValueError('ambiguous program-derived anchor')
                return dict(source_id=sid,literal=piece)
            additions.append(dict(physical_page=task['page']+1,bbox=c['bbox'],literal=literal,
                anchors={side:anchor(c[side],side) for side in ('after','before')},
                relation=dict(kind='continue',anchor_source_id=c['after'],separator='') if relation=='continue' else dict(kind='independent'),
                image_index=image_index,reason=reason,page_start=c['after'] is None,page_end=c['before'] is None))
    if seen!=expected:raise ValueError('focused response did not judge every candidate')
    # Source decisions here only preserve existing text; candidate answers are
    # the visual claim. This is not a claim of whole-source transcription QA.
    decisions=[dict(source_id=sid,status='uncertain' if sid in uncertain else 'no_change',edits=[],structure=None,
                    reason='Focused visual candidate judgment; source text outside this candidate was not rechecked.') for sid in task['source_ids']]
    return json.dumps(dict(decisions=decisions,systemic=None,source_layouts=list(layouts.values()),source_additions=additions),ensure_ascii=False)
