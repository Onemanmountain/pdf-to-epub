"""Inherit only unambiguous paragraph continuity from the original MinerU draft."""
from __future__ import annotations

from collections import Counter, defaultdict
import copy
import re

from markdown_it import MarkdownIt

MIN_ANCHOR_CHARACTERS = 12
BLANK_LINE = re.compile(r'\r?\n[^\S\r\n]*\r?\n')
INDEX_ENTRY = re.compile(r'^.{1,160}?[）)]\s*[,，]\s*\d[^。！？!?\n]{0,120}$')


def _paragraph_spans(markdown):
    offsets = [0]
    for line in markdown.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    spans = []
    tokens = MarkdownIt().parse(markdown)
    for before, token in zip(tokens, tokens[1:]):
        if (before.type == 'paragraph_open' and before.level == 0
                and token.type == 'inline' and token.map
                and not any(child.type == 'hardbreak' for child in token.children or [])):
            spans.append((offsets[token.map[0]], offsets[token.map[1]]))
    return spans


def _index_pages(blocks):
    pages = defaultdict(list)
    for block in blocks:
        if block['role'] == 'body' and not block.get('omitted') and block['text'].strip():
            pages[block['page']].append(block)
    # Dense term/translation/page-number lists are evidence, not book-specific words.
    return {page for page, rows in pages.items()
            if sum(bool(INDEX_ENTRY.fullmatch(b['text'].strip())) for b in rows)
            >= max(4, len(rows) * .5)}


def _anchors(markdown, blocks):
    anchors, failures, ordered = {}, {}, []
    for block in blocks:
        sid, literal = block['source_id'], block['text'].strip()
        if block['role'] != 'body':
            continue
        if len(re.sub(r'\s', '', literal)) < MIN_ANCHOR_CHARACTERS:
            failures[sid] = 'source_anchor_too_short'
            continue
        start = markdown.find(literal)
        if start < 0:
            failures[sid] = 'source_anchor_missing'
        elif markdown.find(literal, start + 1) >= 0:
            failures[sid] = 'source_anchor_repeated'
        else:
            anchors[sid] = (start, start + len(literal))
            ordered.append(sid)
    for a, b in zip(ordered, ordered[1:]):
        if anchors[a][1] > anchors[b][0]:
            failures[a] = failures[b] = 'source_anchor_nonmonotonic'
    return anchors, failures


def _pair_anchors(markdown, left, right, anchors, failures, lower, upper):
    """A short source is located only immediately beside a unique long source."""
    a, b = left['source_id'], right['source_id']
    x, y = anchors.get(a), anchors.get(b)
    fa, fb = failures.get(a), failures.get(b)
    mode = 'unique_full_sources'
    if fa == 'source_anchor_too_short' and fb is None:
        end = y[0]
        while end > 0 and markdown[end - 1].isspace():
            end -= 1
        literal = left['text'].strip()
        x = (end - len(literal), end)
        if x[0] < 0 or markdown[x[0]:x[1]] != literal:
            return None, None, 'source_short_not_adjacent', mode
        fa, mode = None, 'unique_long_with_adjacent_full_short'
    elif fb == 'source_anchor_too_short' and fa is None:
        start = x[1]
        while start < len(markdown) and markdown[start].isspace():
            start += 1
        literal = right['text'].strip()
        y = (start, start + len(literal))
        if markdown[y[0]:y[1]] != literal:
            return None, None, 'source_short_not_adjacent', mode
        fb, mode = None, 'unique_long_with_adjacent_full_short'
    status = fa or fb
    if status is None and (x[0] < lower or y[1] > upper or x[1] > y[0]):
        status = 'source_anchor_nonmonotonic'
    return x, y, status, mode


