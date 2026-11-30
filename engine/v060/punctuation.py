"""Chinese punctuation as a final Markdown projection, never a source edit."""
from bisect import bisect_right
import copy
import re

from markdown_it import MarkdownIt
from markdown_it.rules_inline.state_inline import StateInline

from engine.v050.document import digest
from engine.v050.paragraphs import _index_pages

_HAN = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]')
_PUNCTUATION = dict(zip(',:;!?', '，：；！？'))
_PARSER = MarkdownIt()
_BLANK_LINE = re.compile(r'\r?\n[^\S\r\n]*\r?\n')
_ESCAPED = re.compile(r'\\([!"#$%&\'()*+,\-./:;<=>?@\[\]\\^_`{|}~])')
_INLINE = re.compile(
    r'(?P<literal><!--[\s\S]*?(?:-->|\Z)|</?[A-Za-z](?:[^<>\'"\n]|"[^"\n]*"|\'[^\'\n]*\')*>'
    r'|<[^<>\s]+@[^<>\s]+>|&(?:#[xX][0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]+);'
    r'|\{#src-[^{}\s]+\}|\[\^[^\]\n]+\]'
    r'|(?i:https?://|www\.)[^\s<>`\u3000-\u303f\uff01-\uff65]+|\\\([^\n]*?\\\)|\\\[[\s\S]*?\\\])'
    r'|(?P<code>`+)|(?P<math>\${1,2})(?!\$)|(?P<link>!?\[)'
)


def _protected(text):
    """Mark Markdown syntax independently of which ledger rows contain it."""
    mask = bytearray(len(text))
    line_ends = [0, *(m.end() for m in re.finditer('\n', text)), len(text)]
    env = {}
    tokens = _PARSER.parse(text, env)
    for token in tokens:
        if token.type in {'fence', 'code_block', 'html_block'} and token.map:
            lo, hi = (line_ends[i] for i in token.map)
            mask[lo:hi] = b'\1' * (hi-lo)
    for ref in env.get('references', {}).values():
        if 'map' in ref:
            lo, hi = (line_ends[i] for i in ref['map'])
            mask[lo:hi] = b'\1' * (hi-lo)

    state = StateInline(text, _PARSER, env, [])
    pos = 0
    while match := _INLINE.search(text, pos):
        start, end = match.span()
        pos = end
        if mask[start]:
            continue
        if match.lastgroup in {'code', 'math'}:
            delimiter = match[0]
            limit = len(text) if delimiter == '$$' else (
                text.find('\n', end) if delimiter == '$' else len(text))
            if limit < 0:
                limit = len(text)
            char = re.escape(delimiter[0])
            closing = re.compile(rf'(?<!{char})(?<!\\){re.escape(delimiter)}(?!{char})').search(text, end, limit)
            if not closing or 1 in mask[end:closing.end()] or _BLANK_LINE.search(text, end, closing.start()):
                continue
            end = closing.end()
        elif match.lastgroup == 'link':
            opening = end-1
            # markdown-it handles nested labels, balanced destinations and titles.
            from markdown_it.rules_inline import image, link
            state.pos = start
            if (image if match[0].startswith('!') else link)(state, True):
                end = state.pos
            else:
                # An unresolved [label][id] may be defined outside this slice.
                label = _PARSER.helpers.parseLinkLabel(state, opening)
                if label < 0 or not text.startswith('[', label+1):
                    continue
                close = _PARSER.helpers.parseLinkLabel(state, label+1)
                if close < 0:
                    continue
                end = close+1
        mask[start:end] = b'\1' * (end-start)
        pos = end
    return mask


def _han(char):
    return bool(_HAN.fullmatch(char))


def _edits(text, protected):
    result = []

    def char(i):
        return text[i] if 0 <= i < len(text) and not protected[i] else ''

    def add(i, value):
        lo, hi = i, i+1
        # Remove only single spaces in a Han / punctuation / Han context.
        left = i-1-int(char(i-1) == ' ')
        right = i+1+int(char(i+1) == ' ')
        if _han(char(left)) and _han(char(right)):
            lo, hi = left+1, right
        result.append(dict(start=lo, end=hi, original=text[lo:hi], replacement=value))

    begin = 0
    paragraphs = list(_BLANK_LINE.finditer(text))
    for end, next_begin in [(m.start(), m.end()) for m in paragraphs] + [(len(text), len(text))]:
        letters = [text[i] for i in range(begin, end) if not protected[i] and text[i].isalpha()]
        if not letters or sum(map(_han, letters))*4 < len(letters):
            begin = next_begin
            continue
        opening, depth = None, 0
        for i in range(begin, end):
            c = char(i)
            if (c in _PUNCTUATION and not (c == '!' and text.startswith('![', i))
                    and (_han(char(i-1)) or c == ',' and _han(char(i+1)))):
                add(i, _PUNCTUATION[c])
            elif c == '(':
                opening = i if depth == 0 and not text.startswith('](', i-1) else None
                depth += 1
            elif c == ')' and depth:
                depth -= 1
                if depth == 0 and opening is not None:
                    inner = slice(opening+1, i)
                    if ('\n' not in text[inner] and not any(protected[inner]) and _HAN.search(text[inner])):
                        add(opening, '（')
                        add(i, '）')
                    opening = None
        begin = next_begin
    return sorted(result, key=lambda edit: edit['start'])


