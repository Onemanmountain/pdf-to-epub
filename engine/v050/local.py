"""Local layout decisions over immutable MinerU source blocks.

There is no model client here. Source text is never rewritten: whitespace-only
display text, omissions, joins and unambiguous note pairs are explicit proposals.
Uncertain content remains visible and is reported for a budgeted review queue.
"""
from collections import Counter, defaultdict
import copy
import hashlib
import re
from statistics import median
import unicodedata


BODY_KINDS = {'text', 'paragraph', 'body', 'ref_text'}
TITLE_KINDS = {'doc_title', 'paragraph_title', 'title', 'heading'}
NOTE_KINDS = {'page_footnote', 'footnote'}
TOC_KINDS = {'index', 'toc', 'table_of_contents'}
FURNITURE_KINDS = {'header', 'footer', 'page_number'}
ASSET_KINDS = {'image', 'table', 'equation', 'interline_equation', 'display_formula'}
PROTECTED = re.compile(r'版权|著作权|ISBN|CIP|书号|出版社|出版发行|印刷|版次|印次|定价|责任编辑|版权所有', re.I)
CIRCLES = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'
MARK = '[' + CIRCLES + r'*]|\d{1,3}'
SUP = r'\$\^\{(?:' + MARK + r')\}\$|\^\{(?:' + MARK + r')\}|<sup>\s*(?:' + MARK + r')\s*</sup>'
REF_RE = re.compile(SUP + '|[' + CIRCLES + r']|(?<=[。！？!?；;”’"』」）)])\\?\*(?!\*)')
SINGLE_STAR_RE = re.compile(r'(?<!\*)\\?\*(?!\*)')
NOTE_RE = re.compile(r'^\s*(?:' + SUP + '|[' + CIRCLES + r'*]|[（(]\d{1,3}[)）]|\d{1,3}(?:[.、．]|(?=\s)))\s*')
PART_RE = re.compile(r'^第[一二三四五六七八九十百零〇两\d]+[编部卷]')
CHAPTER_RE = re.compile(r'^第[一二三四五六七八九十百零〇两\d]+章')
SECTION_RE = re.compile(r'^第[一二三四五六七八九十百零〇两\d]+节')
APPENDIX_RE = re.compile(r'^附录[一二三四五六七八九十百零〇两\d]*')
STRUCTURAL_LINE = re.compile(r'^\s*(?:#{1,6}\s|[-*+]\s|\d+[.)、]\s|>|\| |```|~~~|\[\^|!\[|\$\$|[' + CIRCLES + r'])')


def _compact(text):
    return re.sub(r'\s+', '', text)


def _title_key(text):
    # Comparison only: punctuation-width normalization never changes output glyphs.
    return _compact(unicodedata.normalize('NFKC', text))


def _box(block):
    box = block.get('bbox')
    if (not isinstance(box, (list, tuple)) or len(box) != 4
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in box)
            or not 0 <= box[0] < box[2] <= 1 or not 0 <= box[1] < box[3] <= 1):
        return None
    return box


def _issue(issues, kind, page, blocks, severity, reason):
    ids = list(dict.fromkeys(b['source_id'] for b in blocks))
    identity = '|'.join([kind, str(page)] + ids)
    key = hashlib.sha256(identity.encode('utf-8')).hexdigest()[:16]
    if not any(row['issue_id'] == key for row in issues):
        issues.append(dict(issue_id=key, kind=kind, page=page, source_ids=ids,
                           severity=severity, reason=reason))