def inherit(document, prepared, protected_join_sources=()):
    """Copy prepared state; exact same-paragraph anchors add whitespace-only joins.

    Matched note bodies can move to the note section; any other visible content
    is a barrier. Omitted furniture still appearing between Markdown anchors is
    also a barrier. Explicit human/review join decisions take precedence.
    """
    result = copy.deepcopy(prepared)
    blocks, markdown = result['blocks'], document.get('markdown', '')
    protected = set(protected_join_sources)
    visible = [b for b in blocks if not b.get('omitted') and b['text'].strip()
               and not (b['role'] == 'footnote' and b.get('footnote'))]
    anchors, failures = _anchors(markdown, visible)
    lower, upper, bound = [], [len(markdown)] * len(visible), 0
    for block in visible:
        lower.append(bound)
        if block['source_id'] in anchors and block['source_id'] not in failures:
            bound = max(bound, anchors[block['source_id']][1])
    bound = len(markdown)
    for i in range(len(visible) - 1, -1, -1):
        upper[i] = bound
        sid = visible[i]['source_id']
        if sid in anchors and sid not in failures:
            bound = min(bound, anchors[sid][0])
    paragraphs = _paragraph_spans(markdown)
    indexes, statuses, joined = _index_pages(blocks), {}, set()
    pairs, short_positions = {}, defaultdict(set)
    for i, (left, right) in enumerate(zip(visible, visible[1:])):
        if left['role'] == right['role'] == 'body' and right['page'] - left['page'] in (0, 1):
            pairs[i] = _pair_anchors(markdown, left, right, anchors, failures, lower[i], upper[i + 1])
            x, y, status, _ = pairs[i]
            if status is None:
                for block, span in ((left, x), (right, y)):
                    if failures.get(block['source_id']) == 'source_anchor_too_short':
                        short_positions[block['source_id']].add(span)
    ambiguous_short = {sid for sid, positions in short_positions.items() if len(positions) > 1}
    for i, (left, right) in enumerate(zip(visible, visible[1:])):
        a, b = left['source_id'], right['source_id']
        if (left['role'] != 'body' or right['role'] != 'body'
                or right['page'] - left['page'] not in (0, 1)):
            continue
        if b in protected:
            statuses[(a, b)] = 'explicit_join_decision'
            continue
        already_joined = bool(right.get('join_previous'))
        x, y, status, anchor_mode = pairs[i]
        if a in ambiguous_short or b in ambiguous_short:
            status = 'source_short_context_ambiguous'
        if (left['page'] in indexes or right['page'] in indexes) and all(
                INDEX_ENTRY.fullmatch(row['text'].strip()) for row in (left, right)):
            status = 'independent_index_entries'
        if status is None:
            gap = markdown[x[1]:y[0]]
            if x[1] > y[0]:
                status = 'source_anchor_nonmonotonic'
            elif gap.strip():
                status = 'source_markdown_intervening_content'
            elif BLANK_LINE.search(gap):
                status = 'source_markdown_break'
            elif not any(start <= x[0] and y[1] <= end for start, end in paragraphs):
                status = 'source_markdown_structural_boundary'
            else:
                status = 'source_markdown_continuation'
                right.update(join_previous=True, join_previous_source_id=a, join_separator=gap)
                joined.add((a, b))
                operation = 'inherit_source_separator' if already_joined else 'inherit_source_paragraph'
                result['operations'].append(dict(op=operation, source_ids=[a, b],
                    page=right['page'], markdown_spans=[list(x), list(y)], join_separator=gap,
                    anchor_mode=anchor_mode,
                    reason='exact complete source pair anchored uniquely in one ordinary source Markdown paragraph'))
        right['source_markdown_status'] = status
        statuses[(a, b)] = status
    remaining = []
    for issue in result['issues']:
        pair = tuple(issue.get('source_ids', ()))
        if issue['kind'] == 'paragraph_boundary':
            if pair in joined:
                continue
            issue['source_markdown_status'] = statuses.get(pair, 'source_structure_barrier')
        remaining.append(issue)
    result['issues'] = remaining
    result['stats'].update(paragraph_joins=sum(bool(b.get('join_previous')) for b in blocks),
        source_paragraph_joins=sum(op.get('op') == 'inherit_source_paragraph' for op in result['operations']),
        source_paragraph_separators=sum(op.get('op') == 'inherit_source_separator' for op in result['operations']),
        source_paragraph_statuses=dict(Counter(statuses.values())), operations=len(result['operations']),
        issues=len(remaining), issue_kinds=dict(Counter(i['kind'] for i in remaining)),
        issue_severity=dict(Counter(i['severity'] for i in remaining)))
    return result
