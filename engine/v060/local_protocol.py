"""Compact, lossless identifiers for local visual review, not relaxed validation.

The model explicitly lists unchanged targets. Missing confirmations are errors,
never silently filled in. Shared source/geometry validators still run afterwards.
"""
import copy
import json
from . import focused_review

POLICY = "local_compact_review_v4_printed_layout"


class SourceMap(dict):
    """Exact source IDs and syntactically valid original newline anchors."""
    pass


def _map_ids(value, mapping, key=None):
    if key in {"source_id", "anchor_source_id"}:
        if value not in mapping or isinstance(value, bool):
            raise ValueError("local review references an unknown source identifier")
        return mapping[value]
    if key == "source_ids":
        return [_map_ids(item, mapping, "source_id") for item in value]
    if isinstance(value, dict):
        return {name: _map_ids(item, mapping, name) for name, item in value.items()}
    if isinstance(value, list):
        return [_map_ids(item, mapping) for item in value]
    return value


def encode(prompt):
    """Return provider prompt, bounded output schema and exact inverse ID map."""
    if "\nREQUEST=" not in prompt:
        return prompt, "json", None
    head, raw = prompt.split("\nREQUEST=", 1)
    request = json.loads(raw)
    if request['task'].get('visual_candidates'):
        return focused_review.encode(request)
    task = request['task']
    targets = request['targets']
    if (task.get('kinds') == ['paragraph_boundary'] and len(targets) == 2
            and all(t['role'] == 'body' for t in targets) and targets[0]['page'] < targets[1]['page']):
        left, right = targets
        question = ('判断图一页末和图二页首的正文是否属于同一段。参考原图行首缩进、句子是否完整及条目排版。'
                    '若是索引，两个不同词条必须分开，页码列表续行接回原词条；若是正文，区别自然折页和另起一段。'
                    '只回答 join、separate 或 uncertain。前段末尾：' + left['text'][-100:] + '\n后段开头：' + right['text'][:100])
        printed=task.get('printed_boundary')
        if printed:
            question += (f"\n原图测量：前页末行距正文右边缘 {printed['previous']['last_shortfall']} 字高，"
                         f"后页首行距正文左边缘 {printed['following']['first_indent']} 字高。"
                         "若满行折页后顶格续写，应接段；句末注号后另起缩进，应分段。")
            if printed.get('printed_folio'):
                question+=' 前页末尾的独立数字 '+printed['printed_folio']+' 已按相邻印刷页码及页脚位置核实，判断正文时略过。'
        prompt,schema,mapping=_relation_question(question, ['join','separate','uncertain'], targets, 'boundary')
        return prompt,schema,mapping
    if (task.get('kinds') in (['embedded_heading'], ['dialogue_heading']) and
            sum(t['role']=='heading' for t in targets)==1):
        title=next(t['text'] for t in targets if t['role']=='heading')
        question=('只判断“'+title+'”在原图中的作用。若是引述的作品题名或对话中的问句，'
                  '应留在该章正文，回答 inset；若是全书章节或小节标题，回答 section；看不清回答 uncertain。'
                  '结合题名前后的排版和文字。上下文：'+'\n'.join(t['text'][-160:] for t in targets))
        return _relation_question(question,['inset','section','uncertain'],targets,task['kinds'][0])
    if task.get('kinds') == ['contents_like_page']:
        question = ('请看原图判断这些行是否属于印刷目录或书后篇目清单。是则回答 contents；若这些行全部是实际章节开头则回答 chapters；'
                    '混合或无法判断回答 uncertain。目标行：' + '\n'.join(t['text'] for t in targets))
        return _relation_question(question, ['contents','chapters','uncertain'], targets, 'contents')
    originals = request["task"]["source_ids"]
    if len(set(originals)) != len(originals):
        raise ValueError("duplicate local target IDs")
    forward = {sid: index for index, sid in enumerate(originals)}
    inverse = SourceMap({index: sid for sid, index in forward.items()})
    inverse.boundaries = {}
    request = _map_ids(request, forward)
    candidates = []
    for target in request["targets"]:
        if target.get("role") != "body":
            continue
        literal = target["text"]
        lines = literal.split("\n")
        for left, right in zip(lines, lines[1:]):
            before, after = left[-48:], right[:48]
            if before.strip() and after.strip() and literal.count(before + "\n" + after) == 1:
                number = len(candidates)
                candidate = dict(boundary_id=number, source_id=target["source_id"], before=before, after=after)
                candidates.append(candidate)
                inverse.boundaries[number] = candidate
    request["layout_candidates"] = candidates
    if "V060 EXTENSIONS:" in head:
        start = head.index("source_layouts: at most")
        end = head.index("source_additions: at most", start)
        head = head[:start] + (
            "source_layouts: select only supplied layout_candidates that the image confirms are REAL paragraph starts, "
            "not ordinary printed line wraps. Each object has boundary_id, image_index, reason. "
            "Do not create anchors. If there are no candidates, source_layouts MUST be empty. "
            "For headings incorrectly assigned to dialogue, change structure.role to body, not source_layouts. "
            "Layout-only sources remain in checked. "
        ) + head[end:]
    head = head.replace("keys decisions, systemic, source_layouts and source_additions",
                        "keys checked, decisions, systemic, source_layouts and source_additions")
    head = head.replace("decisions contains exactly one object per target:",
                        "decisions contains only changed or uncertain targets:")
    head = head.replace("For no_change or uncertain, edits=[], structure=null.",
                        "For uncertain, edits=[], structure=null. For no_change, put its ID only in checked.")
    head = head.replace("the ordinary source decisions remain no_change with edits=[] and structure=null",
                        "put the unchanged source IDs in checked, not decisions")
    instruction = (
        "\nLOCAL COMPACT OUTPUT: source_id is the supplied integer, not a character offset. "
        "checked is an array of IDs you visually checked and found unchanged. "
        "decisions contains only edit or uncertain objects. Every target must occur EXACTLY ONCE "
        "across checked and decisions; missing, duplicated or invented IDs invalidate the response. "
        "Layout-only changes keep their source in checked. Use a short specific reason, never copy paragraphs. "
        "核对扫描原图，不依常识改字，不补全简称或姓名。原文与新文相同就不能提交文字修改。"
        "普通印刷折行不是段落边界，不要逐行拆段；只有原图明确的新段落才提交source_layouts。"
        "不确定就明确标uncertain，不得用猜测充当原图证据。\n"
    )
    ident = {"type": "integer", "enum": list(inverse)} if inverse else {"type": "integer"}
    text = {"type": "string", "maxLength": 160}
    decision = {"type": "object", "additionalProperties": False,
        "required": ["source_id", "status", "edits", "structure", "reason"],
        "properties": {"source_id": ident, "status": {"enum": ["edit", "uncertain"]},
            "edits": {"type": "array", "maxItems": 4, "items": {"type": "object",
                "additionalProperties": False, "required": ["old", "new"], "properties": {
                    "old": {"type": "string", "minLength": 1, "maxLength": 96},
                    "new": {"type": "string", "maxLength": 96}}}},
            "structure": {"type": ["object", "null"]}, "reason": text}}
    schema = {"type": "object", "additionalProperties": False,
        "required": ["checked", "decisions", "systemic", "source_layouts", "source_additions"],
        "properties": {
            "checked": {"type": "array", "maxItems": len(inverse), "items": ident},
            "decisions": {"type": "array", "maxItems": len(inverse), "items": decision},
            "systemic": {"type": ["object", "null"]},
            "source_layouts": {"type": "array", "maxItems": min(8, len(candidates)), "items": {
                "type": "object", "additionalProperties": False,
                "required": ["boundary_id", "image_index", "reason"], "properties": {
                    "boundary_id": {"type": "integer", "enum": list(inverse.boundaries) or [-1]},
                    "image_index": {"type": "integer", "minimum": 0}, "reason": text}}},
            "source_additions": {"type": "array", "maxItems": 4, "items": {"type": "object"}}}}
    return head + instruction + "REQUEST=" + json.dumps(request, ensure_ascii=False, separators=(",", ":")), schema, inverse