def reflow_text(text):
    """Join physical lines within a block, preserving paragraph/markup boundaries."""
    if not isinstance(text, str):
        raise TypeError('source text must be a string')
    # Multiline code, formulae, HTML and Markdown tables require their own parser.
    if re.search(r'```|~~~|\$\$|<[^>]+>|^\s*\|', text, re.M) or ('\n' in text and '$' in text):
        return text
    lines = text.split('\n')
    output = []
    for line in lines:
        if (not output or not output[-1].strip() or not line.strip()
                or STRUCTURAL_LINE.match(line) or STRUCTURAL_LINE.match(output[-1])
                or line.startswith(('  ', '\t', '\u3000')) or output[-1].endswith('  ')):
            output.append(line)
            continue
        previous = output[-1].rstrip()
        following = line.lstrip()
        left, right = previous[-1], following[0]
        cjk_left = '\u3400' <= left <= '\u9fff' or left in '，。！？；：、）》」』”’'
        cjk_right = '\u3400' <= right <= '\u9fff' or right in '，。！？；：、）》」』“‘（《「『'
        separator = '' if cjk_left and cjk_right else ' '
        output[-1] = previous + separator + following
    result = '\n'.join(output)
    if _compact(result) != _compact(text):
        raise ValueError('local reflow changed source glyphs')
    return result


def _role(kind):
    if kind in TITLE_KINDS:
        return 'heading'
    if kind in NOTE_KINDS:
        return 'footnote'
    if kind in TOC_KINDS:
        return 'toc'
    if kind in FURNITURE_KINDS:
        return 'furniture_candidate'
    if kind in BODY_KINDS:
        return 'body' if kind != 'ref_text' else 'reference'
    if kind in ASSET_KINDS:
        return 'equation' if kind in {'interline_equation', 'display_formula'} else kind
    if kind in {'caption', 'image_caption', 'table_caption'}:
        return 'caption'
    if kind in {'list', 'list_item'}:
        return 'list'
    return 'unknown'


def _number(text):
    value = text.strip()
    if re.fullmatch(r'\d{1,5}', value):
        return ('decimal', int(value))
    if re.fullmatch(r'[IVXLCDM]{1,9}', value):
        digits = {'I': 1, 'V': 5, 'X': 10, 'L': 50, 'C': 100, 'D': 500, 'M': 1000}
        amount = sum(-digits[ch] if i + 1 < len(value) and digits[ch] < digits[value[i+1]] else digits[ch]
                     for i, ch in enumerate(value))
        return ('roman', amount)
    return None


def _edge(block):
    box = _box(block)
    if box is None or box[3] - box[1] > .075:
        return None
    if box[3] <= .17:
        return 'top'
    if box[1] >= .83:
        return 'bottom'
    return None


def _furniture(blocks, pages, operations, issues):
    groups = defaultdict(list)
    number_groups = defaultdict(list)
    content_pages = {p for p, rows in pages.items()
                     if sum(len(_compact(b['text'])) for b in rows
                            if b['role'] in {'body', 'reference', 'toc'}) >= 90}
    for block in blocks:
        text = _compact(block['text'])
        edge = _edge(block)
        # Sparse opening/copyright pages often carry publisher text in footer slots.
        if (block['page'] < 2 or block['page'] not in content_pages or not edge
                or not text or len(text) > 50 or PROTECTED.search(text)):
            continue
        if block['kind'] in {'header', 'footer'}:
            groups[(edge, text)].append(block)
        if block['kind'] == 'page_number' and _number(text):
            script, value = _number(text)
            number_groups[(edge, script, value - block['page'])].append(block)
    removable = {}
    known_titles = {_title_key(b['text']) for b in blocks if b['kind'] in TITLE_KINDS}
    known_titles.update(_toc_candidates(blocks))
    header_system_pages = {b['page'] for rows in groups.values() for b in rows}
    for (edge, _), rows in groups.items():
        repeated = len({b['page'] for b in rows})
        short_chapter = (repeated >= 2 and len(header_system_pages) >= 10
                         and _title_key(rows[0]['text']) in known_titles
                         and len({b['page'] % 2 for b in rows}) == 1)
        if repeated < 3 and not short_chapter:
            continue
        position = median(_box(b)[1] for b in rows)
        for block in rows:
            if abs(_box(block)[1] - position) <= .025:
                removable[block['source_id']] = ('parser furniture + repeated text on 3+ content pages + stable margin position'
                                                  if repeated >= 3 else 'parser header + exact known title + repeated facing-page margin pattern in established header system')
    for _, rows in number_groups.items():
        if len({b['page'] for b in rows}) >= 3:
            for block in rows:
                removable[block['source_id']] = 'parser page number + page-margin position + consistent printed/physical page offset on 3+ pages'
    # Some contents-page running heads are parsed as ordinary text. They may
    # inherit an established exact furniture pattern, never create one alone.
    for block in blocks:
        edge = _edge(block)
        rows = groups.get((edge, _compact(block['text'])), [])
        if (block['kind'] in BODY_KINDS and block['page'] >= 2 and block['page'] in content_pages
                and edge and len({b['page'] for b in rows}) >= 3
                and not PROTECTED.search(block['text'])
                and abs(_box(block)[1] - median(_box(b)[1] for b in rows)) <= .025):
            removable[block['source_id']] = 'exact established parser-header text + matching stable page margin + substantive page content'
    for block in blocks:
        reason = removable.get(block['source_id'])
        if reason:
            block.update(omitted=True, omission_reason=reason, role='running_furniture')
            operations.append(dict(op='omit_furniture', source_id=block['source_id'], page=block['page'],
                                   original=block['text'], reason=reason))
        elif (block['role'] == 'furniture_candidate' and block['page'] in content_pages
              and not PROTECTED.search(block['text'])):
            _issue(issues, 'uncertain_furniture', block['page'], [block], 'low',
                   'Parser furniture lacks corroborating repetition/number sequence; original retained.')


