"""Evidence-bound paragraph whitespace inside an existing source, without splitting it."""
import copy
import json
import math
from pathlib import Path
import re

from engine.v050.document import digest
from engine.v050.export import _note_text, _PROTECTED, inline

ORIGINS = {"manual_original_image", "assistant_visual_review/manual_original_image", "runtime_model"}


def _parent_digest(document):
    return document.get("augmentation", {}).get("parent_input_digest", document["input_digest"])


def _validate_sources(document, receipt, blocks):
    if (receipt["parent_input_digest"] != _parent_digest(document)
            or receipt["pdf_sha256"] != document["input_hashes"]["pdf"]):
        raise ValueError("source layout parent input/PDF identity mismatch")
    by_id = {b["source_id"]: b for b in blocks}
    if len(by_id) != len(blocks):
        raise ValueError("source layout encountered duplicate source identities")
    for item in receipt["items"]:
        source = by_id.get(item["source_id"])
        if (source is None or digest(source["text"]) != item["source_text_sha256"]
                or source["page"] + 1 != item["physical_page"] or source["bbox"] != item["source_bbox"]):
            raise ValueError("source layout final source text/location identity mismatch")
        if source.get("kind") not in {"text", "paragraph", "body", "ref_text"}:
            raise ValueError("source layout requires an original ordinary text source")
        for boundary in item["breaks"]:
            offset, before, after = boundary["offset"], boundary["before"], boundary["after"]
            text = source["text"]
            if (not 0 < offset < len(text) - 1 or text[offset] != "\n"
                    or text[offset - 1] in "\r\n" or text[offset + 1] in "\r\n"
                    or text[offset - len(before):offset] != before
                    or text[offset + 1:offset + 1 + len(after)] != after
                    or text.count(before + "\n" + after) != 1):
                raise ValueError("source layout break is not a unique exact original newline anchor")
            if any(match.start() < offset < match.end() for match in _PROTECTED.finditer(text)):
                raise ValueError("source layout break intersects protected inline representation")


def load_layout(document, manifest_path, expected_sha256):
    """Bind a separate manual layout manifest to the original parser input."""
    path = Path(manifest_path).resolve()
    data = path.read_bytes()
    if not isinstance(expected_sha256, str) or digest(data) != expected_sha256.lower():
        raise ValueError("source layout manifest hash mismatch")
    manifest = json.loads(data)
    if manifest.get("schema") != "v060_source_layout_v1":
        raise ValueError("unsupported source layout schema")
    items = manifest.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("source layout requires explicit evidence items")
    ids, sources, validated = set(), set(), []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("source layout item must be an object")
        eid, sid, page, box = (item.get(key) for key in ("evidence_id", "source_id", "physical_page", "source_bbox"))
        if (not isinstance(eid, str) or not eid.strip() or eid in ids
                or not isinstance(sid, str) or sid in sources or item.get("origin") not in ORIGINS
                or not isinstance(item.get("reviewer"), str) or not item["reviewer"].strip()):
            raise ValueError("source layout evidence/source identity or manual provenance invalid")
        if type(page) is not int or not 1 <= page <= document["page_count"]:
            raise ValueError("source layout physical page invalid")
        if (not isinstance(box, list) or len(box) != 4
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
                or not 0 <= box[0] < box[2] <= 1 or not 0 <= box[1] < box[3] <= 1):
            raise ValueError("source layout bbox invalid")
        boundaries = item.get("breaks")
        if not isinstance(boundaries, list) or not boundaries:
            raise ValueError("source layout requires explicit paragraph boundaries")
        seen = set()
        for boundary in boundaries:
            if not isinstance(boundary, dict) or set(boundary) != {"offset", "before", "after"}:
                raise ValueError("source layout boundary requires offset and literal anchors")
            offset = boundary["offset"]
            if type(offset) is not int or offset in seen:
                raise ValueError("source layout offsets must be unique source integer positions")
            seen.add(offset)
            for key in ("before", "after"):
                value = boundary[key]
                if not isinstance(value, str) or not value.strip() or len(value) > 96 or "\n" in value or "\r" in value:
                    raise ValueError("source layout literal anchors must be bounded nonempty single lines")
        evidence = item.get("evidence", {})
        if not isinstance(evidence, dict) or not isinstance(evidence.get("path"), str):
            raise ValueError("source layout original-image evidence required")
        image = Path(evidence["path"])
        image = (image if image.is_absolute() else path.parent / image).resolve()
        if (not image.is_file() or digest(image.read_bytes()) != evidence.get("sha256")
                or not isinstance(evidence.get("audit_reference"), str) or not evidence["audit_reference"].strip()):
            raise ValueError("source layout original-image evidence hash/reference mismatch")
        clean = copy.deepcopy(item)
        clean["breaks"] = sorted(boundaries, key=lambda b: b["offset"])
        clean["evidence"]["path"] = str(image)
        validated.append(clean)
        ids.add(eid)
        sources.add(sid)
    receipt = dict(schema="v060_source_layout_v1", manifest_path=str(path), manifest_sha256=expected_sha256.lower(),
        parent_input_digest=manifest.get("parent_input_digest"), pdf_sha256=manifest.get("pdf_sha256"), items=validated)
    _validate_sources(document, receipt, document["blocks"])
    return receipt


