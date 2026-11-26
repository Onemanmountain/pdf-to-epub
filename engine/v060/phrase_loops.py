"""Detect extreme OCR loops and locate the scanned region for visual review."""
import re
from collections import Counter

from PIL import Image, ImageDraw, ImageFilter, ImageOps
from engine.v050.local import _box, _issue


# Reflowed whitespace may interrupt a loop. Require both many consecutive
# complete phrases and a substantial run; an ordinary refrain is insufficient.
_RUN = re.compile(r"(.{2,64}?)\1{11,}")


def phrase_loop(text):
    if len(text) < 128:
        return None
    compact = ''.join(text.split())
    for match in _RUN.finditer(compact):
        length = match.end() - match.start()
        phrase = match[1]
        if length >= 128 and len(set(phrase)) > 1 and any(c.isalnum() for c in phrase):
            return dict(phrase=phrase, repetitions=length // len(phrase), repeated_characters=length)
    return None


def record_loops(prepared):
    covered = {i['source_ids'][0] for i in prepared['issues'] if i['kind'] == 'ocr_phrase_loop'}
    for row in prepared['blocks']:
        if (row.get('omitted') or row['source_id'] in covered
                or row.get('role') not in {'body', 'heading', 'frontmatter', 'reference',
                                          'caption', 'toc', 'toc_entry', 'footnote', 'list'}):
            continue
        cue = phrase_loop(row['text'])
        if cue:
            _issue(prepared['issues'], 'ocr_phrase_loop', row['page'], [row], 'high',
                   'Extreme consecutive phrase repetition in OCR; inspect the corresponding original region.')
            prepared['issues'][-1]['loop_evidence'] = cue
    prepared['stats'].update(issues=len(prepared['issues']),
                             issue_kinds=dict(Counter(i['kind'] for i in prepared['issues'])),
                             issue_severity=dict(Counter(i['severity'] for i in prepared['issues'])))
    return prepared


def _connected_paper(page, box):
    """Find a contiguous photographic patch, including faint edges outside OCR.

    Work on a small grayscale preview only for nominated regions. A locally
    darker paper ground can connect the manuscript's separate OCR paragraphs.
    """
    import pymupdf
    scale = 480 / max(page.rect.width, page.rect.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
    gray = Image.frombytes('L', (pix.width, pix.height), pix.samples).filter(ImageFilter.GaussianBlur(1))
    w, h = gray.size
    # White point from the lighter tenth of the scan, allowing off-white paper.
    white_area = 0
    histogram = gray.histogram()
    for white in range(255, 0, -1):
        white_area += histogram[white]
        if white_area >= .1 * w * h:
            break
    ink = gray.point(lambda value: 255 if value < white - 15 else 0).filter(ImageFilter.MaxFilter(3))
    x0, y0, x1, y1 = (int(v * extent) for v, extent in zip(box, (w, h, w, h)))
    if x0 >= x1 or y0 >= y1:
        return None
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    # A binary scan loses the gray manuscript paper. Its closed outer border
    # still separates the disconnected writing inside it from the rest of the
    # printed page. Fill exactly the holes unreachable from outside the scan.
    padded = ImageOps.expand(ink, border=1, fill=0)
    ImageDraw.floodfill(padded, (0, 0), 127)
    enclosed = padded.crop((1, 1, w+1, h+1)).point(lambda value: 0 if value == 127 else 255)
    for mask in (enclosed, ink):
        pixels = mask.load()
        seeds = ((x, y) for y in range(y0, y1) for x in range(x0, x1) if pixels[x, y])
        seed = min(seeds, key=lambda p: (p[0] - cx)**2 + (p[1] - cy)**2, default=None)
        if seed is None:
            continue
        component = mask.copy()
        ImageDraw.floodfill(component, seed, 127)
        component = component.point(lambda value: 255 if value == 127 else 0)
        left, top, right, bottom = component.getbbox()
        if (right-left) * (bottom-top) > .86 * w * h:
            continue  # The page background itself joined the ink.
        border = 2  # Preserve antialiasing and the light outer edge of the print.
        bounds = [max(0, left-border)/w, max(0, top-border)/h,
                  min(w, right+border)/w, min(h, bottom+border)/h]
        if _inside(box, bounds):
            return bounds, ink, component
    return None


def _overlap(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _inside(box, outer):
    return outer[0] <= box[0] and outer[1] <= box[1] and box[2] <= outer[2] and box[3] <= outer[3]


def _paper_group(row, rows, page):
    box = _box(row)
    paper = _connected_paper(page, box)
    if paper is None:
        return None
    bounds, ink, component = paper
    members = []
    for other in rows:
        rect = _box(other)
        if not rect or not _overlap(rect, bounds):
            continue
        if (not _inside(rect, bounds) or other.get('omitted') or not other.get('text')
                or other.get('role') not in {'body', 'heading', 'frontmatter', 'reference'}):
            return None
        # Neighbors belong to the same patch only if its actual connected
        # pixels account for most of their ink, not merely their bounding box.
        crop = tuple(round(v*s) for v,s in zip(rect, ink.size * 2))
        dark = ink.crop(crop).histogram()[255]
        if not dark or component.crop(crop).histogram()[255] < .75 * dark:
            return None
        members.append(other)
    if not members or rows.index(members[-1]) - rows.index(members[0]) + 1 != len(members):
        return None
    left, top, right, bottom = component.getbbox()
    sheet_area = (right-left) * (bottom-top)
    if component.histogram()[255] < .75 * sheet_area:
        # Linked cursive strokes can span the entire lower OCR box without
        # establishing the paper's outer edge. A nearby aligned text block
        # may still be the top or bottom of the same manuscript.
        for other in rows:
            rect = _box(other)
            if other in members or not rect or other.get('omitted') or other['role'] == 'caption':
                continue
            width = bounds[2] - bounds[0]
            common_width = min(bounds[2], rect[2]) - max(bounds[0], rect[0])
            gap = max(rect[1] - bounds[3], bounds[1] - rect[3])
            if 0 <= gap <= .10 and common_width >= .55 * width:
                return None
    return bounds, members


def _following_caption(rows, last, bounds):
    pos = rows.index(last) + 1
    if pos == len(rows):
        return None
    row = rows[pos]
    box = _box(row)
    if not box or row.get('omitted') or not 0 <= box[1] - bounds[3] <= .07:
        return None
    if row['role'] == 'caption':
        return row['source_id']
    text = row['text'].strip()
    if (row['role'] in {'body', 'footnote'} and 0 < len(text) <= 48 and '\n' not in text
            and box[2] - box[0] <= .75 * (bounds[2] - bounds[0])
            and abs(box[0]+box[2]-bounds[0]-bounds[2]) <= .1 * (bounds[2]-bounds[0])):
        return row['source_id']
    return None


def facsimile_candidates(page, rows, loops):
    candidates = []
    covered = set()
    for row in rows:
        sid = row['source_id']
        if sid not in loops or sid in covered or not _box(row):
            continue
        group = _paper_group(row, rows, page)
        bounds, members = group or (_box(row), [row])
        ids = [member['source_id'] for member in members]
        item = dict(bbox=list(bounds), source_ids=ids, loop_source_id=sid,
                    caption_source_id=_following_caption(rows, members[-1], bounds) if group else None,
                    cue=loops[sid])
        if group is None:
            item['extent_uncertain'] = True
        candidates.append(item)
        covered.update(ids)
    return candidates