def _toc_candidates(blocks):
    titles = []
    for block in blocks:
        if block['kind'] not in TOC_KINDS:
            continue
        for line in block['text'].splitlines():
            title = re.sub(r'[\s.．…·⋯]*\d{1,5}\s*$', '', line).strip()
            if not title:
                continue
            titles.append(title)
    has_parts = any(PART_RE.match(title) for title in titles)
    keys = {}
    for title in titles:
        level = 1 if PART_RE.match(title) or APPENDIX_RE.match(title) else (2 if has_parts else 1)
        keys[_title_key(title)] = level
        # Author + title is common in essay anthologies, but both are retained.
        fields = title.split(maxsplit=1)
        if len(fields) == 2 and re.fullmatch(r'[\u3400-\u9fff]{2,6}', fields[0]):
            keys[_title_key(fields[1])] = level
        keys[_title_key(re.sub(r'^\d+[.．、]\s*', '', title))] = level
        if PART_RE.match(title):
            keys[_title_key(PART_RE.sub('', title).strip())] = 1
        if APPENDIX_RE.match(title):
            keys[_title_key(APPENDIX_RE.sub('', title).strip())] = 1
    return keys


def _headings(blocks, pages, operations, issues):
    toc_pages = {b['page'] for b in blocks if b['kind'] in TOC_KINDS}
    toc_keys = _toc_candidates(blocks)
    for page, rows in pages.items():
        matching = [b for b in rows if b['role'] == 'body' and _title_key(b['text']) in toc_keys]
        if len(matching) >= 2 and not any(b['role'] == 'body' and len(_compact(b['text'])) > 100 for b in rows):
            toc_pages.add(page)
            _issue(issues, 'contents_like_page', page, matching, 'low',
                   'Several contents titles on a sparse page; retain as contents-like text outside chapter navigation.')
    for block in blocks:
        if block['omitted']:
            continue
        text = block['text'].strip()
        box = _box(block)
        if (block['role'] == 'heading' and block['page'] <= 1 and box
                and box[3] - box[1] > 2 * (box[2] - box[0])):
            block['role'] = 'frontmatter'
            operations.append(dict(op='frontmatter_title', source_id=block['source_id'],
                                   reason='vertical title on opening cover/title page; retain text outside chapter navigation'))
            continue
        if block['page'] in toc_pages and block['role'] in {'heading', 'body'}:
            block['role'] = 'toc_entry'
            operations.append(dict(op='toc_entry', source_id=block['source_id'], reason='heading is on an explicit printed contents page'))
            continue
        if (block['role'] == 'heading' and toc_pages and block['page'] < min(toc_pages)
                and re.fullmatch(r'(?:此书|本书)?(?:谨)?献给', _compact(text))):
            block['role'] = 'frontmatter'
            operations.append(dict(op='dedication', source_id=block['source_id'],
                                   reason='dedication lead-in before the printed contents; retain in reading flow'))
            continue
        if block['role'] == 'heading' and (len(_compact(text)) > 100 or text.count('\n\n') > 0):
            _issue(issues, 'suspicious_heading', block['page'], [block], 'medium',
                   'Parser heading is unusually long; kept visible as body pending review.')
            block['role'] = 'body'
            continue
        possible_title = block['role'] == 'body' or (block['role'] == 'furniture_candidate'
                                                   and block['kind'] == 'header' and _edge(block) is None)
        if possible_title and len(_compact(text)) <= 70 and _title_key(text) in toc_keys:
            box = _box(block)
            if box and box[3] - box[1] < .12 and not re.search(r'[。；;]$', text):
                block['role'] = 'heading'
                issues[:] = [i for i in issues if not (i['kind'] == 'uncertain_furniture'
                             and i['source_ids'] == [block['source_id']])]
                operations.append(dict(op='discover_heading', source_id=block['source_id'],
                                       reason='exact printed contents title + short isolated parser block'))
    # A separated part/appendix label remains visible without creating two nav entries.
    for rows in pages.values():
        for label, title in zip(rows, rows[1:]):
            explicit_label = PART_RE.fullmatch(_compact(label['text'])) or APPENDIX_RE.fullmatch(_compact(label['text']))
            visible = [b for b in rows if not b['omitted'] and b['role'] not in {'furniture_candidate'} and b['text'].strip()]
            isolated_title = (title['role'] == 'body' and len(visible) == 2
                              and 0 < len(_compact(title['text'])) <= 60
                              and _box(label) and _box(title)
                              and 0 <= _box(title)[1] - _box(label)[3] < .15)
            if ((title['role'] == 'heading' or isolated_title)
                    and label['role'] in {'body', 'furniture_candidate'} and explicit_label):
                label['role'] = 'heading_prefix'
                title['role'] = 'heading'
                label['heading_source_id'] = title['source_id']
                title['heading_prefix_source_id'] = label['source_id']
                title['local_top_level'] = True
                operations.append(dict(op='heading_prefix', source_id=label['source_id'],
                                       heading_source_id=title['source_id'], reason='separate explicit part/appendix label preceding its heading'))
            box = _box(title)
            if (title['role'] == 'heading' and label['role'] == 'body' and box and box[1] >= .35
                    and label['text'].rstrip().endswith((':', '：')) and _title_key(title['text']) not in toc_keys):
                _issue(issues, 'embedded_heading', title['page'], [label, title], 'medium',
                       'Mid-page heading follows a quotation-introducing colon and has no exact contents match; chapter membership needs review.')
            if (title['role'] == 'heading' and _title_key(title['text']) not in toc_keys
                    and re.fullmatch(r'[“「『].+[？?][”」』]', title['text'].strip())
                    and any(b['role'] == 'body' and len(_compact(b['text'])) > 100 for b in rows)):
                _issue(issues, 'dialogue_heading', title['page'], [title], 'medium',
                       'Quoted question inside substantial prose may be dialogue rather than a section; retain pending visual review.')
    headings = [b for b in blocks if b['role'] == 'heading' and not b['omitted']]
    has_parts = any(PART_RE.match(b['text'].strip()) for b in headings)
    has_chapters = any(CHAPTER_RE.match(b['text'].strip()) for b in headings)
    raw_levels = sorted({b.get('level') for b in headings
                         if type(b.get('level')) is int and 1 <= b['level'] <= 6})
    compressed = {value: i + 1 for i, value in enumerate(raw_levels)}
    stack = []
    for block in headings:
        text = block['text'].strip()
        old = block.get('level')
        level = toc_keys.get(_title_key(text), compressed.get(old, 1))
        if (PART_RE.match(text) or APPENDIX_RE.match(text) or block.get('local_top_level')
                or _compact(text) in {'目录', '目次', '索引', '序言', '前言', '引言', '后记', '跋', '编者言', '原出版者的话'}):
            level = 1
        elif CHAPTER_RE.match(text):
            level = 2 if has_parts else 1
        elif SECTION_RE.match(text):
            level = 1 + int(has_parts) + int(has_chapters)
        elif has_parts and re.match(r'^\d+[.．、]\s*\S', text):
            level = 2
        raw = min(6, max(1, level))
        if text:
            while stack and stack[-1][0] >= raw:
                stack.pop()
            level = min(6, stack[-1][1] + 1) if stack else 1
            stack.append((raw, level))
        else:
            level = raw
        block['level'] = level
        if old != block['level']:
            operations.append(dict(op='heading_level', source_id=block['source_id'], old=old,
                                   level=block['level'], reason='local explicit ordinal/parser hierarchy without skipped levels'))
    # Discovery does not force an arbitrary tree onto a book with no headings.
    if not headings and any(b['role'] == 'body' and len(b['text']) > 100 for b in blocks):
        candidates = [b for b in blocks if b['role'] == 'body'][:1]
        _issue(issues, 'missing_headings', candidates[0]['page'], candidates, 'medium',
               'No chapter headings found in parser or explicit contents matches.')


