"""Individually selectable structural experiments; source characters stay intact."""
from collections import Counter, defaultdict
import re
from statistics import median

from engine.v050.document import canonical, digest
from engine.v050.local import prepare as base_prepare, _box, _compact, _edge, _issue, PROTECTED
from engine.v050.paragraphs import INDEX_ENTRY, _index_pages, inherit

PASSES = ("ordinal_headings", "sparse_furniture", "printed_toc")
ORDINAL = re.compile(r"^(其|第)[一二三四五六七八九十]{1,3}$")
BARE_ZH = re.compile(r"[一二三四五六七八九十]{1,2}")
BARE_NUM = re.compile(r"[1-9]\d?", re.ASCII)
TOC_ROW = re.compile(r"^(.{2,100}?)\s+[.．…·⋯\s]*([0-9]{1,5})\s*$")
TERMINAL = re.compile(r'[。！？!?；;：:][”’"』」）)]?$')
SUBSTANTIVE_ROLES = {"body", "reference", "toc", "toc_entry", "image", "heading"}


def _substantive(rows, block):
    return [b for b in rows if not b["omitted"] and b["role"] in SUBSTANTIVE_ROLES
            and b["source_id"] != block["source_id"] and (b["role"] == "image" or b["text"].strip())]


def normalize_passes(values):
    if isinstance(values, str):
        values = [] if values == "none" else values.split(",")
    if len(values) != len(set(values)) or set(values) - set(PASSES):
        raise ValueError("unknown or duplicate local pass")
    return tuple(name for name in PASSES if name in values)


def _event(name, block, evidence, changes):
    return dict(op="v060_" + name, origin="automatic_local", source_id=block["source_id"],
                page=block["page"], evidence=evidence, changes=changes)


def _ordinal_family(text):
    if match := ORDINAL.fullmatch(_compact(text)):
        return match[1]
    if BARE_ZH.fullmatch(text.strip()):
        return 'bare_zh'
    if BARE_NUM.fullmatch(text.strip()):
        return 'bare_num'
    return None


def _centered_ordinal(block, box, *, bare):
    if box is None or _edge(block) or abs((box[0] + box[2]) / 2 - .5) > .14 or box[2] - box[0] > .30:
        return False
    height = round(box[3] - box[1], 6)
    if not bare:
        return 0 < height <= .065
    minimum = .002 if block['text'].strip() in {'一', '二'} else .008
    return (minimum <= height <= .065 and not block.get('join_previous') and not block.get('continues_prev')
            and block.get('relation', {}).get('kind', 'independent') == 'independent')


def ordinal_headings(document, baseline):
    blocks = baseline["blocks"]
    seeds = [b for b in blocks if b["role"] == "heading" and not b['omitted'] and b.get('level')]
    # A family is local to its surrounding parent chapter, never book-wide.
    def parent(block, level):
        previous = [b for b in blocks if (b["page"], b["order"]) < (block["page"], block["order"])
                    and b["role"] == "heading" and not b["omitted"]
                    and (b.get("level") or 1) < level]
        return previous[-1]["source_id"] if previous else None
    families = defaultdict(list)
    for seed in seeds:
        family, level = _ordinal_family(seed['text']), seed['level']
        if family:
            families[family, level, parent(seed, level)].append(seed)
    changes, events = {}, []
    for block in blocks:
        if block["role"] != "body" or block["omitted"]:
            continue
        family, box = _ordinal_family(block['text']), _box(block)
        bare = family in {'bare_zh', 'bare_num'}
        if family is None or box is None or not _centered_ordinal(block, box, bare=bare):
            continue
        supported = []
        for (peer_family, level, chapter), peers in families.items():
            if chapter is None or peer_family != family or parent(block, level) != chapter:
                continue
            if bare:
                peers = [b for b in peers if b['text'].strip() != block['text'].strip()]
                required = 1 if block.get('origin') == 'runtime_model' else 2
                if len({b['text'].strip() for b in peers}) < required:
                    continue
                reason = 'Independent centered numeral with established same-family sibling headings.'
            else:
                geometries = [b for peer in peers if (b := _box(peer)) is not None]
                if len({b['text'].strip() for b in peers}) < 2 or len(geometries) < 2:
                    continue
                height = median(b[3] - b[1] for b in geometries)
                if not .65 * height <= box[3] - box[1] <= 1.5 * height:
                    continue
                reason = 'two distinct parser/local sibling titles and isolated centered block of matching height'
            evidence = dict(peer_source_ids=[b['source_id'] for b in peers], parent_source_id=chapter, reason=reason)
            if bare:
                evidence['family'] = family
            supported.append((level, evidence))
            if not bare:
                break
        if len(supported) == 1:
            level, evidence = supported[0]
            change = dict(role='heading', level=level)
            changes[block['source_id']] = change
            events.append(_event('ordinal_headings', block, evidence, change))
    return changes, events


