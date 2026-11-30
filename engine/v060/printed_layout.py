"""Measure printed line starts/ends and distinguish a bound-in folio from prose."""
from collections import defaultdict
from statistics import median
import re

from .visual_candidates import _bands, _mask, _pixel, _norm


def _lines(row, mask):
    x, y, right, bottom = _pixel(row['bbox'], mask.width, mask.height)
    return [(a+x, b+y, c+x, d+y) for a,b,c,d in _bands(mask.crop((x,y,right,bottom)))
            if d-b >= max(5, .007*mask.height)]


def intra_block_break_evidence(pdf_path, page, block, before, after):
    """Measure a uniquely mapped original newline; page is zero-based.

    Do not infer which printed line an OCR newline represents when the line
    counts or relative widths disagree. Only use stable, repeated ink margins.
    """
    if not pdf_path or not block.get('bbox') or not before or not after:
        return None
    text = block['text']
    needle = before + '\n' + after
    if text.count(needle) != 1:
        return None
    index = text.count('\n', 0, text.index(needle))
    literals = text.split('\n')
    if len(literals) < 4 or any(not s.strip() for s in literals):
        return None
    import pymupdf
    try:
        with pymupdf.open(pdf_path) as pdf:
            if not 0 <= page < len(pdf):
                return None
            lines = _lines(block, _mask(pdf[page]))
    except (OSError, RuntimeError, ValueError):
        return None
    if len(lines) != len(literals):
        return None
    em = median(b[3]-b[1] for b in lines)
    widths = [b[2]-b[0] for b in lines]
    lengths = [sum(1 if ord(c) >= 0x2e80 else .55 for c in s if not c.isspace()) for s in literals]
    pitch = median(w/n for w,n in zip(widths,lengths))
    if (any(not .68*em <= b[3]-b[1] <= 1.4*em for b in lines)
            or any(abs(w-length*pitch) > max(2*em,.25*w) for w,length in zip(widths,lengths))):
        return None
    long = [b for b,w in zip(lines,widths) if w >= max(widths)*.85 and w >= 10*em]
    if len(long) < 3:
        return None
    left, right = median(b[0] for b in long), median(b[2] for b in long)
    aligned = [b for b in long if abs(b[0]-left) <= .55*em and abs(b[2]-right) <= .55*em]
    if len(aligned) < max(3, len(long)*.6):
        return None
    steps = [b[1]-a[1] for a,b in zip(lines,lines[1:])]
    other_steps = steps[:index]+steps[index+1:]
    leading = median(other_steps)
    if not .95*em <= leading <= 3*em or sum(abs(s-leading) <= .22*em for s in other_steps) < 2:
        return None
    short = (right-lines[index][2])/em
    indent = (lines[index+1][0]-left)/em
    extra = (steps[index]-leading)/leading
    contradicts = abs(short) <= .85 and abs(indent) <= .5 and abs(extra) <= .20
    supports = (short >= 2.2 or indent >= 1.4 or extra >= .35) and not (short < -1 or indent < -.7 or extra < -.2)
    if not (contradicts or supports):
        return None
    return dict(contradicts_split=contradicts, supports_split=supports, prev_shortfall=round(short, 3),
                next_indent=round(indent, 3), extra_gap_ratio=round(extra, 3),
                reference_lines=len(aligned), glyph_height=em)