def _project(text, changes):
    chunks, pos = [], 0
    for edit in changes:
        chunks.extend((text[pos:edit['start']], edit['replacement']))
        pos = edit['end']
    return ''.join(chunks) + text[pos:]


def normalize_chinese_punctuation(text: str) -> tuple[str, list[dict]]:
    """Return normalized text and exact edits at original character offsets."""
    mask = _protected(text)
    for match in _ESCAPED.finditer(text):
        mask[match.start():match.end()] = b'\1\1'
    changes = _edits(text, mask)
    return _project(text, changes), changes


def apply_punctuation_to_markdown(markdown: str, ledger: dict, prepared: dict) -> tuple[str, dict, dict]:
    """Run after source layout projection. Return Markdown, copied ledger and counts.

    Layout source offsets and note anchors remain in their original coordinate
    systems. Only final rendered ranges are rebased, including nested ledger
    rows (e.g. heading prefixes and figure captions).
    """
    ledger = copy.deepcopy(ledger)
    if ledger.get('markdown_sha256', digest(markdown)) != digest(markdown):
        raise ValueError('punctuation Markdown hash does not match the input ledger')
    blocks = prepared['blocks']
    indexes = _index_pages(blocks)
    by_id = {b['source_id']: b for b in blocks}
    mask = _protected(markdown)
    ranges, changes, changed_rows = [], [], 0
    for row in ledger['blocks']:
        if 'span' not in row:
            continue
        a, b = row['span']
        if not 0 <= a <= b <= len(markdown) or digest(markdown[a:b]) != row['rendered_sha256']:
            raise ValueError('punctuation source projection span/hash mismatch')
        source = by_id[row['source_id']]
        if (row.get('disposition') == 'rendered' and row['role'] in {'body', 'heading'}
                and source['page'] not in indexes and source['role'] != 'reference'):
            ranges.append((a, b, row))
        else:
            mask[a:b] = b'\1' * (b-a)
    end = 0
    for a, b, row in sorted(ranges, key=lambda r: r[:2]):
        if a < end:
            raise ValueError('punctuation editable source ranges overlap')
        end = b
        raw = markdown[a:b]
        # The literal serializer escapes colons. Analyze the unescaped view
        # for syntax (including literal URLs/code), but keep all other escapes.
        chars, offsets, locked = [], [], bytearray()
        pos = 0
        for match in _ESCAPED.finditer(raw):
            while pos < match.start():
                offsets.append(pos); chars.append(raw[pos]); locked.append(mask[a+pos]); pos += 1
            offsets.append(pos); chars.append(match[1])
            locked.append(int(match[1] != ':' or any(mask[a+pos:a+match.end()])))
            pos = match.end()
        while pos < len(raw):
            offsets.append(pos); chars.append(raw[pos]); locked.append(mask[a+pos]); pos += 1
        offsets.append(len(raw))
        text = ''.join(chars)
        for i, protected in enumerate(_protected(text)):
            locked[i] |= protected
        edits = _edits(text, locked)
        if not edits:
            continue
        changed_rows += 1
        row['rendered_before_punctuation_sha256'] = row['rendered_sha256']
        row['punctuation_changes'] = []
        for edit in edits:
            lo, hi = offsets[edit['start']], offsets[edit['end']]
            record = dict(start=lo, end=hi, original=raw[lo:hi], replacement=edit['replacement'])
            row['punctuation_changes'].append(record)
            changes.append(dict(record, start=a+lo, end=a+hi))

    rendered = _project(markdown, changes)
    ends, deltas = [], [0]
    for edit in changes:
        ends.append(edit['end'])
        deltas.append(deltas[-1]+len(edit['replacement'])-edit['end']+edit['start'])
    for row in ledger['blocks']:
        if 'span' in row:
            a, b = row['span']
            a += deltas[bisect_right(ends, a)]
            b += deltas[bisect_right(ends, b)]
            row.update(span=[a, b], rendered_sha256=digest(rendered[a:b]))
    stats = dict(punctuation_changes=len(changes), punctuation_changed_blocks=changed_rows)
    ledger.update(markdown_sha256=digest(rendered), **stats)
    return rendered, ledger, stats