def _normalize_heading_levels(blocks, operations, *, reason):
    """Ensure rendered headings form a contiguous forest starting at level 1."""
    stack = []
    for block in blocks:
        if block['role'] != 'heading' or block.get('omitted') or not block['text'].strip():
            continue
        old = block.get('level')
        raw = old if type(old) is int and 1 <= old <= 6 else 1
        while stack and stack[-1][0] >= raw:
            stack.pop()
        level = min(6, stack[-1][1] + 1) if stack else 1
        stack.append((raw, level))
        if old != level:
            block['level'] = level
            operations.append(dict(op='heading_level', source_id=block['source_id'], old=old,
                                   level=level, reason=reason))


def _marker(literal):
    stripped = re.sub(r'<[^>]+>|[\s$^{}（）().、．\\]', '', literal)
    return stripped


def _notes(pages, operations, issues):
    for page, rows in pages.items():
        notes = defaultdict(list)
        references = defaultdict(list)
        unknown = []
        for block in rows:
            if block['omitted']:
                continue
            if block['role'] == 'footnote':
                match = NOTE_RE.match(block['text'])
                if match and block['text'][match.end():].strip():
                    notes[_marker(match.group())].append((block, match))
                else:
                    unknown.append(block)
            elif block['role'] == 'body':
                for match in REF_RE.finditer(block['text']):
                    # A circled list item at the start of a line is not a noteref.
                    start = block['text'].rfind('\n', 0, match.start()) + 1
                    if match.group() in CIRCLES and not block['text'][start:match.start()].strip():
                        continue
                    references[_marker(match.group())].append((block, match))
        unresolved = list(unknown)
        has_notes = any(b['role'] == 'footnote' for b in rows)
        if '*' in notes:
            # Some printed noterefs follow a CJK word before punctuation. Demand
            # one literal single star across all body blocks, not merely one
            # regex match that could mistake an emphasis closing star for a note.
            stars = [(b, m) for b in rows if b['role'] == 'body' and not b['omitted']
                     for m in SINGLE_STAR_RE.finditer(b['text'])]
            if len(stars) > 1:
                references['*'] = stars
            elif len(stars) == 1 and not references.get('*'):
                source, match = stars[0]
                preceding = source['text'][match.start()-1:match.start()] if match.start() else ''
                in_code = any(m.start() <= match.start() < m.end()
                              for m in re.finditer(r'`+[^`]*`+', source['text']))
                if (preceding and ('\u3400' <= preceding <= '\u9fff' or preceding in '”’"』」）)]')
                        and not in_code):
                    references['*'] = stars
        for marker in sorted(set(notes) | set(references)):
            ns, rs = notes[marker], references[marker]
            if len(ns) == len(rs) == 1:
                note, prefix = ns[0]
                source, match = rs[0]
                identifier = 'n-' + hashlib.sha256(note['source_id'].encode()).hexdigest()[:12]
                reference = dict(start=match.start(), end=match.end(), literal=match.group(),
                                 note_id=identifier, note_source_id=note['source_id'])
                source.setdefault('note_ref_spans', []).append(reference)
                note['footnote'] = dict(note_id=identifier, marker=marker, marker_span=[0, prefix.end()],
                                        body_start=prefix.end(), reference_source_id=source['source_id'])
                operations.append(dict(op='footnote_pair', page=page, source_id=source['source_id'],
                                       note_source_id=note['source_id'], reference=copy.deepcopy(reference),
                                       body_start=prefix.end(), reason='unique matching explicit marker and note on same page'))
            else:
                unresolved.extend(b for b, _ in ns)
                # Bare circle lists without a page note are not enough to allege a missing note.
                unresolved.extend(b for b, m in rs if has_notes or m.group() not in CIRCLES)
        if unresolved:
            _issue(issues, 'footnote_pairing', page, unresolved, 'medium',
                   'Missing or repeated reference/note marker; ambiguous notes and references remain unchanged.')
        for block in rows:
            block.get('note_ref_spans', []).sort(key=lambda item: item['start'])


