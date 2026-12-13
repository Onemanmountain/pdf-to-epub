"""Budgeted, resumable visual checks of nominated sources; offline by default.

The callback contract is one physical request, without hidden retries:
``callback(prompt, images, *, max_output_tokens)``. It must honor the supplied
output ceiling. NousAdapter implements that contract for the existing transport.
Output budgets reserve ceilings, including failed/ambiguous requests; input
budgets constrain estimates, not a claim about provider image token accounting.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
from threading import Lock
import time
import unicodedata

from .document import directory_lock as _lock


SCHEMA = "targeted_review_v050_1"
IMAGE_POLICY = "original-target-crop-144dpi-v2"
MAX_LITERAL = 96
FURNITURE = {"running_header", "running_footer", "running_furniture", "furniture_candidate"}
ROLES = {"body", "heading", "inset_title", "caption", "footnote", "toc", "author", "non_text", "reference", "frontmatter", "toc_entry"} | FURNITURE
PROTECTED = re.compile(r"`[^`]*`|\$[^$\n]*\$|!?\[[^\]]*\]\([^)]*\)|\[\^[^\]]+\]|<[^>]+>|\\.")


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _visible_blocks(blocks):
    """Reading order excludes only notes with exactly one matching reference."""
    note_refs = {}
    for block in blocks:
        for ref in block.get("note_ref_spans", []):
            note_refs.setdefault(ref.get("note_source_id"), []).append((block["source_id"], ref.get("note_id")))
    paired_notes = {b["source_id"] for b in blocks if b.get("role") == "footnote"
                    and isinstance(b.get("footnote"), dict) and b["footnote"].get("note_id")
                    and note_refs.get(b["source_id"]) == [(b["footnote"].get("reference_source_id"), b["footnote"]["note_id"])]}
    return [b for b in blocks if not b.get("omitted") and b.get("text", "").strip()
            and b["source_id"] not in paired_notes]


def _requested_scopes(document, blocks, review_pages=(), review_boundaries=()):
    """Explicit zero-based page/boundary requests; never infer a spending scope."""
    count = document['page_count']
    for values, limit in ((review_pages, count), (review_boundaries, count - 1)):
        if not isinstance(values, (list, tuple, set, frozenset)) or any(type(p) is not int or not 0 <= p < limit for p in values):
            raise ValueError('requested review page or boundary is outside the original PDF')
    visible = _visible_blocks(blocks)
    scopes = []
    for page in sorted(set(review_pages)):
        ids = [b['source_id'] for b in blocks if b['page'] == page and b.get('text', '').strip() and not b.get('omitted')]
        scopes.append(dict(kind='requested_page', pages=[page], source_ids=ids,
                           reason='Explicitly requested original-page review.'))
    for page in sorted(set(review_boundaries)):
        pairs = [(left, right) for left, right in zip(visible, visible[1:])
                 if left['page'] == page and right['page'] == page + 1]
        if len(pairs) != 1 or any(b.get('role') != 'body' for b in pairs[0]):
            raise ValueError('requested boundary is not two adjacent visible body sources; review its pages first')
        scopes.append(dict(kind='requested_boundary', pages=[page, page + 1],
                           source_ids=[b['source_id'] for b in pairs[0]],
                           reason='Explicitly requested original-image review of this physical page boundary.'))
    return scopes


def _same_scope(task, scope):
    # One question about a crop, or an unresolved signal without a crop,
    # cannot satisfy an explicit page inspection just by sharing source IDs.
    if task.get('visual_candidates') or task.get('kind') == 'ocr_phrase_loop':
        return False
    return task['pages'] == scope['pages'] and set(task['source_ids']) == set(scope['source_ids'])


def plan_tasks(document, prepared, sample_pages=3, seed=0, include_low=False, *, review_pages=(), review_boundaries=()):
    """Group targets and sample unflagged pages; optional low tasks come last."""
    if type(sample_pages) is not int or sample_pages < 0:
        raise ValueError("sample_pages must be a nonnegative integer")
    if type(seed) is not int:
        raise ValueError("sampling requires an explicit integer seed")
    blocks = prepared["blocks"]
    by_id = {b["source_id"]: b for b in blocks}
    if len(by_id) != len(blocks):
        raise ValueError("duplicate source identity")
    groups, flagged = {}, set()
    for issue in prepared.get("issues", []):
        ids = tuple(issue["source_ids"])
        if len(set(ids)) != len(ids) or any(s not in by_id for s in ids):
            raise ValueError("issue has missing/duplicate target sources")
        pages = sorted({by_id[s]["page"] for s in ids}) if ids else [issue["page"]]
        low = issue.get("severity", "medium") == "low"
        if low and not include_low:
            continue
        if any(type(p) is not int or not 0 <= p < document["page_count"] for p in pages):
            raise ValueError("issue has an invalid physical page")
        if not low:
            flagged.update(pages)
        key = tuple(sorted(ids)) if ids else ("unmapped-page", issue["page"])
        if low:
            key = ("low_priority", key)  # Keep existing higher-priority units/cache keys unchanged.
        if issue.get('visual_candidates'):
            key = ('focused_visual', issue['issue_id'])
        elif issue['kind'] == 'ocr_phrase_loop':
            key = ('unlocated_phrase_loop', issue['issue_id'])
        groups.setdefault(key, []).append(issue)
    tasks = []
    for _, issues in groups.items():
        ids = sorted(issues[0]["source_ids"])
        pages = sorted({by_id[s]["page"] for s in ids}) if ids else [issues[0]["page"]]
        tasks.append(dict(task_id="issue-" + _hash([i["issue_id"] for i in issues])[:20],
                          kind=issues[0]["kind"], kinds=sorted({i["kind"] for i in issues}),
                          page=pages[0], pages=pages, source_ids=list(ids), sample=False,
                          severity="high" if any(i.get("severity") == "high" for i in issues)
                          else "low" if all(i.get("severity") == "low" for i in issues) else "medium",
                          issue_ids=[i["issue_id"] for i in issues],
                          reason="; ".join(i["reason"] for i in issues)))
        if issues[0].get('visual_candidates'):
            tasks[-1]['visual_candidates'] = copy.deepcopy(issues[0]['visual_candidates'])
        if len(issues)==1 and issues[0].get('printed_boundary'):
            tasks[-1]['printed_boundary'] = issues[0]['printed_boundary']
    low_tasks = sorted((t for t in tasks if t["severity"] == "low"), key=lambda t: (t["page"], t["task_id"]))
    ordinary = sorted((t for t in tasks if t["source_ids"] and t["severity"] != "low"),
                      key=lambda t: (t["severity"] != "high", t["page"], t["task_id"]))
    unmapped = sorted((t for t in tasks if not t["source_ids"] and t["severity"] != "low"), key=lambda t: (t["page"], t["task_id"]))
    samples = []
    eligible = sorted({b["page"] for b in blocks if b.get("text") and not b.get("omitted")} - flagged)
    for page in sorted(random.Random(seed).sample(eligible, min(sample_pages, len(eligible)))):
        ids = [b["source_id"] for b in blocks if b["page"] == page and b.get("text") and not b.get("omitted")]
        samples.append(dict(task_id=f"sample-page-{page:05d}", kind="page_sample", kinds=["page_sample"],
                          page=page, pages=[page], source_ids=ids, sample=True, issue_ids=[],
                          reason="Deterministic random check of an unflagged page; inspect literal text and layout."))
    tasks = ordinary + samples + unmapped + low_tasks
    for scope in _requested_scopes(document, blocks, review_pages, review_boundaries):
        match = next((task for task in tasks if _same_scope(task, scope)), None)
        if match is not None:
            if scope['kind'] == 'requested_page' and not match.get('sample'):
                # Preserve existing manual task IDs, but invalidate cropped model
                # evidence through the changed task, prompt and image geometry.
                match['kinds'] = sorted(set(match['kinds']) | {'requested_page'})
                match['reason'] += '; Explicit full-page review: inspect the entire original page, including outside target boxes.'
            continue
        tasks.append(dict(**scope, task_id='requested-' + _hash(scope)[:20], kinds=[scope['kind']],
                          page=scope['pages'][0], sample=False, issue_ids=[], severity='low'))
    for task in tasks:
        task["image_regions"] = _image_regions(blocks, task)
    return tasks


def _image_regions(blocks, task):
    """Source rectangles plus nearby context, always in original page coordinates."""
    by_id = {b["source_id"]: b for b in blocks}
    visual = task.get('visual_candidates', {})
    regions = []
    for page in task["pages"]:
        targets = [by_id[s] for s in task["source_ids"] if s in by_id and by_id[s]["page"] == page]
        boxes = [b.get("bbox") for b in targets]
        valid = (boxes and all(isinstance(b, (list, tuple)) and len(b) == 4
                  and all(type(v) in (int, float) and math.isfinite(v) for v in b)
                  and 0 <= b[0] < b[2] <= 1 and 0 <= b[1] < b[3] <= 1 for b in boxes))
        if 'requested_page' not in task.get('kinds', []) and (
                task.get('kind') == 'visual_furniture' or visual.get('kind') == 'furniture'):
            crop = [0., 0., 1., 1.]
            if valid:
                top, bottom = min(b[1] for b in boxes), max(b[3] for b in boxes)
                if bottom <= .45:
                    crop[3] = round(min(.35, max(.24, bottom + .10)), 4)
                elif top >= .55:
                    crop[1] = round(max(.65, min(.76, top - .10)), 4)
            regions.append(dict(page=page, crop_box=crop))
            continue
        if task.get("sample") or 'requested_page' in task.get('kinds', []) or not task["source_ids"] or not valid:
            crop = [0.0, 0.0, 1.0, 1.0]
        else:
            boxes += [c['bbox'] for c in task.get('visual_candidates', {}).get('items', [])]
            crop = [max(0.0, min(b[0] for b in boxes) - .05),
                    max(0.0, min(b[1] for b in boxes) - .06),
                    min(1.0, max(b[2] for b in boxes) + .05),
                    min(1.0, max(b[3] for b in boxes) + .06)]
        if task.get('kinds') == ['paragraph_boundary'] and len(task['pages']) == 2 and valid:
            if page == task['pages'][0]: crop[1] = max(crop[1], max(b[3] for b in boxes) - .18)
            else: crop[3] = min(crop[3], min(b[1] for b in boxes) + .18)
        if task.get('kinds') == ['contents_like_page']: crop = [0.,0.,1.,1.]
        regions.append(dict(page=page, crop_box=[round(v, 6) for v in crop]))
    candidates=task.get('visual_candidates',{}).get('items',[])
    if candidates:
        if task['visual_candidates']['kind'] == 'facsimile':
            return [dict(page=task['page'], crop_box=list(c['bbox'])) for c in candidates]
        if visual['kind'] == 'furniture':
            return regions
        focused=[]
        for candidate in candidates:
            b=candidate['bbox']
            crop = candidate.get('crop_box') or [max(0.,b[0]-.012),max(0.,b[1]-.006),
                                                 min(1.,b[2]+.012),min(1.,b[3]+.006)]
            focused.append(dict(page=task['page'],crop_box=list(crop)))
        return focused
    return regions


def render_images(document, task):
    """Crop nominated sources with margins; samples/unmapped pages stay full-size."""
    import pymupdf
    images = []
    with pymupdf.open(document["pdf"]) as pdf:
        regions = task.get("image_regions") or _image_regions(document["blocks"], task)
        for region in regions:
            page = region["page"]
            if type(page) is not int or not 0 <= page < len(pdf):
                raise ValueError("invalid original physical page")
            original = pdf[page].rect
            crop = region["crop_box"]
            clip = pymupdf.Rect(original.x0 + crop[0] * original.width, original.y0 + crop[1] * original.height,
                               original.x0 + crop[2] * original.width, original.y0 + crop[3] * original.height)
            pix = pdf[page].get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=clip, alpha=False)
            images.append(dict(page=page, width=pix.width, height=pix.height,
                               crop_box=list(crop), image_policy=IMAGE_POLICY,
                               base64_png=base64.b64encode(pix.tobytes("png")).decode("ascii")))
    return images


def _prompt(task, blocks):
    targets = [dict(source_id=b["source_id"], page=b["page"], bbox=b.get("bbox"),
                    **({"join_previous":True} if b.get("join_previous") else {}),
                    text=b["text"], role=b.get("role", b.get("kind")), level=b.get("level"),
                    omitted=b.get("omitted", False)) for b in blocks if b["source_id"] in task["source_ids"]]
    return (SCHEMA + "\nCheck only the named targets against supplied ORIGINAL image regions (zero-based page IDs). "
            "Images follow task.image_regions order; each normalized crop_box maps that image to its ORIGINAL full page. "
            "Target bbox also uses original full-page coordinates, never crop-relative coordinates. "
            "Use visible layout and neighbors, and report uncertain if the crop lacks context. Samples and unmapped pages use full-page images. "
            "OCR text and issue hints may be wrong. "
            "Do not transcribe whole pages or modernize spelling/punctuation. Return strict JSON with keys "
            "decisions and systemic. decisions contains exactly one object per target: "
            '{"source_id":ID,"status":"edit|no_change|uncertain","edits":[{"old":"unique exact literal",'
            '"new":"visible corrected literal"}],"structure":null,"reason":"specific visible evidence"}. '
            "old must be nonempty and unique in that target; each old/new <=96 characters, no offsets. "
            "Include enough unchanged literal context to locate an insertion. No Markdown syntax, math, links, "
            "or whole-source deletion. For no_change or uncertain, edits=[], structure=null. "
            "Optional structure keys: role, level (1..6), join_previous, omitted; deletion only for an "
            "already nominated running header/footer. Allowed role values: " + json.dumps(sorted(ROLES)) + ". "
            "Use body for ordinary paragraphs; do not invent role aliases. "
            "Use uncertain for unclear pixels, unsupported structure, or insufficient context. "
            'systemic is null or {"kind":"recurring error type","reason":"evidence suggesting wider review"}. '
            "If targets is empty, inspect the original page with decisions=[]: systemic=null only for a genuinely blank/non-substantive page; "
            "otherwise report systemic.kind=missing_source_content with the missing-content evidence. Never invent an unregistered source. "
            "Do not infer that all other pages are correct.\nREQUEST=" + json.dumps(
                dict(task=task, targets=targets), ensure_ascii=False, separators=(",", ":")))


def _boundary(text, pos):
    if pos < len(text):
        char = text[pos]
        if (unicodedata.combining(char) or char in "\ufe0e\ufe0f\u200d"
                or 0x1F3FB <= ord(char) <= 0x1F3FF or 0xE0100 <= ord(char) <= 0xE01EF):
            return False
        if 0x1F1E6 <= ord(char) <= 0x1F1FF:
            previous = pos - 1
            while previous >= 0 and 0x1F1E6 <= ord(text[previous]) <= 0x1F1FF:
                previous -= 1
            if (pos - 1 - previous) % 2:
                return False
    return not (pos and text[pos - 1] == "\u200d")


def _literal_edit(text, edit):
    if not isinstance(edit, dict) or set(edit) != {"old", "new"}:
        raise ValueError("edit requires only old/new literals, never model offsets")
    old, new = edit["old"], edit["new"]
    if (not isinstance(old, str) or not isinstance(new, str) or not old or old == new
            or len(old) > MAX_LITERAL or len(new) > MAX_LITERAL or "\n" in old + new):
        raise ValueError("empty, unchanged, multiline or oversized literal edit")
    start = text.find(old)
    if start < 0 or text.find(old, start + 1) >= 0:
        raise ValueError("old literal is not a unique exact source anchor")
    end = start + len(old)
    if not _boundary(text, start) or not _boundary(text, end):
        raise ValueError("edit splits a glyph/grapheme boundary")
    if new and (unicodedata.combining(new[0]) or new[0] in "\ufe0e\ufe0f" or any(unicodedata.category(c).startswith("C") for c in new)):
        raise ValueError("new literal introduces a detached mark or control character")
    if not new.strip() and not (text[:start] + text[end:]).strip():
        raise ValueError("whole-source glyph deletion is forbidden")
    if any(start < m.end() and end > m.start() for m in PROTECTED.finditer(text)):
        raise ValueError("edit intersects protected inline representation")
    if any(char in old + new for char in "`$<>[]\\*_#"):
        raise ValueError("literal edit must not rewrite Markdown syntax")
    return dict(start=start, end=end, old=old, new=new)


def _validated(response, task, blocks, allowed_omissions=()):
    if isinstance(response, str):
        def unique(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("duplicate JSON key")
                value[key] = item
            return value
        response = json.loads(response, object_pairs_hook=unique)
    if not isinstance(response, dict) or set(response) != {"decisions", "systemic"}:
        raise ValueError("response requires decisions and systemic")
    values = response["decisions"]
    if not isinstance(values, list):
        raise ValueError("decisions must be an array")
    by_id = {b["source_id"]: b for b in blocks}
    visible = _visible_blocks(blocks)
    previous_visible = {right["source_id"]: left for left, right in zip(visible, visible[1:])}
    seen, normalized = set(), []
    for value in values:
        if not isinstance(value, dict) or set(value) != {"source_id", "status", "edits", "structure", "reason"}:
            raise ValueError("invalid decision fields")
        sid, status = value["source_id"], value["status"]
        if not isinstance(sid, str) or sid not in task["source_ids"] or sid in seen:
            raise ValueError("wrong or repeated source identity")
        seen.add(sid)
        if status not in ("edit", "no_change", "uncertain") or not isinstance(value["reason"], str) or not value["reason"].strip():
            raise ValueError("missing decision status or visual reason")
        edits, structure = value["edits"], value["structure"]
        if not isinstance(edits, list) or len(edits) > 8 or structure is not None and not isinstance(structure, dict):
            raise ValueError("invalid edits/structure")
        if status != "edit" and (edits or structure is not None):
            raise ValueError("unchanged/uncertain decision cannot edit")
        source = by_id[sid]
        plans = sorted((_literal_edit(source["text"], edit) for edit in edits), key=lambda x: x["start"])
        if any(a["end"] > b["start"] for a, b in zip(plans, plans[1:])):
            raise ValueError("overlapping edits")
        if sum(len(e["old"]) + len(e["new"]) for e in plans) > 192:
            raise ValueError("too much source text would be replaced in one check")
        projected = source["text"]
        for plan in reversed(plans):
            projected = projected[:plan["start"]] + plan["new"] + projected[plan["end"]:]
        if source["text"].strip() and not projected.strip():
            raise ValueError("combined edits would delete the entire source")
        changes = {}
        for field, new in (structure or {}).items():
            if field not in {"role", "level", "join_previous", "omitted"}:
                raise ValueError("unsupported structural decision")
            if field == "role" and new not in ROLES:
                raise ValueError("invalid role")
            if field == "role" and new in FURNITURE | {"non_text"} and source.get("role") == "body":
                raise ValueError("ordinary body cannot become removable furniture/non-text")
            if field == "level" and (type(new) is not int or not 1 <= new <= 6):
                raise ValueError("invalid heading level")
            if field in {"omitted", "join_previous"} and type(new) is not bool:
                raise ValueError("structural flags must be booleans")
            if field == "omitted" and new:
                if sid not in allowed_omissions or source.get("role") not in FURNITURE or not any("furniture" in k or k in FURNITURE for k in task["kinds"]):
                    raise ValueError("ordinary body sources cannot be omitted by review")
            if field == "join_previous" and new:
                previous = previous_visible.get(sid)
                if (not previous or previous["source_id"] not in task["source_ids"]
                        or source.get("role") != "body" or previous.get("role") != "body"
                        or source.get("omitted") or previous.get("omitted")):
                    raise ValueError("join requires both adjacent visible body sources as targets")
            if source.get(field) != new:
                changes[field] = new
        if changes.get("omitted"):
            if structure.get("role", source.get("role")) not in FURNITURE:
                raise ValueError("omission conflicts with a substantive role decision")
            if source.get("role") != "running_furniture":
                changes["role"] = "running_furniture"
        if status == "edit" and not plans and not changes:
            raise ValueError("edit decision has no effective change")
        normalized.append(dict(source_id=sid, status=status, edits=plans, structure=changes, reason=value["reason"]))
    if seen != set(task["source_ids"]):
        raise ValueError("response did not review every target")
    systemic = response["systemic"]
    if systemic is not None and (not isinstance(systemic, dict) or set(systemic) != {"kind", "reason"}
                                 or any(not isinstance(v, str) or not v.strip() for v in systemic.values())):
        raise ValueError("invalid systemic finding")
    return normalized, systemic


def _apply(blocks, values, task, key, origin):
    by_id = {b["source_id"]: b for b in blocks}
    operations = []
    for value in values:
        source = by_id[value["source_id"]]
        for edit in reversed(value["edits"]):
            source["text"] = source["text"][:edit["start"]] + edit["new"] + source["text"][edit["end"]:]
            operations.append(dict(kind="review_text", source_id=source["source_id"], page=source["page"],
                                   task_id=task["task_id"], cache_key=key, origin=origin, **edit))
        if value["edits"]:
            source.pop("display_text", None)
        for field, new in value["structure"].items():
            operations.append(dict(kind="review_structure", source_id=source["source_id"], page=source["page"],
                                   task_id=task["task_id"], cache_key=key, origin=origin,
                                   field=field, old=source.get(field), new=new))
            if value.get("derived_policy", {}).get("derived_field")==field:
                operations[-1]["derived_policy"] = copy.deepcopy(value["derived_policy"])
            source[field] = new
            if field == "omitted" and new:
                source["omission_reason"] = value["reason"]
    return operations


def _unpack(value):
    if isinstance(value, str):
        return value, None, value
    if isinstance(value, dict) and "raw" in value:
        return value["raw"], value.get("usage"), value.get("response", value)
    if isinstance(value, dict) and "choices" in value:
        try:
            choice = value["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ValueError("provider response did not finish normally")
            return choice["message"]["content"], value.get("usage"), value
        except Exception as exc:
            exc.review_response = value
            raise
    if hasattr(value, "raw"):
        return value.raw, value.finish.get("usage"), dict(raw=value.raw, finish=value.finish)
    if isinstance(value, dict) and "decisions" in value:
        return json.dumps(value, ensure_ascii=False), None, value
    raise ValueError("callback returned an unsupported response")


def _estimate(prompt, images):
    # Text bytes are deliberately conservative; image accounting is model-dependent.
    return len(prompt.encode("utf-8")) + sum(
        85 + 170 * math.ceil(i["width"] / 512) * math.ceil(i["height"] / 512)
        if i.get("width") and i.get("height") else len(i["base64_png"])
        for i in images)


def _stats(attempts, cache_hits):
    totals = dict(calls=len(attempts), input_tokens=0, output_tokens=0, unknown_usage_calls=0,
                  failed_calls=0, cache_hits=cache_hits, duration_seconds=0.0,
                  unknown_duration_calls=0, reserved_output_tokens=0, estimated_input_tokens=0)
    for attempt in attempts:
        retries = len(attempt.get("transport_retries", ()))
        totals["calls"] += retries
        totals["failed_calls"] += retries
        totals["unknown_usage_calls"] += retries
        duration = attempt.get("duration_seconds")
        if isinstance(duration, (int, float)):
            totals["duration_seconds"] += duration
        else:
            totals["unknown_duration_calls"] += 1
        totals["reserved_output_tokens"] += attempt["max_output_tokens"] * (1 + retries)
        totals["estimated_input_tokens"] += attempt["estimated_input_tokens"] * (1 + retries)
        totals["failed_calls"] += attempt["status"] not in {"completed", "response_received"}
        usage = attempt.get("usage")
        if isinstance(usage, dict):
            incoming = usage.get("input_tokens", usage.get("prompt_tokens"))
            outgoing = usage.get("output_tokens", usage.get("completion_tokens"))
        else:
            incoming = outgoing = None
        if type(incoming) is int and type(outgoing) is int:
            totals["input_tokens"] += incoming
            totals["output_tokens"] += outgoing
        else:
            totals["unknown_usage_calls"] += 1
    return totals


class NousAdapter:
    """Use an explicitly supplied client, bypassing its three-attempt retry loop."""
    def __init__(self, client, timeout=None):
        if timeout is not None and (type(timeout) not in (int, float) or not 0 < timeout <= 600):
            raise ValueError("timeout must be positive and at most 600 seconds")
        self.client = client
        self.model, self.timeout = client.model, timeout

    def __call__(self, prompt, images, *, max_output_tokens):
        body = dict(model=self.client.model, reasoning_effort="low", max_completion_tokens=max_output_tokens,
                    response_format={"type": "json_object"}, messages=[dict(role="user", content=[
                        dict(type="text", text=prompt)] + [dict(type="image_url", image_url={
                            "url": "data:image/png;base64," + image["base64_png"]}) for image in images])])
        # _send_once has no retry. Capture provider failure responses as well as success.
        captured = []
        with self.client._send_lock:
            previous = self.client.record
            previous_timeout = self.client.timeout
            self.client.record = lambda action, request, data: captured.append(data)
            if self.timeout is not None:
                self.client.timeout = self.timeout
            try:
                data = self.client._send_once("chat", body)
            except Exception as exc:
                exc.review_response = captured[-1] if captured else None
                exc.review_request = body
                raise
            finally:
                self.client.record = previous
                self.client.timeout = previous_timeout
        try:
            choice = data["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ValueError("provider response did not finish normally")
            returned = data.get("model")
            if returned != self.client.model and not re.fullmatch(re.escape(self.client.model) + r"-\d{8}", returned or ""):
                raise ValueError("provider returned another model")
            raw = choice["message"]["content"]
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("provider returned empty/non-text content")
        except Exception as exc:
            exc.review_response, exc.review_request = data, body
            raise
        return dict(raw=raw, usage=data.get("usage"), response=data, request=body)


def run_review(document, prepared, outdir, *, callback=None, model="offline", max_calls=0,
               max_output_tokens=0, max_input_tokens=None, per_call_output_tokens=2048,
               sample_pages=3, seed=0, manual_decisions=None, image_loader=None, task_ids=None,
               review_pages=(), review_boundaries=(), protocol=None, preserve_attempt_receipts=False, local_queue=False,
               defer_contents=False, max_workers=1, progress=None):
    """Review bounded units. Completed or uncertain paid units replay without calls.

    Manual input is ``{task_id: {reviewer, evidence, response}}``; it is visibly
    identified as manual, never recorded as a model observation. A request left
    without a recorded response after process death is pending, not auto-retried.
    Reusing outdir retains its cumulative budget reservations across resumes.
    Explicit page/boundary scopes accumulate for the same original input, so a
    later selection cannot silently remove an earlier requested unit.
    Low-priority tasks need explicit task selection or manual evidence; their
    presence in the full plan alone never enables automatic external calls.
    With max_workers > 1 the callback must be thread-safe. Only requests on
    disjoint physical pages can overlap; validation and commits stay on the
    caller thread in plan order. The optional transport retry hook has one
    retry per unit; parallel batches leave budget headroom for all such retries.
    """
    for name, value in (("max_calls", max_calls), ("max_output_tokens", max_output_tokens),
                        ("per_call_output_tokens", per_call_output_tokens)):
        if type(value) is not int or value < (1 if name == "per_call_output_tokens" else 0):
            raise ValueError(name + " must be an explicit nonnegative integer")
    if max_input_tokens is not None and (type(max_input_tokens) is not int or max_input_tokens < 0):
        raise ValueError("max_input_tokens must be a nonnegative estimate ceiling")
    if type(max_workers) is not int or max_workers < 1:
        raise ValueError("max_workers must be a positive integer")
    if callback is not None and (not isinstance(model, str) or not model.strip() or model == "offline"):
        raise ValueError("a supplied callback requires an explicit model identity")
    if task_ids is not None and (not isinstance(task_ids, (list, tuple, set, frozenset))
                                 or any(not isinstance(task_id, str) for task_id in task_ids)):
        raise ValueError("task_ids must be an explicit collection of task ID strings")
    folder = Path(outdir)
    if type(preserve_attempt_receipts) is not bool or preserve_attempt_receipts and callback is not None:
        raise ValueError("preserving original attempt receipts requires a no-request replay")
    with _lock(folder):
        return _run(document, prepared, folder, callback=callback, model=model, max_calls=max_calls,
                    max_output_tokens=max_output_tokens, max_input_tokens=max_input_tokens,
                    per_call_output_tokens=per_call_output_tokens, sample_pages=sample_pages, seed=seed,
                    manual_decisions=manual_decisions or {}, image_loader=image_loader or render_images,
                    task_ids=task_ids, review_pages=review_pages, review_boundaries=review_boundaries,
                    protocol=protocol, preserve_attempt_receipts=preserve_attempt_receipts,
                    local_queue=local_queue, defer_contents=defer_contents, max_workers=max_workers,
                    progress=progress)


def _invoke_review(callback, retry_call, attempt, path, before_retry):
    """Run transport and persist the raw receipt before ordered validation."""
    request = attempt['request']
    args = request['prompt'], request['images']
    kwargs = dict(max_output_tokens=request['max_output_tokens'])
    started = time.monotonic()
    try:
        if retry_call is None:
            value = callback(*args, **kwargs)
        else:
            value = retry_call(callback, *args, **kwargs, before_retry=before_retry)
        raw, usage, original = _unpack(value)
        attempt.update(status='response_received', raw=raw, response=original, usage=usage)
        if isinstance(value, dict) and 'request' in value:
            attempt['provider_request'] = value['request']
    except BaseException as exc:
        original = getattr(exc, 'review_response', None)
        attempt.update(status='failed' if isinstance(exc, Exception) else 'interrupted',
                       error=f'{type(exc).__name__}: {exc}', response=original,
                       usage=getattr(exc, 'review_usage', None) or (original.get('usage') if isinstance(original, dict) else None))
        if (provider_request := getattr(exc, 'review_request', None)) is not None:
            attempt['provider_request'] = provider_request
        raise
    finally:
        attempt['duration_seconds'] = time.monotonic() - started
        _save(path, attempt)


def _run(document, prepared, folder, **options):
    # An opt-in response protocol shares this exact request/budget/recovery loop.
    # The default schema, prompt, validation and cache keys remain unchanged.
    protocol = options.get("protocol")
    preserve_attempts = options.get("preserve_attempt_receipts", False)
    schema = protocol.schema if protocol is not None else SCHEMA
    blocks = copy.deepcopy(prepared["blocks"])
    pdf = Path(document["pdf"])
    pdf_hash = hashlib.sha256(pdf.read_bytes()).hexdigest() if pdf.is_file() else None
    scope_path = folder / 'requested-scopes.json'
    scope_identity = dict(input_digest=document['input_digest'], pdf_sha256=pdf_hash,
                          page_count=document['page_count'])
    # Validate caller values before set conversion (bools are not page numbers).
    _requested_scopes(document, blocks, options['review_pages'], options['review_boundaries'])
    saved_scopes = json.loads(scope_path.read_text(encoding='utf-8')) if scope_path.exists() else None
    if saved_scopes is not None and saved_scopes.get('identity') != scope_identity:
        raise ValueError('requested review scopes belong to different original inputs')
    scopes = dict(identity=scope_identity)
    for field in ('review_pages', 'review_boundaries'):
        previous = saved_scopes[field] if saved_scopes is not None else []
        scopes[field] = sorted(set(previous) | set(options[field]))
    tasks = plan_tasks(document, prepared, options["sample_pages"], options["seed"], include_low=True,
                       review_pages=scopes['review_pages'], review_boundaries=scopes['review_boundaries'])
    requested = _requested_scopes(document, blocks, scopes['review_pages'], scopes['review_boundaries'])
    requested_ids = {next(t['task_id'] for t in tasks if _same_scope(t, scope)) for scope in requested}
    known_tasks = {t["task_id"] for t in tasks}
    selected_tasks = known_tasks if options["task_ids"] is None else set(options["task_ids"])
    if selected_tasks - known_tasks:
        raise ValueError("task_ids contains unknown task IDs: " + ", ".join(sorted(selected_tasks - known_tasks)))
    unknown_manual = set(options["manual_decisions"]) - {t["task_id"] for t in tasks}
    if unknown_manual:
        raise ValueError("manual decisions refer to unknown task IDs")
    if requested:
        _save(scope_path, scopes)  # Durable before any manual commit or physical request.
    allowed_omissions = {b["source_id"] for b in blocks if b.get("role") in FURNITURE}
    attempts = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((folder / "attempts").glob("*.json"))]
    decisions, operations, expansions = [], [], []
    pending = []
    cache_hits = 0
    reserved = _stats(attempts, 0)
    initial_calls = reserved['calls']
    budget_lock = Lock()
    cap = options['per_call_output_tokens']
    callback = options['callback']
    retry_call = getattr(type(callback), 'review_with_retry_budget', None)
    workers = options['max_workers'] if callback is not None and not preserve_attempts else 1
    backend_unavailable = False
    consecutive_failures = 0
    progress = options.get('progress')
    completed_tasks = 0
    total_tasks = len(tasks)
    last_progress = time.monotonic()
    backend_limit = ('backend_unavailable',
                     'An earlier transport/model-server failure stopped new requests in this invocation; no fallback or retry.')

    def budget_status(estimate=0, count=1):
        if (reserved['calls'] + count > options['max_calls'] or
                reserved['reserved_output_tokens'] + cap * count > options['max_output_tokens']):
            return 'budget_exhausted', 'Call/output reservation limit reached.'
        if (options['max_input_tokens'] is not None and
                reserved['estimated_input_tokens'] + estimate > options['max_input_tokens']):
            return 'input_estimate_budget_exhausted', 'Estimated input limit reached.'
        return None

    def charge(estimate):
        reserved['calls'] += 1
        reserved['reserved_output_tokens'] += cap
        reserved['estimated_input_tokens'] += estimate

    def process_task(task, notes):
        # Yield a new request (if needed), then stop before validation. The
        # caller advances every unit in plan order after transport completes.
        nonlocal cache_hits
        pending = notes
        if task['kind'] == 'ocr_phrase_loop':
            pending.append(dict(task_id=task['task_id'], source_ids=task['source_ids'],
                                status='local_review_required',
                                reason='No verified crop was prepared for this OCR loop. Preserve the source and keep this finding open.'))
            return
        if (task.get('visual_candidates', {}).get('kind') == 'facsimile' and
                (not options.get('local_queue') or protocol is None or task['task_id'] in options['manual_decisions'])):
            pending.append(dict(task_id=task['task_id'], source_ids=task['source_ids'], status='local_review_required',
                                reason='An extreme OCR loop requires a local visual classification of this original region.'))
            return
        context = [b for b in blocks if b["page"] in task["pages"]]
        prompt = protocol.prompt(task, blocks) if protocol is not None else _prompt(task, blocks)
        manual = options["manual_decisions"].get(task["task_id"])
        key = _hash(dict(schema=schema, input=document["input_digest"], pdf=pdf_hash,
                         task=task, model=options["model"], context=context,
                         image_policy=IMAGE_POLICY, prompt=prompt,
                         manual=manual))
        unit_path = folder / "units" / (key + ".json")
        origin, response, attempt = "model", None, None
        fresh = False
        try:
            if unit_path.exists():
                unit = json.loads(unit_path.read_text(encoding="utf-8"))
                if unit["cache_key"] != key:
                    raise ValueError("cached unit key mismatch")
                response, origin = unit["response"], unit["origin"]
                if protocol is not None and origin == "model":
                    matching = [a for a in attempts if a["cache_key"] == key
                                and a["number"] == unit.get("attempt_number")]
                    if (len(matching) != 1 or matching[0].get("raw") != response
                            or unit.get("request_sha256") != _hash(matching[0].get("request"))):
                        raise ValueError("extended cached unit lacks its exact original request/response")
                    attempt = matching[0]
                cache_hits += 1
            elif task["task_id"] not in selected_tasks:
                previous = [a for a in attempts if a["cache_key"] == key]
                if previous and previous[-1].get("raw") is not None and previous[-1]["status"] in {"response_received", "completed"}:
                    attempt = previous[-1]
                    response = attempt["raw"]
                    cache_hits += 1
                else:
                    pending.append(dict(task_id=task["task_id"], source_ids=task["source_ids"], status="outside_selected_scope",
                                        reason="This uncached unit was not selected for a new model/manual review."))
                    return
            elif manual is not None:
                if (not isinstance(manual, dict) or set(manual) != {"reviewer", "evidence", "response"}
                        or not all(isinstance(manual[k], str) and manual[k].strip() for k in ("reviewer", "evidence"))):
                    raise ValueError("manual review requires reviewer, original-image evidence and response")
                response, origin = manual["response"], "manual"
            else:
                previous = [a for a in attempts if a["cache_key"] == key]
                if previous:
                    attempt = previous[-1]
                    if attempt.get("raw") is not None and attempt["status"] in {"response_received", "completed"}:
                        response = attempt["raw"]
                        cache_hits += 1
                    else:
                        pending.append(dict(task_id=task["task_id"], source_ids=task["source_ids"], status="previous_failure_or_interruption",
                                            reason="Existing paid/ambiguous attempt is retained; no automatic retry."))
                        return
                elif options.get("defer_contents") and task["kinds"] == ["contents_like_page"] and task["task_id"] not in requested_ids:
                    pending.append(dict(task_id=task["task_id"], source_ids=task["source_ids"], status="awaiting_final_layout"))
                    return
                elif (options.get("local_queue") and task["kinds"] == ["uncertain_furniture"] and task["source_ids"]
                      and all(any(op.get("source_id") == sid and op.get("field") == "omitted" and op.get("new") is True
                                  for op in operations) for sid in task["source_ids"])):
                    pending.append(dict(task_id=task["task_id"], source_ids=task["source_ids"], status="already_omitted"))
                    return
                elif not options.get("local_queue") and task.get("severity") == "low" and options["task_ids"] is None and task['task_id'] not in requested_ids:
                    pending.append(dict(task_id=task["task_id"], issue_ids=task["issue_ids"], source_ids=task["source_ids"],
                                        status="low_priority_unreviewed",
                                        reason="Low-priority issue needs explicit task selection or manual evidence; no automatic request."))
                    return
                elif options["callback"] is None:
                    pending.append(dict(task_id=task["task_id"], source_ids=task["source_ids"], status="offline_unreviewed",
                                        reason="Offline mode: this unit has not received visual review."))
                    return
                elif backend_unavailable:
                    pending.append(dict(task_id=task['task_id'], source_ids=task['source_ids'],
                                        status=backend_limit[0], reason=backend_limit[1]))
                    return
                else:
                    if limit := budget_status():
                        pending.append(dict(task_id=task['task_id'], source_ids=task['source_ids'], status=limit[0], reason=limit[1]))
                        return
                    images = options["image_loader"](document, task)
                    if not images or {i["page"] for i in images} != set(task["pages"]):
                        raise ValueError("original images must cover every target physical page")
                    for image in images:
                        base64.b64decode(image["base64_png"], validate=True)
                    estimate = _estimate(prompt, images)
                    request = dict(task_id=task['task_id'], cache_key=key, estimated_input_tokens=estimate,
                                   request=dict(prompt=prompt, images=images, max_output_tokens=cap))
                    fresh = True
                    attempt, error, limit = yield request
                    if limit:
                        pending.append(dict(task_id=task['task_id'], source_ids=task['source_ids'], status=limit[0], reason=limit[1]))
                        return
                    if error is not None:
                        raise error
                    response = attempt['raw']
            # Cache hits and manual evidence must also commit in plan order.
            if not fresh:
                yield None
            extensions = None
            if protocol is not None and origin == "model":
                if attempt is None:
                    raise ValueError("extended model response lacks a physical request receipt")
                if attempt.get("request_sha256") != _hash(attempt["request"]):
                    raise ValueError("extended request differs from its pre-request receipt")
                values, systemic, extensions = protocol.validate(
                    response, task, blocks, allowed_omissions, request=attempt["request"],
                    cache_key=key, attempt_number=attempt["number"])
            else:
                values, systemic = _validated(response, task, blocks, allowed_omissions)
            unit = dict(schema=schema, cache_key=key, task_id=task["task_id"], origin=origin,
                        response=response, manual_provenance={k: manual[k] for k in ("reviewer", "evidence")} if manual else None)
            if extensions is not None:
                unit.update(attempt_number=attempt["number"], request_sha256=_hash(attempt["request"]), extensions=extensions)
            _save(unit_path, unit)  # Commit the unit before mutating derived book state.
            if attempt is not None:
                attempt["status"] = "completed"
                if not preserve_attempts:
                    _save(folder / "attempts" / f"{attempt['number']:06d}.json", attempt)
            operations.extend(_apply(blocks, values, task, key, origin))
            decisions.append(dict(task_id=task["task_id"], origin=origin, cache_key=key, decisions=values))
            if extensions is not None:
                decisions[-1]["extensions"] = extensions
            uncertain = [v["source_id"] for v in values if v["status"] == "uncertain"]
            if uncertain:
                pending.append(dict(task_id=task["task_id"], source_ids=uncertain, status="uncertain", reason="Visible evidence remained unclear."))
            if systemic or task["sample"] and (any(v["status"] == "edit" for v in values)
                    or extensions and (extensions.get("layouts") or extensions.get("additions"))):
                target_roles = {b.get("role") for b in context if b["source_id"] in task["source_ids"]}
                candidates = {b["page"] for b in blocks if b.get("role") in target_roles and not b.get("omitted")}
                if not candidates:
                    candidates = set(range(max(0, task["page"] - 2), min(document["page_count"], task["page"] + 3)))
                candidates -= set(task["pages"])
                proposed = sorted(sorted(candidates, key=lambda p: (min(abs(p - q) for q in task["pages"]), p))[:4])
                expansions.append(dict(task_id=task["task_id"], finding=systemic or {"kind": "sample_error", "reason": "An unflagged sampled page required a correction."},
                                       proposed_pages=proposed, scope="up to four nearby pages with matching source roles, or adjacent unmapped pages",
                                       candidate_pages=len(candidates), estimated_additional_calls=len(proposed),
                                       output_reservation_proposal=len(proposed) * options["per_call_output_tokens"],
                                       requires_approval=True, executed=False))
                pending.append(dict(task_id=task["task_id"], source_ids=task["source_ids"], status="expansion_proposed",
                                    reason="A bounded follow-up proposal needs review; no extra model calls were made."))
        except Exception as exc:
            if attempt is not None and attempt["status"] == "response_received" and not isinstance(exc, OSError):
                attempt.update(status="invalid_response", error=f"{type(exc).__name__}: {exc}")
                if not preserve_attempts:
                    _save(folder / "attempts" / f"{attempt['number']:06d}.json", attempt)
            pending.append(dict(task_id=task["task_id"], source_ids=task["source_ids"], status="rejected",
                                reason=f"{type(exc).__name__}: {exc}"))
            if protocol is not None:
                pending[-1]["origin"] = origin

    def reserve(request):
        estimate = request['estimated_input_tokens']
        with budget_lock:
            if limit := budget_status(estimate):
                return None, None, limit
            number = len(attempts) + 1
            attempt = dict(request, number=number, status='started', model=options['model'],
                           usage=None, duration_seconds=None, started_at=time.time(), max_output_tokens=cap)
            if protocol is not None:
                attempt['request_sha256'] = _hash(attempt['request'])
            path = folder / 'attempts' / f'{number:06d}.json'
            _save(path, attempt)  # Reserve before transport can start.
            attempts.append(attempt)
            charge(estimate)
        return attempt, path, None

    def invoke(attempt, path, parallel):
        def before_retry(failure):
            estimate = attempt['estimated_input_tokens']
            with budget_lock:
                if budget_status(estimate) or (parallel and attempt.get('transport_retries')):
                    return False
                retries = attempt.setdefault('transport_retries', [])
                retries.append(failure)
                try:
                    _save(path, attempt)
                except BaseException:
                    retries.pop()
                    raise
                charge(estimate)
                return True

        _invoke_review(callback, retry_call, attempt, path, before_retry)

    def drain(batch, pool):
        nonlocal backend_unavailable, consecutive_failures, completed_tasks, last_progress
        # Reserve in plan order before starting workers; that fixes attempt
        # numbers and avoids races between initial requests and retry charges.
        ready = []
        for step, request, notes in batch:
            attempt = path = error = limit = None
            if request is not None:
                try:
                    if backend_unavailable:
                        limit = backend_limit
                    else:
                        attempt, path, limit = reserve(request)
                except Exception as exc:
                    error = exc
            ready.append((step, request, notes, attempt, path, error, limit))
        futures = [pool.submit(invoke, item[3], item[4], True) if pool is not None and item[3] is not None else None
                   for item in ready]
        for (step, request, notes, attempt, path, error, limit), future in zip(ready, futures):
            if attempt is not None:
                try:
                    if future is None:
                        invoke(attempt, path, False)
                    else:
                        future.result()
                except BaseException as exc:
                    error = exc
                unavailable = getattr(error, 'review_backend_unavailable', False)
                consecutive_failures = consecutive_failures + 1 if unavailable else 0
                if consecutive_failures >= (2 if workers > 1 else 1):
                    backend_unavailable = True
            if step is not None:
                try:
                    if request is not None:
                        step.send((attempt, error, limit))
                    else:
                        next(step)
                except StopIteration:
                    pass
            pending.extend(notes)
            completed_tasks += 1
            if progress is not None:
                now = time.monotonic()
                if completed_tasks == total_tasks or completed_tasks % 5 == 0 or now - last_progress >= 5.0:
                    last_progress = now
                    progress(completed_tasks, total_tasks, len(attempts) - initial_calls)

    batch, occupied = [], set()
    request_count = request_estimate = 0
    with (ThreadPoolExecutor(max_workers=workers) if workers > 1 else nullcontext()) as pool:
        for task in tasks:
            if request_count >= workers or occupied.intersection(task['pages']):
                drain(batch, pool)
                batch, occupied = [], set()
                request_count = request_estimate = 0
            notes = []
            step = process_task(task, notes)
            try:
                request = next(step)
            except StopIteration:
                step, request = None, None
            if request is not None:
                estimate = request['estimated_input_tokens']
                if retry_call is not None and request_count and budget_status(
                        2 * (request_estimate + estimate), count=2 * (request_count + 1)):
                    # Near a budget ceiling, let earlier units retry before
                    # reserving a later one, as in the serial path.
                    drain(batch, pool)
                    batch, occupied = [], set()
                    request_count = request_estimate = 0
                request_count += 1
                request_estimate += estimate
            batch.append((step, request, notes))
            if request_count:
                occupied.update(task['pages'])
            else:
                drain(batch, pool)
                batch = []
        drain(batch, pool)
    stats = _stats(attempts, cache_hits)
    stats.update(new_calls=stats["calls"] - initial_calls, reviewed_units=len(decisions), pending_units=len(pending),
                 selected_units=len(selected_tasks) if options["task_ids"] is not None else
                 sum(options.get("local_queue") or t.get("severity") != "low" or t["task_id"] in options["manual_decisions"] or t['task_id'] in requested_ids for t in tasks),
                 confirmed_units=sum(all(v["status"] != "uncertain" for v in d["decisions"]) for d in decisions),
                 sample_pages=[t["page"] for t in tasks if t["sample"]])
    result = dict(blocks=blocks, operations=operations, decisions=decisions, pending=pending,
                  expansion_proposals=expansions, stats=stats, tasks=tasks)
    _save(folder / "review-result.json", result)
    return result