def boundary_measurements(rows, mask, targets, folios=()):
    """Use long lines of ordinary prose in the same column as margin witnesses."""
    by_id = {r['source_id']: _lines(r, mask) for r in rows
             if r.get('bbox') and r.get('role') == 'body' and not r.get('omitted')}
    for folio in folios:
        if by_id.get(folio['source_id']):
            by_id[folio['source_id']].pop()
    long_lines = [line for lines in by_id.values() for line in lines
                  if line[2]-line[0] >= .60*mask.width]
    if len(long_lines) < 3:
        return {}
    em = median(r[3]-r[1] for r in long_lines)
    left = median(r[0] for r in long_lines)
    right = median(r[2] for r in long_lines)
    aligned = [r for r in long_lines if abs(r[0]-left) <= .55*em and abs(r[2]-right) <= .55*em]
    if len(aligned) < max(3, len(long_lines)*.5):
        return {}
    indented_starts=sum(1 for lines in by_id.values() if len(lines)>1
        and 1.35*em<=lines[0][0]-left<=3.2*em and abs(lines[1][0]-left)<=.55*em)
    result = {}
    for sid in targets:
        lines = by_id.get(sid)
        if not lines or any(not .65*em <= line[3]-line[1] <= 1.45*em for line in (lines[0], lines[-1])):
            continue
        result[sid] = dict(first_indent=round((lines[0][0]-left)/em,2),
                           last_shortfall=round((right-lines[-1][2])/em,2),
                           margin_left=left/mask.width, margin_right=right/mask.width,
                           reference_lines=len(aligned), glyph_height=em, indented_starts=indented_starts)
    return result


def folio_witnesses(blocks):
    pages = defaultdict(list)
    for b in blocks:
        if (b['kind']=='page_number' and b.get('bbox') and b['bbox'][1] > .82
                and re.fullmatch('[0-9]{1,5}', b['text'].strip())):
            pages[b['page']].append(b)
    return pages


def embedded_folios(page, rows, mask, witnesses):
    """Require a bracketed sequence and matching same-side ink position and size."""
    if page in witnesses:
        return []
    def single(p):
        entries = witnesses.get(p, ())
        return entries[0] if len(entries)==1 else None
    before, after = single(page-1), single(page+1)
    if not before or not after:
        return []
    number = int(before['text']) + 1
    if int(after['text']) != number+1:
        return []
    peers = [s for p in (page-2,page+2) if (s:=single(p)) and int(s['text'])==number+p-page]
    if not peers:
        return []
    results = []
    for row in rows:
        match = re.search(r'\n[ \t]*([0-9]{1,5})[ \t]*\Z',row['text'])
        if not (row.get('role')=='body' and row.get('bbox') and row['bbox'][3]>.82
                and match and int(match[1])==number and row['text'][:match.start()].strip()):
            continue
        lines = _lines(row,mask)
        if len(lines)<2:
            continue
        box = _norm(lines[-1], mask.width, mask.height)
        if box[1] < .82 or any(b.get('bbox') and b['bbox'][1]>box[1] for b in rows if b!=row):
            continue
        def matches(peer):
            a = peer['bbox']
            return (abs((box[0]+box[2]-a[0]-a[2])/2)<.025 and
                    abs((box[1]+box[3]-a[1]-a[3])/2)<.014 and
                    .48 <= (box[2]-box[0])/(a[2]-a[0]) <= 1.55 and
                    .48 <= (box[3]-box[1])/(a[3]-a[1]) <= 1.5)
        if all(matches(peer) for peer in peers):
            results.append(dict(source_id=row['source_id'], printed_label=match[1], bbox=box,
                literal_suffix=match[0], page=page, witnesses=[b['source_id'] for b in [before,after,*peers]]))
    return results


def _sentence_end(text):
    return re.sub(r'(?:\[\^[^\]\n]+\]|[①-⑳”’」』）)"\'\s])+\Z', '', text)


def boundary_evidence(left, right, a, b):
    """Strict auto-resolution thresholds, stricter than model-facing cues."""
    if not a or not b or min(a.get('reference_lines', 0), b.get('reference_lines', 0)) < 3:
        return None
    if all(key in a and key in b for key in ('margin_left', 'margin_right')):
        # Facing pages can shift horizontally, but their text-column widths
        # must still agree. Do not use unrelated column sizes as references.
        if abs((a['margin_right']-a['margin_left']) - (b['margin_right']-b['margin_left'])) > .06:
            return None
    end = _sentence_end(left['text'])
    terminal = end.endswith(('。', '！', '？', '!', '?', '.', '…'))
    short, indent = a['last_shortfall'], b['first_indent']
    if short >= 2.2 and 1.4 <= indent <= 3.2 and terminal:
        return 'separate'
    if (abs(short) <= 1.0 and abs(indent) <= .5 and (a['indented_starts'] or b['indented_starts'])
            and end and not terminal and not end.endswith(tuple('；;：:'))):
        return 'join'
    return None


