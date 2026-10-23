"""Offline geometry experiment: propose joins, never edit text or production output."""
from __future__ import annotations
import argparse
import json
import re
import sys
import time
from pathlib import Path
from statistics import median
import pymupdf
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine.v050.document import load_document
from engine.v050.local import prepare


def ink_lines(image, box):
    """Return significant ink bands in page pixels; no recognition or PDF text."""
    w, h = image.size
    x0, y0, x1, y1 = [round(v * n) for v, n in zip(box, (w, h, w, h))]
    x0, y0, x1, y1 = max(0, x0 - 2), max(0, y0 - 2), min(w, x1 + 2), min(h, y1 + 2)
    mask = image.crop((x0, y0, x1, y1)).convert('L').point(lambda p: 255 if p < 160 else 0)
    rows = [y for y in range(mask.height) if mask.crop((0, y, mask.width, y + 1)).histogram()[255] >= max(3, mask.width * .012)]
    bands = []
    for y in rows:
        if not bands or y - bands[-1][-1] > 3:
            bands.append([y])
        else:
            bands[-1].append(y)
    result = []
    for band in bands:
        top, bottom = band[0], band[-1] + 1
        if bottom - top < 5:
            continue
        line = mask.crop((0, top, mask.width, bottom))
        cols = [x for x in range(line.width) if line.crop((x, 0, x + 1, line.height)).histogram()[255] >= max(2, line.height * .1)]
        if cols and cols[-1] - cols[0] > w * .04:
            result.append([x0 + cols[0], y0 + top, x0 + cols[-1] + 1, y0 + bottom])
    return result


def page_geometry(image, blocks):
    rows = {b['source_id']: ink_lines(image, b['bbox']) for b in blocks if b.get('bbox')}
    lines = [line for row in rows.values() for line in row]
    wide = [line for line in lines if line[2] - line[0] >= image.width * .55]
    if len(wide) < 5:
        return dict(usable=False, reason='too_few_full_width_lines', lines=rows)
    font = median(line[3] - line[1] for line in lines)
    left = median(sorted(line[0] for line in wide)[:max(3, len(wide) // 2)])
    right = median(line[2] for line in wide)
    witnesses = [sid for sid, row in rows.items() if len(row) >= 2
                 and 1.5 <= (row[0][0] - left) / font <= 2.8
                 and abs(row[1][0] - left) <= .4 * font]
    interior = [line for row in rows.values() for line in row[1:]]
    aligned = bool(interior) and sum(abs(line[0] - left) <= .5 * font for line in interior) / len(interior) >= .9
    same_font = sum(.75 <= (line[3] - line[1]) / font <= 1.35 for line in lines) / len(lines) >= .9
    boxes = [b['bbox'] for b in blocks if b.get('bbox')]
    columns = any(min(a[3], b[3]) - max(a[1], b[1]) > .01 and (a[2] < b[0] or b[2] < a[0])
                  for i, a in enumerate(boxes) for b in boxes[i + 1:])
    return dict(usable=aligned and same_font and not columns, left=left, right=right,
                font_height=font, indent_witnesses=witnesses, aligned=aligned,
                same_font=same_font, multiple_columns=columns, lines=rows)


def assess(left, right, before, after):
    evidence = dict(previous_page={k: v for k, v in before.items() if k != 'lines'},
                    next_page={k: v for k, v in after.items() if k != 'lines'})
    if not before['usable'] or not after['usable']:
        return False, 'unreliable_page_geometry', evidence
    a, b = before['lines'].get(left['source_id'], []), after['lines'].get(right['source_id'], [])
    if not a or not b:
        return False, 'missing_boundary_ink', evidence
    x, y = a[-1], b[0]
    f, g = before['font_height'], after['font_height']
    metrics = dict(previous_last_ink=x, next_first_ink=y,
                   previous_right_gap_fonts=(before['right'] - x[2]) / f,
                   previous_left_offset_fonts=(x[0] - before['left']) / f,
                   next_indent_fonts=(y[0] - after['left']) / g,
                   boundary_font_ratio=(x[3] - x[1]) / (y[3] - y[1]))
    evidence.update(metrics)
    checks = dict(unfinished_sentence=not re.search(r'[。！？!?；;：:][”’"』」）)]*$', left['text'].rstrip()),
                  full_last_line=abs(metrics['previous_right_gap_fonts']) <= .45 and abs(metrics['previous_left_offset_fonts']) <= .4,
                  flush_next_line=abs(metrics['next_indent_fonts']) <= .35,
                  other_indented_paragraphs=len(after['indent_witnesses']) >= 2,
                  matching_font=.8 <= f / g <= 1.25 and .8 <= metrics['boundary_font_ratio'] <= 1.25)
    evidence['checks'] = checks
    return all(checks.values()), ','.join(k for k, v in checks.items() if not v) or 'all_geometry_checks', evidence


def run(folder, out, dpi=150):
    started = time.monotonic()
    document = load_document(folder)
    local = prepare(document)
    ids = {b['source_id']: b for b in local['blocks']}
    candidates = [i for i in local['issues'] if i['kind'] == 'paragraph_boundary' and i['severity'] == 'low']
    pages, images, results = {}, {}, []
    out.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(document['pdf']) as pdf:
        for issue in candidates:
            pair = [ids[sid] for sid in issue['source_ids']]
            if len(pair) != 2 or any(b['role'] != 'body' for b in pair) or pair[1]['page'] != pair[0]['page'] + 1:
                results.append(dict(issue_id=issue['issue_id'], propose_join=False, reason='not_adjacent_body_pair'))
                continue
            for block in pair:
                p = block['page']
                if p not in pages:
                    pix = pdf[p].get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
                    images[p] = Image.frombytes('L', (pix.width, pix.height), pix.samples)
                    body = [b for b in local['blocks'] if b['page'] == p and b['role'] == 'body' and not b['omitted']]
                    pages[p] = page_geometry(images[p], body)
            proposal, reason, evidence = assess(*pair, *(pages[b['page']] for b in pair))
            results.append(dict(issue_id=issue['issue_id'], source_ids=issue['source_ids'],
                                physical_pages=[b['page'] + 1 for b in pair], propose_join=proposal,
                                reason=reason, geometry=evidence))
        for p in sorted({p - 1 for row in results if row['propose_join'] for p in row['physical_pages']}):
            images[p].save(out / f'p{p + 1:03}.png')
    result = dict(experiment='paragraph_geometry_v1', input=str(Path(folder).resolve()), dpi=dpi,
                  api_requests=0, applied_edits=0, candidates=len(candidates),
                  proposals=sum(row['propose_join'] for row in results), pages_rendered=len(pages),
                  elapsed_seconds=round(time.monotonic() - started, 3), results=results,
                  limitation='Proposals only. Geometry cannot prove paragraph semantics; previously revealed cases are regression examples, not independent holdout validation.')
    (out / 'report.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return {k: v for k, v in result.items() if k != 'results'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if not args.out.resolve().is_relative_to((ROOT / 'runs').resolve()):
        parser.error('Private page images must stay under runs/.')
    print(json.dumps(run(args.input, args.out), ensure_ascii=False))


if __name__ == '__main__':
    main()