def sparse_furniture(document, baseline):
    blocks = baseline["blocks"]
    groups, folios, marginal_numbers, by_page = (defaultdict(list) for _ in range(4))
    for block in blocks:
        by_page[block["page"]].append(block)
        if (block["kind"] == "page_number" and _edge(block)
                and re.fullmatch(r"\d{1,5}", block["text"].strip())):
            marginal_numbers[block["page"]].append(block)
            if block["omitted"]:
                folios[(_edge(block), int(block["text"]) - block["page"])].append(block)
        if not block["omitted"] or not _box(block):
            continue
        if block["kind"] in {"header", "footer"}:
            groups[(_edge(block), _compact(block["text"]))].append(block)
    changes, events = {}, []
    for block in blocks:
        page, box, edge, text = block["page"], _box(block), _edge(block), _compact(block["text"])
        body = _substantive(by_page[page], block)
        if (block["role"] not in {"body", "furniture_candidate"}
                or block["omitted"] or not box or not edge or not text or len(text) > 50
                or PROTECTED.search(text) or not body
                or sum(len(_compact(b["text"])) for b in body if b["role"] != "image") >= 90):
            continue
        illustrated = any(b["role"] == "image" for b in body)
        if page < 2 and not (illustrated and block["kind"] == "page_number"):
            continue
        peers, reason = [], None
        candidates = groups.get((edge, text), [])
        if (block["kind"] in {"header", "footer", "text", "paragraph", "body"}
                and len({b["page"] for b in candidates}) >= 2
                and abs(box[1] - median(_box(b)[1] for b in candidates)) <= .025):
            peers, reason = candidates, "exact established furniture text and stable margin on a sparse content page"
        elif block["kind"] == "page_number":
            # A caption or a printed multi-number list is not a folio.
            literal = block["text"].strip()
            digits = re.sub(r"[()（）]", "", literal)
            # Keep the legacy parser-folio shape rule on text pages, but
            # require its digit skeleton to agree with the established offset.
            if re.fullmatch(r"[\d()（）]{1,8}", literal) and re.fullmatch(r"\d{1,5}", digits):
                offset = int(digits) - page
                candidates = folios.get((edge, offset), [])
                center, top = (box[0] + box[2]) / 2, box[1]

                def close(rows):
                    boxes = [p for b in rows if (p := _box(b)) is not None]
                    return (boxes and abs(top - median(p[1] for p in boxes)) <= .025
                            and abs(center - median((p[0] + p[2]) / 2 for p in boxes)) <= .06)

                same_side = [b for b in candidates if b["page"] % 2 == page % 2]
                if (len({b["page"] for b in candidates}) >= 3 and close(same_side)
                        and (not illustrated or literal.isdecimal())):
                    peers, reason = candidates, "parser folio and established parity-specific margin and offset"
                elif illustrated and literal.isdecimal():
                    centers = [(p[0] + p[2]) / 2 for b in candidates if (p := _box(b)) is not None]
                    adjacent = [b for p in (page-1, page+1) if len(marginal_numbers[p]) == 1
                                for b in marginal_numbers[p] if _edge(b) == edge and int(b['text']) - p == offset
                                and (b['omitted'] or close([b]))]
                    competing = any(b["kind"] == "page_number" and _edge(b) and b is not block for b in by_page[page])
                    if (not competing and len({b["page"] for b in candidates}) >= 3 and close(candidates)
                            and max(centers)-min(centers) <= .06):
                        peers, reason = candidates, "illustrated page in an established single-position folio sequence"
                    elif not competing and adjacent:
                        peers, reason = adjacent, "isolated marginal numeral on illustrated page continues an adjacent printed folio"
        if reason:
            change = dict(role="running_furniture", omitted=True, omission_reason=reason)
            changes[block["source_id"]] = change
            events.append(_event("sparse_furniture", block,
                dict(peer_source_ids=[b["source_id"] for b in peers], reason=reason), change))
    return changes, events