def classify_boundary(left, right, a, b):
    if not a or not b:
        return None
    end = re.sub(r'[①-⑳”’」』）)\s]+$', '', left['text'])
    terminal = end.endswith(('。','！','？','!','?'))
    indent, shortfall = b['first_indent'], a['last_shortfall']
    conclusion = None
    if 1.35<=indent<=3.2 and terminal and shortfall>=.9:
        conclusion='separate'
    elif ((a['indented_starts'] or b['indented_starts']) and abs(indent)<=.45 and abs(shortfall)<=.55
          and not terminal and re.search(r'[\u3400-\u9fff]',end[-12:])):
        conclusion='join'
    return dict(previous=a, following=b, supported_relation=conclusion)

def heading_evidence(task, blocks):
    """Check local print conventions for a nominated title with no printed TOC match."""
    if task.get('kinds') not in (['embedded_heading'], ['dialogue_heading']):
        return None
    rows=[b for b in blocks if b['page']==task['page'] and not b.get('omitted')]
    titles=[b for b in rows if b['source_id'] in task['source_ids'] and b.get('role')=='heading']
    if len(titles)!=1:
        return None
    title=titles[0]
    pos=rows.index(title)
    if not 0<pos<len(rows)-1:
        return None
    prev,nxt=rows[pos-1],rows[pos+1]
    if any(b.get('role')!='body' for b in (prev,nxt)) or not all(b.get('bbox') for b in (prev,title,nxt)):
        return None
    a,t,b=prev['bbox'],title['bbox'],nxt['bbox']
    height=t[3]-t[1]
    if task['kinds']==['dialogue_heading']:
        # Same left inset as a two-character prose start, ordinary leading on
        # both sides, and an entire utterance bounded by quotation marks.
        indent=(t[0]-min(a[0],b[0]))/max(.001,min(a[2]-a[0],b[2]-b[0]))
        gaps=[round((t[1]-a[3])/height,3),round((b[1]-t[3])/height,3)]
        if (.035<=indent<=.125 and all(-.1<=g<=.6 for g in gaps)
                and re.fullmatch(r'[“「『].+[？?][”」』]',title['text'].strip())):
            return dict(role='body',source_id=title['source_id'], paragraph_indent_fraction=round(indent,4),
                        gaps_in_line_heights=gaps, neighbors=[prev['source_id'],nxt['source_id']])
    else:
        # Independently bracket the excerpt: colon, centered title, a body
        # excerpt marked at both ends, and the same title quoted in nearby prose.
        body_center=(b[0]+b[2])/2
        name=re.split(r'[（(]',title['text'].strip())[0].strip()
        if len(name)<2:
            return None
        mentions=[r['source_id'] for r in rows[max(0,pos-5):pos] if r.get('role')=='body'
                  and any(op+name+cl in r['text'] for op,cl in [('“','”'),('《','》'),('「','」'),('"','"')])]
        if (mentions and prev['text'].rstrip().endswith((':','：')) and abs((t[0]+t[2])/2-body_center)<.05
                and re.match(r'^(?:…{1,}|\.{3,}).*(?:…{1,}|\.{3,})[”」』]?$',nxt['text'].strip(),re.S)):
            return dict(role='inset_title',source_id=title['source_id'],quoted_title_sources=mentions,
                        introducer=prev['source_id'],excerpt=nxt['source_id'])
    return None