def _relation_question(question, answers, targets, kind):
    schema = {'type':'object','required':['answer'],'additionalProperties':False,
              'properties':{'answer':{'enum':answers}}}
    return question, schema, focused_review.FocusedMap(relation_kind=kind, answers=answers, targets=targets)


def decode(raw, inverse):
    if isinstance(inverse, focused_review.FocusedMap) and 'relation_kind' in inverse:
        response = json.loads(raw, object_pairs_hook=focused_review._unique)
        if not isinstance(response,dict) or set(response) != {'answer'} or response['answer'] not in inverse['answers']:
            raise ValueError('Invalid local visual relation judgment')
        answer = response['answer']
        reason='Local visual judgment: '+answer
        decisions = []
        for i, target in enumerate(inverse['targets']):
            change = None
            if inverse['relation_kind'] == 'boundary' and i == 1 and answer != 'uncertain':
                join = answer == 'join'
                if join != target.get('join_previous', False): change = dict(join_previous=join)
            elif inverse['relation_kind'] == 'contents' and answer != 'uncertain':
                role = 'toc_entry' if answer == 'contents' else 'heading'
                if role != target['role']: change = dict(role=role)
            elif inverse['relation_kind'] in ('embedded_heading','dialogue_heading') and target['role']=='heading' and answer=='inset':
                change=dict(role='inset_title' if inverse['relation_kind']=='embedded_heading' else 'body')
            decisions.append(dict(source_id=target['source_id'],structure=change,edits=[],
                status='uncertain' if answer=='uncertain' else 'edit' if change else 'no_change',
                reason=reason))
        return json.dumps(dict(decisions=decisions,systemic=None,source_layouts=[],source_additions=[]))

    if isinstance(inverse, focused_review.FocusedMap):
        return focused_review.decode(raw, inverse)
    if inverse is None:
        return raw
    result = json.loads(raw, object_pairs_hook=focused_review._unique)
    if not isinstance(result, dict) or set(result) != {"checked", "decisions", "systemic", "source_layouts", "source_additions"}:
        raise ValueError("invalid compact local response fields")
    checked, decisions = result["checked"], result["decisions"]
    if not isinstance(checked, list) or not isinstance(decisions, list):
        raise ValueError("local review confirmations must be arrays")
    ids = list(checked)
    for decision in decisions:
        if not isinstance(decision, dict) or decision.get("status") not in {"edit", "uncertain"}:
            raise ValueError("local decision must explicitly edit or remain uncertain")
        ids.append(decision.get("source_id"))
    if (any(type(value) is not int for value in ids) or len(ids) != len(set(ids))
            or set(ids) != set(inverse)):
        raise ValueError("local response did not explicitly review every target exactly once")
    result = copy.deepcopy(result)
    layouts = []
    seen = set()
    for layout in result["source_layouts"]:
        if not isinstance(layout, dict) or set(layout) != {"boundary_id", "image_index", "reason"}:
            raise ValueError("local layout must select an original boundary candidate")
        number = layout["boundary_id"]
        if type(number) is not int or number not in inverse.boundaries or number in seen:
            raise ValueError("unknown or duplicate local paragraph boundary")
        seen.add(number)
        candidate = inverse.boundaries[number]
        layouts.append(dict(source_id=candidate["source_id"],
            breaks=[dict(before=candidate["before"], after=candidate["after"])],
            image_index=layout["image_index"], reason=layout["reason"]))
    # One source can have several boundaries; the shared protocol expects one item per source.
    grouped = {}
    for layout in layouts:
        key = (layout["source_id"], layout["image_index"])
        if key in grouped:
            grouped[key]["breaks"].extend(layout["breaks"])
        else:
            grouped[key] = layout
    result["source_layouts"] = list(grouped.values())
    del result["checked"]
    result["decisions"].extend(dict(source_id=index, status="no_change", edits=[], structure=None,
        reason="Local model explicitly confirmed this source against the original image.") for index in checked)
    result = _map_ids(result, inverse)
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