def resolve_high_confidence_boundaries(prepared, inventory):
    """Resolve only unobstructed adjacent body pairs, in the derived plan."""
    from .printed_layout import boundary_evidence

    issues = prepared['issues']
    if not any(i['kind'] == 'paragraph_boundary' and len(i['source_ids']) == 2 for i in issues):
        return
    blocks = prepared['blocks']
    indexes = _index_pages(blocks)
    visible = [b for b in blocks if not b.get('omitted') and (b['text'].strip() or b['role'] == 'image')]
    adjacent = {(a['source_id'], b['source_id']): (a, b) for a, b in zip(visible, visible[1:])}
    folios = {f['source_id'] for f in inventory.get('embedded_folios', [])}
    kept = []
    for issue in issues:
        pair = adjacent.get(tuple(issue['source_ids'])) if issue['kind'] == 'paragraph_boundary' else None
        if not pair:
            kept.append(issue)
            continue
        left, right = pair
        if (left['role'] != 'body' or right['role'] != 'body' or right['page'] != left['page']+1
                or right.get('source_markdown_status') == 'explicit_join_decision'
                or any(b.get('footnote') for b in pair)):
            kept.append(issue)
            continue
        relation = None
        evidence = issue.get('printed_boundary', {})
        li, ri = left['text'].strip().splitlines()[-1], right['text'].strip().splitlines()[0]
        possible_folio = (any(b['source_id'] in folios for b in pair) or evidence.get('printed_folio')
                          or bool(re.search(r'\n[ \t]*\d{1,5}[ \t]*\Z', left['text'].rstrip())))
        if not possible_folio:
            if left['page'] in indexes or right['page'] in indexes:
                # Numeric-only lines and unfinished ranges/lists stay in the queue.
                numbered_entry = INDEX_ENTRY.fullmatch(ri) or re.fullmatch(
                    r'[^\W\d_][^\n。！？!?]{0,100}?(?:\s+|[，,：:]\s*)\d+(?:\s*[,，、—–-]\s*\d+)*', ri)
                confirmed_index_pages = {left['page'], right['page']} & indexes
                if (re.search(r'\d\Z', li) and re.match(r'[^\W\d_]', ri) and numbered_entry
                        and (len(confirmed_index_pages) == 2 or INDEX_ENTRY.fullmatch(ri)
                             and INDEX_ENTRY.fullmatch(li))):
                    relation, evidence = 'separate', dict(index_pages=sorted(confirmed_index_pages))
            else:
                a, b = evidence.get('previous'), evidence.get('following')
                relation = boundary_evidence(left, right, a, b)
                if (relation is None and a and b and left['text'].rstrip().endswith((',', '，'))
                        and min(a['reference_lines'], b['reference_lines']) >= 3
                        and a['last_shortfall'] >= 8 and 1.7 <= b['first_indent'] <= 2.8
                        and b['indented_starts'] >= 2
                        and abs((a['margin_right']-a['margin_left'])-(b['margin_right']-b['margin_left'])) <= .03
                        and abs(a['glyph_height']/max(1, b['glyph_height']) - 1) <= .1):
                    # Strong printed indentation and a line shorter by eight
                    # glyphs can mark a new paragraph even after a comma.
                    relation = 'separate'
        if relation:
            right['join_previous'] = relation == 'join'
            right.pop('join_separator', None)
            if relation == 'join':
                right['join_previous_source_id'] = left['source_id']
            else:
                right.pop('join_previous_source_id', None)
            operation = dict(op='v060_high_confidence_boundary', origin='automatic_local',
                             page=right['page'], issue_id=issue['issue_id'], source_ids=issue['source_ids'],
                             relation=relation, evidence=evidence)
            prepared['operations'].append(operation)
            right['automatic_boundary'] = dict(operation, source_hashes=[digest(b['text']) for b in pair])
        else:
            kept.append(issue)
    prepared['issues'] = kept