def verify_layout(document, receipt, blocks=None):
    if digest(Path(receipt["manifest_path"]).read_bytes()) != receipt["manifest_sha256"]:
        raise ValueError("source layout manifest changed during conversion")
    for item in receipt["items"]:
        if digest(Path(item["evidence"]["path"]).read_bytes()) != item["evidence"]["sha256"]:
            raise ValueError("source layout image evidence changed during conversion")
    if receipt != load_layout(document, receipt["manifest_path"], receipt["manifest_sha256"]):
        raise ValueError("source layout receipt differs from its bound evidence manifest")
    _validate_sources(document, receipt, document["blocks"] if blocks is None else blocks)


def attach_layout(document, prepared, receipt):
    """Attach manual layout after text review/recomputation, retaining all source text."""
    if prepared.get("source_layout"):
        raise ValueError("source layout was already applied to this plan")
    verify_layout(document, receipt, prepared["blocks"])
    result = copy.deepcopy(prepared)
    by_id = {b["source_id"]: b for b in result["blocks"]}
    for item in receipt["items"]:
        block = by_id[item["source_id"]]
        if block.get("role") != "body" or block.get("omitted") or block.get("footnote"):
            raise ValueError("source layout cannot override a protected/omitted source role")
        block["within_source_paragraph_breaks"] = copy.deepcopy(item["breaks"])
        result["operations"].append(dict(op="runtime_source_paragraph_breaks" if item["origin"] == "runtime_model"
            else "manual_source_paragraph_breaks", origin=item["origin"],
            source_id=item["source_id"], evidence_id=item["evidence_id"], breaks=item["breaks"],
            source_text_sha256=item["source_text_sha256"], manifest_sha256=receipt["manifest_sha256"]))
    result["source_layout"] = copy.deepcopy(receipt)
    result["stats"]["manual_within_source_paragraph_breaks"] = sum(len(item["breaks"]) for item in receipt["items"] if item["origin"] != "runtime_model")
    result["stats"]["runtime_within_source_paragraph_breaks"] = sum(len(item["breaks"]) for item in receipt["items"] if item["origin"] == "runtime_model")
    result["stats"]["operations"] = len(result["operations"])
    return result


def _layout_text(block, existing, boundaries):
    """Map raw-source whitespace through note substitutions and literal escaping."""
    refs = block.get("note_ref_spans", [])
    canonical = inline(_note_text(dict(block, display_text=block["text"])))
    compact = lambda value: re.sub(r"\s", "", value)
    if compact(canonical) != compact(existing):
        raise ValueError("source layout projection differs beyond whitespace before layout")
    positions = [i for i, char in enumerate(existing) if not char.isspace()]
    gaps = []
    for boundary in boundaries:
        offset = boundary["offset"]
        projected = offset
        for ref in refs:
            if ref["start"] < offset < ref["end"]:
                raise ValueError("source layout break intersects footnote marker mapping")
            if ref["end"] <= offset:
                projected += len("[^" + ref["note_id"] + "]") - (ref["end"] - ref["start"])
        raw_noted = _note_text(dict(block, display_text=block["text"]))
        if raw_noted[projected:projected+1] != "\n":
            raise ValueError("source layout newline was lost in inline marker mapping")
        prefix = inline(raw_noted[:projected])
        if not canonical.startswith(prefix + "\n"):
            raise ValueError("source layout break does not map to a complete escaped literal boundary")
        count = len(compact(prefix))
        if not 0 < count < len(positions):
            raise ValueError("source layout requires visible text on both sides")
        start, end = positions[count - 1] + 1, positions[count]
        gap = existing[start:end]
        if gap.strip() or re.search(r"\n[ \t]*\n", gap) or (start, end) in gaps:
            raise ValueError("source layout whitespace boundary is duplicated or already a paragraph break")
        gaps.append((start, end))
    result = existing
    for start, end in sorted(gaps, reverse=True):
        result = result[:start] + "\n\n" + result[end:]
    if compact(result) != compact(existing):
        raise ValueError("source layout changed rendered non-whitespace characters")
    return result, gaps