def _join_boundaries(blocks, pages, operations, issues):
    visible = [b for b in blocks if not b['omitted'] and b['text'].strip()
               and not (b['role'] == 'footnote' and b.get('footnote'))]
    for left, right in zip(visible, visible[1:]):
        if left['role'] != 'body' or right['role'] != 'body':
            continue
        gap = right['page'] - left['page']
        a, b = _box(left), _box(right)
        if gap not in (0, 1) or a is None or b is None:
            continue
        aligned = abs(a[0] - b[0]) <= .018 and abs(a[2] - b[2]) <= .06
        edge = gap == 1 and a[3] >= .68 and b[1] <= .28
        within = gap == 0 and -.005 <= b[1] - a[3] <= .035
        explicit = right.get('continues_prev') is True
        comma = (edge and left['text'].rstrip().endswith(('，', ','))
                 and len(_compact(left['text'])) >= 30 and len(_compact(right['text'])) >= 30)
        if aligned and ((explicit and (edge or within)) or comma):
            right['join_previous'] = True
            right['join_previous_source_id'] = left['source_id']
            operations.append(dict(op='join_paragraph', source_ids=[left['source_id'], right['source_id']],
                                   page=right['page'], reason='parser continuation and aligned layout' if explicit
                                   else 'page-edge comma continuation, aligned margins and substantial body on both sides'))
        elif edge and not re.search(r'[。！？!?；;：:][”’"』」）)]?$', left['text'].rstrip()):
            _issue(issues, 'paragraph_boundary', right['page'], [left, right], 'low',
                   'Potential continuation lacks sufficient local evidence; paragraph break retained.')
    for page, rows in pages.items():
        body = [b for b in rows if b['role'] == 'body' and not b['omitted']]
        next_body = [b for b in pages.get(page + 1, []) if b['role'] == 'body' and not b['omitted']]
        if not body or not next_body:
            continue
        unpaired = [b for b in rows if b['role'] == 'footnote' and not b.get('footnote')
                    and b['order'] > body[-1]['order']]
        if unpaired:
            _issue(issues, 'paragraph_boundary', page + 1, [body[-1]] + unpaired + [next_body[0]], 'low',
                   'Unpaired footnote stays in the reading flow and blocks a cross-page body join.')