def _restore_automatic_boundaries(document, prepared, protected):
    """Carry raster decisions through runtime recomputation only if still valid."""
    saved = document.get('automatic_boundaries', {})
    if not saved:
        return
    visible = [b for b in prepared['blocks'] if not b['omitted'] and (b['text'].strip() or b['role'] == 'image')]
    restored = set()
    for left, right in zip(visible, visible[1:]):
        sid = right['source_id']
        witness = saved.get(sid)
        pair = [left['source_id'], sid]
        if (not witness or sid in protected or left['role'] != 'body' or right['role'] != 'body'
                or witness['source_ids'] != pair or witness['source_hashes'] != [digest(left['text']), digest(right['text'])]):
            continue
        right.pop('join_separator', None)
        if witness['relation'] == 'join':
            right.update(join_previous=True, join_previous_source_id=pair[0])
        else:
            right['join_previous'] = False
            right.pop('join_previous_source_id', None)
        right['automatic_boundary'] = witness
        prepared['operations'].append({k: v for k, v in witness.items() if k != 'source_hashes'})
        restored.add(tuple(pair))
    prepared['issues'] = [i for i in prepared['issues'] if not (i['kind'] == 'paragraph_boundary' and tuple(i['source_ids']) in restored)]


def _sparse_furniture_issues(prepared):
    """Discover unresolved parser furniture independently of removal evidence."""
    by_page = defaultdict(list)
    for block in prepared["blocks"]:
        by_page[block["page"]].append(block)
    for block in prepared["blocks"]:
        text, page = _compact(block["text"]), block["page"]
        if (block["omitted"] or block["role"] != "furniture_candidate"
                or block["kind"] not in {"header", "footer", "page_number"}
                or page < 2 or not _edge(block) or not text or len(text) > 50 or PROTECTED.search(text)):
            continue
        body = _substantive(by_page[page], block)
        chars = sum(len(_compact(b["text"])) for b in body if b["role"] != "image")
        if not body or chars >= 90:
            continue
        existing = {i["issue_id"] for i in prepared["issues"]}
        _issue(prepared["issues"], "uncertain_furniture", page, [block], "low",
               "Sparse content page retains parser furniture without sufficient removal evidence; original retained.")
        for issue in prepared["issues"]:
            if issue["issue_id"] not in existing:
                issue.update(origin="automatic_local", origin_pass="sparse_furniture",
                             evidence=dict(substantive_characters=chars,
                                           reason="candidate discovery does not authorize omission"))


def printed_toc(document, baseline):
    by_page = defaultdict(list)
    for block in baseline["blocks"]:
        by_page[block["page"]].append(block)
    changes, events = {}, []
    for page, rows in by_page.items():
        labels = [b for b in rows if not b["omitted"] and _compact(b["text"]) in {"目录", "目次"}
                  and not (b["role"] == "furniture_candidate" and _edge(b))]
        entries = []
        for block in rows:
            if block["omitted"] or block["role"] not in {"body", "toc", "toc_entry"}:
                continue
            lines = [line.strip() for line in block["text"].splitlines() if line.strip()]
            if len(lines) >= 4 and all(TOC_ROW.fullmatch(line) for line in lines):
                entries.append(block)
        if labels and entries:
            for block in labels + entries:
                if block["role"] == "toc_entry":
                    continue
                change = dict(role="toc")
                changes[block["source_id"]] = change
                events.append(_event("printed_toc", block,
                    dict(label_source_ids=[b["source_id"] for b in labels],
                         entry_source_ids=[b["source_id"] for b in entries],
                         reason="explicit contents label and four or more complete lines with printed page-number suffixes"), change))
    return changes, events


