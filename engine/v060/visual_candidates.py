"""Cheap independent raster cues nominate tasks; they never authorize edits.

All geometry is original-page normalized. No title, page number or book text
is used as a selector. Detection remains independent of model answers.
"""
import copy
import statistics
import re
from collections import Counter
from PIL import Image, ImageDraw
from engine.v050.document import canonical, digest
from engine.v050.paragraphs import _index_pages
from .phrase_loops import facsimile_candidates

POLICY = "raster_structure_candidates_v3"


def _bands(mask, min_height=2):
    """Contiguous occupied scanlines, ignoring isolated one-pixel dust."""
    spans = []
    start = None
    for y in range(mask.height):
        occupied = mask.crop((0, y, mask.width, y + 1)).histogram()[255] >= 3
        if occupied and start is None:
            start = y
        if start is not None and (not occupied or y == mask.height - 1):
            end = y if not occupied else y + 1
            if end - start >= min_height:
                box = mask.crop((0, start, mask.width, end)).getbbox()
                if box:
                    spans.append((box[0], start, box[2], end))
            start = None
    return spans


def _mask(page, max_edge=1400):
    import pymupdf
    scale = min(2., max_edge / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    return image.point(lambda v: 255 if v < 170 else 0)


def _norm(box, width, height):
    return [round(box[0]/width, 6), round(box[1]/height, 6),
            round(box[2]/width, 6), round(box[3]/height, 6)]


def _pixel(box, width, height):
    return (max(0, int(box[0]*width)), max(0, int(box[1]*height)),
            min(width, int(box[2]*width+.999)), min(height, int(box[3]*height+.999)))


def paragraph_candidates(block, mask):
    text = block['text']
    if block.get('role') != 'body' or block.get('omitted') or '\n' not in text or not block.get('bbox'):
        return []
    crop = _pixel(block['bbox'], mask.width, mask.height)
    lines = _bands(mask.crop(crop))
    if len(lines) < 2:
        return []
    heights = [b[3]-b[1] for b in lines]
    typical = statistics.median(heights)
    # Raster cumulative line widths approximate a literal boundary's position;
    # this nominates ambiguity, never computes a replacement text offset.
    widths = [b[2]-b[0] for b in lines]
    total = sum(widths)
    char_count = len(''.join(text.split()))
    if not char_count or typical < 3:
        return []
    char_width = total/char_count
    baseline = min(b[0] for b in lines)
    candidates = []
    chunks = text.split('\n')
    position = 0
    for before_line, after_line in zip(chunks, chunks[1:]):
        position += len(before_line)
        before, after = before_line[-48:], after_line[:48]
        if before.strip() and after.strip() and text.count(before+'\n'+after) == 1:
            fraction = len(''.join(text[:position].split()))/char_count
            accumulated = 0
            options = []
            for index, width in enumerate(widths[:-1]):
                accumulated += width
                options.append((abs(accumulated - fraction*total), index))
            error, index = min(options)
            following = lines[index+1]
            indent = following[0]-baseline
            short = max(widths) - widths[index]
            if error <= max(3*char_width, .08*total) and indent >= 1.5*typical:
                candidates.append(dict(source_id=block['source_id'], before=before, after=after,
                    bbox=block['bbox'], cue=dict(indent_pixels=indent, preceding_shortfall=short,
                                                alignment_error=round(error,2))))
        position += 1
    return candidates


def missing_candidates(rows, mask):
    text_heights = [b[3]-b[1] for b in _bands(mask)
                    if 4 <= b[3]-b[1] <= mask.height*.035 and b[2]-b[0] >= 2*(b[3]-b[1])]
    min_height = max(4, .45*statistics.median(text_heights)) if text_heights else 4
    remaining = mask.copy()
    draw = ImageDraw.Draw(remaining)
    # Scanner border streaks can join an otherwise isolated text line through
    # horizontal projection. Exclude only the outer page border from this cue.
    edge=max(1,round(mask.width*.05))
    draw.rectangle((0,0,edge,mask.height),fill=0)
    draw.rectangle((mask.width-edge,0,mask.width,mask.height),fill=0)
    for row in rows:
        if row.get('bbox'):
            x0,y0,x1,y1 = _pixel(row['bbox'], mask.width, mask.height)
            pad = max(1, round(mask.height*.0015))
            draw.rectangle((x0-pad,y0-pad,x1+pad,y1+pad), fill=0)
    bands = _bands(remaining)
    results = []
    visible = [r for r in rows if r.get('bbox') and r.get('text','').strip() and not r.get('omitted')]
    visible.sort(key=lambda r:r['order'])
    for box in bands:
        x0,y0,x1,y1 = box
        w,h=x1-x0,y1-y0
        if not (min_height <= h <= mask.height*.035 and h*1.3 <= w <= h*45
                and x0 >= mask.width*.055 and x1 <= mask.width*.96
                and y0 >= mask.height*.055 and y1 <= mask.height*.96):
            continue
        density = remaining.crop(box).histogram()[255]/(w*h)
        if not .08 <= density <= .8:
            continue
        normalized = _norm(box,mask.width,mask.height)
        # Do not nominate a source fragment at the edge of an existing box.
        if any(r.get('bbox') and min(normalized[3],r['bbox'][3])-max(normalized[1],r['bbox'][1]) > h/mask.height*.2
               for r in rows):
            continue
        previous=[r for r in visible if r['bbox'][3] <= normalized[1]]
        following=[r for r in visible if r['bbox'][1] >= normalized[3]]
        left=previous[-1] if previous else None
        right=following[0] if following else None
        if not left and not right:
            continue  # Empty physical pages retain the existing page-inspection task.
        if left and right and visible.index(right) != visible.index(left)+1:
            continue
        results.append(dict(bbox=normalized, after=left['source_id'] if left else None,
                            before=right['source_id'] if right else None,
                            cue=dict(ink_density=round(density,3),height_pixels=h)))
    return results


def header_separator(block, rows, mask, established_headers):
    """A rule below a marginal label, matching a nearby established header band.

    This only changes the visual question. It does not itself omit the label.
    A chapter title without an established neighboring header band is excluded.
    """
    box=block['bbox']
    if box[3]>=.15:
        return None
    peers=[b for b in established_headers if 0<abs(b['page']-block['page'])<=2
           and abs((b['bbox'][1]+b['bbox'][3]-box[1]-box[3])/2)<.02]
    following=[b['bbox'][1] for b in rows if b.get('bbox') and not b.get('omitted')
               and b['source_id']!=block['source_id'] and b['bbox'][1]>=box[3]]
    if not peers or not following:
        return None
    end=min(min(following),.18)
    y0,y1=round(box[3]*mask.height),round(end*mask.height)
    if y1<=y0:
        return None
    strip=mask.crop((0,y0,mask.width,y1))
    border=ImageDraw.Draw(strip)
    edge=max(1,round(mask.width*.05))
    border.rectangle((0,0,edge,strip.height),fill=0)
    border.rectangle((strip.width-edge,0,strip.width,strip.height),fill=0)
    for x0,a,x1,b in _bands(strip,min_height=1):
        height=b-a;width=x1-x0
        if (width>=mask.width*.5 and height<=mask.height*.006
                and x0<mask.width*.25 and x1>mask.width*.75):
            # Slight scan skew spreads a one-pixel rule across several rows.
            # Require horizontal continuity instead of a dense filled rectangle.
            rule=strip.crop((x0,a,x1,b))
            coverage=sum(rule.crop((x,0,x+1,height)).getbbox() is not None for x in range(width))/width
            if coverage<.9:
                continue
            return dict(bbox=_norm((x0,a+y0,x1,b+y0),mask.width,mask.height),
                        neighboring_header_sources=[b['source_id'] for b in peers])
    return None


def detect(document, prepared):
    """Return an audit inventory; no source mutations, no model calls."""
    import pymupdf
    from .printed_layout import boundary_measurements, classify_boundary, embedded_folios, folio_witnesses
    pages = {}
    for block in prepared['blocks']:
        pages.setdefault(block['page'],[]).append(block)
    result = dict(policy=POLICY, input_digest=document['input_digest'], pages=[])
    index_pages=_index_pages(prepared['blocks'])
    sources={b['source_id']:b for b in prepared['blocks']}
    pairs=[i for i in prepared['issues'] if i['kind']=='paragraph_boundary'
           and len(i['source_ids'])==2 and all(sources[s]['page'] not in index_pages for s in i['source_ids'])]
    by_page={}
    for issue in pairs:
        for sid in issue['source_ids']:
            by_page.setdefault(sources[sid]['page'],set()).add(sid)
    measurements={}
    loops = {i['source_ids'][0]: i['loop_evidence'] for i in prepared['issues']
             if i['kind'] == 'ocr_phrase_loop'}
    witnesses=folio_witnesses(prepared['blocks'])
    result.update(boundaries={}, embedded_folios=[])
    established_headers=[b for b in prepared['blocks'] if b.get('omitted') and b.get('bbox')
                         and b.get('role') in {'running_furniture','running_header'} and b['bbox'][3]<.15]
    with pymupdf.open(document['pdf']) as pdf:
        for page in range(len(pdf)):
            mask=_mask(pdf[page])
            rows=pages.get(page,[])
            facsimiles=facsimile_candidates(pdf[page], rows, loops) if loops else []
            folios=embedded_folios(page,rows,mask,witnesses)
            if page in by_page:
                measurements.update(boundary_measurements(rows,mask,by_page[page],folios))
            result['embedded_folios'].extend(folios)
            # A hanging continuation in a recognized index is not a prose
            # paragraph. Preserve the existing index classifier's boundary.
            paragraphs=[] if page in index_pages else [c for b in rows for c in paragraph_candidates(b,mask)]
            missing=missing_candidates(rows,mask)
            by_id={b['source_id']:b for b in rows}
            if page in index_pages:
                for c in missing:
                    left=by_id.get(c['after'])
                    if (left and re.search(r'\d\s*[,，、—–-]\s*$',left['text'])
                            and c['bbox'][0] > left['bbox'][0]+.01):
                        c['numeric_index_continuation']=True
            registered={sid for i in prepared['issues'] if i['kind']=='uncertain_furniture' for sid in i['source_ids']}
            substantial=any(b.get('role') in {'body','toc','toc_entry'} and len(b['text'])>=80 for b in rows) or sum(b.get('role') in {'body','toc_entry','toc'} for b in rows)>=3
            furniture=[dict(source_id=b['source_id'],bbox=b['bbox']) for b in rows
                       if substantial and b['source_id'] in registered and b.get('role')=='furniture_candidate'
                       and not b.get('omitted') and b.get('bbox') and (b['bbox'][3]<.15 or b['bbox'][1]>.85)]
            for c in furniture:
                separator=header_separator(by_id[c['source_id']],rows,mask,established_headers)
                if separator:
                    c['header_separator']=separator
            if paragraphs or missing or furniture or facsimiles:
                result['pages'].append(dict(page=page, paragraph=paragraphs, missing=missing,
                                            furniture=furniture, facsimile=facsimiles))
    for issue in pairs:
        left,right=sorted((sources[s] for s in issue['source_ids']), key=lambda b:b['page'])
        if right['page']!=left['page']+1:
            continue
        evidence=classify_boundary(left,right,measurements.get(left['source_id']),measurements.get(right['source_id']))
        if evidence:
            folio=next((f for f in result['embedded_folios'] if f['source_id']==left['source_id']),None)
            if folio:
                evidence['printed_folio']=folio['printed_label']
            result['boundaries'][issue['issue_id']]=evidence
    return result


def nominate(prepared, inventory):
    result=copy.deepcopy(prepared)
    for issue in result['issues']:
        if issue['issue_id'] in inventory.get('boundaries',{}):
            issue['printed_boundary']=inventory['boundaries'][issue['issue_id']]
    for page in inventory['pages']:
        for item in page.get('facsimile', []):
            ids = item['source_ids']
            # Upgrade the text-only signal(s) to one focused task for the
            # connected patch. Missing geometry retains the original issue.
            raw_ids = [i['issue_id'] for i in result['issues']
                       if i['kind'] == 'ocr_phrase_loop' and i['source_ids'][0] in ids]
            result['issues'] = [i for i in result['issues'] if i['issue_id'] not in raw_ids]
            issue = dict(kind='visual_facsimile', page=page['page'], source_ids=ids, severity='high',
                         raw_loop_issue_ids=raw_ids,
                         reason='Extreme consecutive OCR phrase repetition; classify this original image region.',
                         visual_candidates=dict(kind='facsimile', items=[item], policy='phrase_loop_region_v1'))
            issue['issue_id'] = digest(canonical(issue))[:20]
            result['issues'].append(issue)
        for kind, candidates in [('paragraph',page['paragraph']),('missing',page['missing']),('furniture',page.get('furniture',[]))]:
            if not candidates:
                continue
            for candidate in candidates:
                ids=sorted({candidate['source_id']} if kind in {'paragraph','furniture'} else
                           {candidate[side] for side in ('after','before') if candidate[side]})
                issue=dict(kind='visual_'+kind, page=page['page'], source_ids=ids, severity='high',
                           reason='Independent raster cue requires a focused visual model judgment; no edit is authorized by this cue.',
                           visual_candidates=dict(kind=kind, items=[candidate], policy=POLICY))
                issue['issue_id']=digest(canonical(issue))[:20]
                result['issues'].append(issue)
    result['stats']['visual_candidate_pages']=len(inventory['pages'])
    result['stats'].update(issues=len(result['issues']),
                           issue_kinds=dict(Counter(i['kind'] for i in result['issues'])),
                           issue_severity=dict(Counter(i['severity'] for i in result['issues'])))
    return result