def _anomalies(document, blocks, pages, issues):
    known = BODY_KINDS | TITLE_KINDS | NOTE_KINDS | TOC_KINDS | FURNITURE_KINDS | ASSET_KINDS | {'caption', 'image_caption', 'table_caption', 'list', 'list_item'}
    for block in blocks:
        if block['omitted']:
            continue
        if block['kind'] not in known:
            _issue(issues, 'unknown_structure', block['page'], [block], 'medium', 'Unknown parser structure retained verbatim.')
        if _box(block) is None:
            _issue(issues, 'invalid_geometry', block['page'], [block], 'medium', 'Missing/invalid normalized source rectangle; local layout inference disabled.')
        text = block['text']
        if '\ufffd' in text or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', text):
            _issue(issues, 'damaged_text', block['page'], [block], 'high', 'Replacement or control characters in parser text.')
        if block['role'] == 'body' and re.search(r'(?:□|�){2,}|(\S)\1{7,}', text):
            _issue(issues, 'suspicious_text', block['page'], [block], 'medium', 'Repeated missing-glyph/repetition pattern; original retained.')
        if block['role'] == 'body' and not text.strip():
            _issue(issues, 'empty_text_block', block['page'], [block], 'high', 'Parser emitted an empty body block.')
    count = document.get('page_count', max(pages, default=-1) + 1)
    for page in range(count):
        rows = pages.get(page, [])
        if not rows:
            _issue(issues, 'unparsed_page', page, [], 'medium',
                   'Physical page has no parser blocks; may be blank or omitted content and needs page inspection.')
        bodies = [b for b in rows if b['role'] == 'body' and not b['omitted'] and _box(b)]
        for i, left in enumerate(bodies):
            a = _box(left)
            for right in bodies[i+1:]:
                b = _box(right)
                overlap_y = min(a[3], b[3]) - max(a[1], b[1])
                if overlap_y > .08 and (a[2] < b[0] or b[2] < a[0]):
                    _issue(issues, 'column_order', page, [left, right], 'medium',
                           'Side-by-side body columns need reading-order confirmation; parser order retained.')
                    break


