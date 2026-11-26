"""Individually selectable structural experiments; source characters stay intact."""
from collections import Counter, defaultdict
import re
from statistics import median

from engine.v050.document import canonical, digest
from engine.v050.local import prepare as base_prepare, _box, _compact, _edge, _issue, PROTECTED
from engine.v050.paragraphs import inherit

PASSES = ("ordinal_headings", "sparse_furniture", "printed_toc")
ORDINAL = re.compile(r"^(其|第)[一二三四五六七八九十]{1,3}$")
TOC_ROW = re.compile(r"^(.{2,100}?)\s+[.．…·⋯\s]*([0-9]{1,5})\s*$")
TERMINAL = re.compile(r'[。！？!?；;：:][”’"』」）)]?$')


def normalize_passes(values):
    if isinstance(values, str):
        values = [] if values == "none" else values.split(",")
    if len(values) != len(set(values)) or set(values) - set(PASSES):
        raise ValueError("unknown or duplicate local pass")
    return tuple(name for name in PASSES if name in values)


def _event(name, block, evidence, changes):
    return dict(op="v060_" + name, origin="automatic_local", source_id=block["source_id"],
                page=block["page"], evidence=evidence, changes=changes)


def ordinal_headings(document, baseline):
    blocks = baseline["blocks"]
    seeds = [b for b in blocks if b["role"] == "heading" and ORDINAL.fullmatch(_compact(b["text"]))]
    # A family is local to its surrounding parent chapter, never book-wide.
    def parent(block, level):
        previous = [b for b in blocks if (b["page"], b["order"]) < (block["page"], block["order"])
                    and b["role"] == "heading" and not b["omitted"]
                    and (b.get("level") or 1) < level]
        return previous[-1]["source_id"] if previous else None
    families = defaultdict(list)
    for seed in seeds:
        families[(ORDINAL.fullmatch(_compact(seed["text"]))[1], seed["level"], parent(seed, seed["level"]))].append(seed)
    changes, events = {}, []
    for block in blocks:
        match, box = ORDINAL.fullmatch(_compact(block["text"])), _box(block)
        if block["role"] != "body" or block["omitted"] or not match or box is None:
            continue
        for (family, level, chapter), peers in families.items():
            geometries = [_box(b) for b in peers if _box(b)]
            if (chapter is None or family != match[1] or len({b["text"].strip() for b in peers}) < 2 or len(geometries) < 2
                    or parent(block, level) != chapter):
                continue
            height = median(b[3] - b[1] for b in geometries)
            if (0 < box[3] - box[1] <= .065 and abs((box[0] + box[2]) / 2 - .5) <= .14
                    and .65 * height <= box[3] - box[1] <= 1.5 * height
                    and box[2] - box[0] <= .3):
                change = dict(role="heading", level=level)
                changes[block["source_id"]] = change
                events.append(_event("ordinal_headings", block,
                    dict(peer_source_ids=[b["source_id"] for b in peers], parent_source_id=chapter,
                         reason="two distinct parser/local sibling titles and isolated centered block of matching height"), change))
                break
    return changes, events


def sparse_furniture(document, baseline):
    blocks = baseline["blocks"]
    groups, folios, by_page = defaultdict(list), defaultdict(list), defaultdict(list)
    for block in blocks:
        by_page[block["page"]].append(block)
        if not block["omitted"] or not _box(block):
            continue
        if block["kind"] in {"header", "footer"}:
            groups[(_edge(block), _compact(block["text"]))].append(block)
        if block["kind"] == "page_number" and re.fullmatch(r"\d{1,5}", _compact(block["text"])):
            folios[(_edge(block), int(_compact(block["text"])) - block["page"])].append(block)
    changes, events = {}, []
    for block in blocks:
        page, box, edge, text = block["page"], _box(block), _edge(block), _compact(block["text"])
        body = [b for b in by_page[page] if b["role"] in {"body", "reference", "toc", "toc_entry"}
                and b["source_id"] != block["source_id"] and b["text"].strip()]
        if (block["role"] not in {"body", "furniture_candidate"}
                or page < 2 or block["omitted"] or not box or not edge or not text or len(text) > 50
                or PROTECTED.search(text) or not body or sum(len(_compact(b["text"])) for b in body) >= 90):
            continue
        peers, reason = [], None
        candidates = groups.get((edge, text), [])
        if (block["kind"] in {"header", "footer", "text", "paragraph", "body"}
                and len({b["page"] for b in candidates}) >= 2
                and abs(box[1] - median(_box(b)[1] for b in candidates)) <= .025):
            peers, reason = candidates, "exact established furniture text and stable margin on a sparse content page"
        elif block["kind"] == "page_number" and re.fullmatch(r"[\d()（）]{1,8}", text) and re.search(r"\d", text):
            for (slot, offset), candidates in folios.items():
                # Shape/slot classification never repairs or guesses the printed numeral.
                same_side = [b for b in candidates if b["page"] % 2 == page % 2]
                numeric_matches = not text.isdecimal() or int(text) - page == offset
                if (slot == edge and len({b["page"] for b in candidates}) >= 3 and same_side
                        and numeric_matches and abs(box[1] - median(_box(b)[1] for b in same_side)) <= .025
                        and abs((box[0] + box[2]) / 2 - median((_box(b)[0] + _box(b)[2]) / 2 for b in same_side)) <= .06):
                    peers, reason = candidates, "parser folio shape and established alternating margin/folio system; literal unchanged"
                    break
        if reason:
            change = dict(role="running_furniture", omitted=True, omission_reason=reason)
            changes[block["source_id"]] = change
            events.append(_event("sparse_furniture", block,
                dict(peer_source_ids=[b["source_id"] for b in peers], reason=reason), change))
    return changes, events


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
        body = [b for b in by_page[page] if not b["omitted"]
                and b["role"] in {"body", "reference", "toc", "toc_entry"}
                and b["source_id"] != block["source_id"] and b["text"].strip()]
        chars = sum(len(_compact(b["text"])) for b in body)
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
    if not selected and not structure_overrides:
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