def apply_projection(document, prepared, markdown, ledger):
    receipt = prepared.get("source_layout")
    if not receipt:
        return markdown, ledger
    verify_layout(document, receipt, prepared["blocks"])
    blocks = {b["source_id"]: b for b in prepared["blocks"]}
    rows = {b["source_id"]: b for b in ledger["blocks"]}
    original_order = [row["source_id"] for row in ledger["blocks"]]
    for item in receipt["items"]:
        sid = item["source_id"]
        row, block = rows[sid], blocks[sid]
        if row["role"] != "body" or row.get("disposition") != "rendered":
            raise ValueError("source layout cannot render a protected/non-body projection")
        start, end = row["span"]
        before = markdown[start:end]
        if digest(before) != row["rendered_sha256"]:
            raise ValueError("source layout source projection hash mismatch")
        folio=row.get('embedded_printed_folio')
        breaks=item['breaks']
        if folio:
            limit=len(block['text'])-len(folio['literal_suffix'])
            block=dict(block,text=block['text'][:limit])
            breaks=[b for b in breaks if b['offset']<limit]
        rendered, gaps = _layout_text(block, before, breaks)
        delta = len(rendered) - len(before)
        for other in ledger["blocks"]:
            if other is row or "span" not in other:
                continue
            a, b = other["span"]
            if max(a, start) < min(b, end):
                raise ValueError("source layout projection overlaps another source")
            if a >= end:
                other["span"] = [a + delta, b + delta]
        markdown = markdown[:start] + rendered + markdown[end:]
        row.update(span=[start, start + len(rendered)], rendered_sha256=digest(rendered),
            rendered_before_layout_sha256=digest(before), origin=row.get("origin", "mineru_original"),
            source_layout=dict(origin=item["origin"], reviewer=item["reviewer"], evidence_id=item["evidence_id"],
                evidence=item["evidence"], source_text_sha256=item["source_text_sha256"], breaks=item["breaks"],
                rendered_whitespace_gaps=[list(gap) for gap in gaps], parent_input_digest=receipt["parent_input_digest"],
                manifest_sha256=receipt["manifest_sha256"]))
        if item["origin"] == "runtime_model":
            row["source_layout"]["runtime_provenance"] = item["runtime_provenance"]
    if original_order != [row["source_id"] for row in ledger["blocks"]]:
        raise ValueError("source layout changed projection source order")
    for row in ledger["blocks"]:
        if "span" in row:
            a, b = row["span"]
            if digest(markdown[a:b]) != row["rendered_sha256"]:
                raise ValueError("source layout final projection span/hash mismatch")
    ledger.update(contract="v060_evidence_layout_projection_v1", source_layout_manifest_sha256=receipt["manifest_sha256"],
        source_layout_parent_input_digest=receipt["parent_input_digest"],
        manual_layout_sources=sum(i["origin"] != "runtime_model" for i in receipt["items"]),
        manual_layout_breaks=sum(len(i["breaks"]) for i in receipt["items"] if i["origin"] != "runtime_model"),
        runtime_model_layout_sources=sum(i["origin"] == "runtime_model" for i in receipt["items"]),
        runtime_model_layout_breaks=sum(len(i["breaks"]) for i in receipt["items"] if i["origin"] == "runtime_model"),
        markdown_sha256=digest(markdown))
    return markdown, ledger