def _furniture_boundaries(document, prepared, new_omissions, protected):
    """Recover only an evidenced cross-page continuation obstructed by furniture."""
    blocks, md = prepared["blocks"], document.get("markdown", "")
    visible = [b for b in blocks if not b["omitted"] and b["text"].strip()
               and not (b["role"] == "footnote" and b.get("footnote"))]
    for left, right in zip(visible, visible[1:]):
        if (left["role"] != "body" or right["role"] != "body" or right["page"] != left["page"] + 1
                or right["source_id"] in protected or right.get("join_previous")):
            continue
        a, b = _box(left), _box(right)
        if (not a or not b or a[3] < .68 or b[1] > .32 or abs((a[2] - a[0]) - (b[2] - b[0])) > .08
                or TERMINAL.search(left["text"].rstrip()) or len(_compact(left["text"])) < 30):
            continue
        between = [row for row in blocks if (left["page"], left["order"]) < (row["page"], row["order"]) < (right["page"], right["order"])]
        furniture = [row for row in between if row["omitted"]]
        if (not any(row["source_id"] in new_omissions for row in furniture)
                or any(not row["omitted"] and row["text"].strip() for row in between)):
            continue
        start, end = md.find(left["text"].strip()), md.find(right["text"].strip())
        if (start < 0 or end < 0 or md.find(left["text"].strip(), start + 1) >= 0
                or md.find(right["text"].strip(), end + 1) >= 0):
            continue
        start += len(left["text"].strip())
        if start > end:
            continue
        gap, removed = md[start:end], []
        # Every substantive byte in the gap must belong to an omitted source;
        # a title, note or other unknown content is an absolute barrier.
        for row in furniture:
            literal = row["text"].strip()
            if literal and gap.count(literal) == 1:
                gap = gap.replace(literal, "", 1)
                removed.append(row)
        if gap.strip():
            continue
        ordinary_continuation = not re.search(r"\n[ \t]*\n", gap)
        displaced_hint = any(row.get("continues_prev") is True and row["page"] == right["page"] for row in removed)
        if not (ordinary_continuation or right.get("continues_prev") is True or displaced_hint):
            continue
        right.update(join_previous=True, join_previous_source_id=left["source_id"])
        right.pop("join_separator", None)
        prepared["operations"].append(dict(op="v060_furniture_boundary", origin="automatic_local",
            source_ids=[left["source_id"], right["source_id"]], page=right["page"],
            evidence=dict(markdown_gap_span=[start, end], furniture_source_ids=[row["source_id"] for row in removed],
                          original_gap_sha256=digest(md[start:end]), source_markdown_continuation=ordinary_continuation,
                          parser_body_continuation=right.get("continues_prev") is True,
                          displaced_parser_continuation=displaced_hint,
                          reason="page-edge matching body widths; complete unique anchors; only omitted furniture intervenes")))
        pair = [left["source_id"], right["source_id"]]
        prepared["issues"] = [issue for issue in prepared["issues"]
                              if not (issue["kind"] == "paragraph_boundary" and issue["source_ids"] == pair)]


def prepare(document, passes=(), *, structure_overrides=None):
    selected = normalize_passes(passes)
    baseline = base_prepare(document)
    if not selected and not structure_overrides and not document.get('automatic_boundaries'):
        return inherit(document, baseline)
    overrides, events = {}, []
    for name in selected:
        changes, recorded = globals()[name](document, baseline)
        for sid, change in changes.items():
            if sid in overrides and any(k in overrides[sid] and overrides[sid][k] != v for k, v in change.items()):
                raise ValueError("conflicting local pass decisions")
            overrides.setdefault(sid, {}).update(change)
        events.extend(recorded)
    # Explicit image-reviewed decisions take precedence over automatic stages.
    for sid, change in (structure_overrides or {}).items():
        overrides.setdefault(sid, {}).update(change)
    protected = {sid for sid, change in (structure_overrides or {}).items() if "join_previous" in change}
    result = inherit(document, base_prepare(document, structure_overrides=overrides), protected_join_sources=protected)
    if "sparse_furniture" in selected:
        omissions = {sid for sid, change in overrides.items() if change.get("omitted") is True}
        _furniture_boundaries(document, result, omissions, protected)
        _sparse_furniture_issues(result)
    _restore_automatic_boundaries(document, result, protected)
    actual = {b["source_id"]: b for b in result["blocks"]}
    # A resolved furniture uncertainty must not linger as a stale task.
    result["issues"] = [i for i in result["issues"] if not (i["kind"] == "uncertain_furniture"
        and all(actual[sid]["omitted"] for sid in i["source_ids"]))]
    result["operations"].extend(events)
    result["stats"].update(headings=sum(b["role"] == "heading" for b in result["blocks"]),
        omitted_furniture=sum(b["omitted"] for b in result["blocks"]),
        paragraph_joins=sum(bool(b.get("join_previous")) for b in result["blocks"]),
        operations=len(result["operations"]), issues=len(result["issues"]),
        issue_kinds=dict(Counter(i["kind"] for i in result["issues"])),
        issue_severity=dict(Counter(i["severity"] for i in result["issues"])))
    result["experiment"] = dict(passes=list(selected), automatic_local_decisions=len(events),
                                decision_digest=digest(canonical(events)))
    return result