def prepare(document, structure_overrides=None):
    """Return derived blocks and auditable local decisions; never mutate input."""
    blocks = copy.deepcopy(document['blocks'])
    if len({b['source_id'] for b in blocks}) != len(blocks):
        raise ValueError('duplicate source identities')
    blocks.sort(key=lambda b: (b['page'], b['order']))
    pages = defaultdict(list)
    operations, issues = [], []
    for block in blocks:
        if not isinstance(block.get('text'), str):
            raise TypeError('source text must be a string')
        block.update(role=_role(block['kind']), join_previous=False, omitted=False)
        block.setdefault('level', None)
        block['display_text'] = reflow_text(block['text']) if block['role'] == 'body' else block['text']
        if block['display_text'] != block['text']:
            operations.append(dict(op='reflow_lines', source_id=block['source_id'],
                                   original=block['text'], display_text=block['display_text'], reason='whitespace-only within-block line reflow'))
        pages[block['page']].append(block)
    _furniture(blocks, pages, operations, issues)
    _headings(blocks, pages, operations, issues)
    # Reviewed roles must precede note/continuation derivation. Replaying them
    # afterwards would leave stale note links and body joins on new headings.
    overrides = structure_overrides or {}
    if set(overrides) - {b['source_id'] for b in blocks}:
        raise ValueError('reviewed structure names an unknown source')
    for block in blocks:
        change = overrides.get(block['source_id'], {})
        block.update({k: v for k, v in change.items() if k != 'join_previous'})
        if block['role'] != 'body':
            block['display_text'] = block['text']
        elif 'role' in change:
            block['display_text'] = reflow_text(block['text'])
    if overrides:
        _normalize_heading_levels(
            blocks, operations,
            reason='preserve contiguous heading hierarchy after structure overrides',
        )
    _notes(pages, operations, issues)
    _join_boundaries(blocks, pages, operations, issues)
    for block in blocks:
        change = overrides.get(block['source_id'], {})
        if 'join_previous' in change:
            block['join_previous'] = change['join_previous']
            if not change['join_previous']:
                block.pop('join_previous_source_id', None)
    _anomalies(document, blocks, pages, issues)
    issues.sort(key=lambda row: (row['page'], row['kind'], row['issue_id']))
    stats = dict(blocks=len(blocks), pages=document.get('page_count', len(pages)),
                 headings=sum(b['role'] == 'heading' for b in blocks),
                 omitted_furniture=sum(b['omitted'] for b in blocks),
                 paragraph_joins=sum(b['join_previous'] for b in blocks),
                 footnote_pairs=sum('footnote' in b for b in blocks),
                 operations=len(operations), issues=len(issues),
                 issue_kinds=dict(Counter(i['kind'] for i in issues)),
                 issue_severity=dict(Counter(i['severity'] for i in issues)), model_calls=0)
    return dict(blocks=blocks, issues=issues, operations=operations, stats=stats)
