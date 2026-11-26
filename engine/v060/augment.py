"""Evidence-bound source additions; retain parser originals and explicit origins."""
import copy
import json
import math
from pathlib import Path
import re

from engine.v050.document import canonical, digest

ORIGINS = {"manual_original_image", "assistant_visual_review/manual_original_image"}


def augment(document, manifest_path, expected_sha256):
    path = Path(manifest_path).resolve()
    payload = path.read_bytes()
    if not expected_sha256 or digest(payload) != expected_sha256.lower():
        raise ValueError("augmentation manifest hash mismatch")
    manifest = json.loads(payload)
    runtime = manifest.get("schema") == "v060_runtime_augmentation_v1"
    previous = document.get("augmentation")
    parent = previous["parent_input_digest"] if previous else document["input_digest"]
    if previous and (not runtime or previous.get("runtime_model_source_count", 0)):
        raise ValueError("augmentation cannot be applied twice")
    if (manifest.get("schema") not in {"v060_manual_augmentation_v1", "v060_runtime_augmentation_v1"}
            or manifest.get("parent_input_digest") != parent
            or runtime and manifest.get("base_input_digest") != document["input_digest"]
            or manifest.get("pdf_sha256") != document["input_hashes"]["pdf"]):
        raise ValueError("augmentation original input/PDF identity mismatch")
    items = manifest.get("items")
    if not isinstance(items, list) or (not runtime and len(items) != 4):
        raise ValueError("this authorized augmentation run requires exactly four evidence items")
    if runtime and not 1 <= len(items) <= 4096:
        raise ValueError("runtime augmentation must contain bounded evidence items")
    originals = document["blocks"]
    by_id = {b["source_id"]: b for b in originals}
    seen, slots, additions, evidence_files = set(), set(), [], {}
    for item in items:
        eid = item.get("evidence_id")
        page, box, literal = item.get("physical_page"), item.get("bbox"), item.get("literal")
        if (not isinstance(eid, str) or not eid.strip() or eid in seen
                or item.get("origin") not in ({"runtime_model"} if runtime else ORIGINS)
                or not isinstance(item.get("reviewer"), str) or not item["reviewer"].strip()):
            raise ValueError("missing/duplicate evidence identity or manual provenance")
        seen.add(eid)
        if type(page) is not int or not 1 <= page <= document["page_count"]:
            raise ValueError("augmentation physical page invalid")
        if (not isinstance(box, list) or len(box) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
                or not 0 <= box[0] < box[2] <= 1 or not 0 <= box[1] < box[3] <= 1):
            raise ValueError("augmentation bbox invalid")
        if (not isinstance(literal, str) or not literal.strip() or len(literal) > 200
                or re.search(r"[<>\r\n]|!\[|\]\(|[\x00-\x1f]", literal)):
            raise ValueError("augmentation must be one bounded plain-text literal")
        evidence = item.get("evidence", {})
        image = Path(evidence.get("path", ""))
        image = image if image.is_absolute() else path.parent / image
        image = image.resolve()
        if (not image.is_file() or digest(image.read_bytes()) != evidence.get("sha256")
                or not isinstance(evidence.get("audit_reference"), str) or not evidence["audit_reference"].strip()):
            raise ValueError("augmentation original-image evidence hash/reference mismatch")
        evidence_files[str(image)] = evidence["sha256"]
        anchors = item.get("anchors", {})
        resolved = {}
        for side in ("after", "before"):
            anchor = anchors.get(side)
            if anchor is None and ((side == "before" and item.get("page_end") is True)
                                   or runtime and side == "after" and item.get("page_start") is True):
                resolved[side] = None
                continue
            if not isinstance(anchor, dict) or anchor.get("source_id") not in by_id:
                raise ValueError("augmentation anchor missing")
            source = by_id[anchor["source_id"]]
            if source["page"] != page - 1 or digest(source["text"]) != anchor.get("text_sha256"):
                raise ValueError("augmentation anchor page/text mismatch")
            resolved[side] = source
        left, right = resolved["after"], resolved["before"]
        same_page = [b for b in originals if b["page"] == page - 1]
        index = same_page.index(left) if left is not None else -1
        next_same_page = same_page[index + 1] if index + 1 < len(same_page) else None
        if next_same_page is not right:
            raise ValueError("augmentation anchors are not adjacent/page-end")
        slot = (page, left["source_id"] if left else None, right["source_id"] if right else None)
        if slot in slots:
            raise ValueError("multiple additions in one slot require a separately authorized order contract")
        slots.add(slot)
        relation = item.get("relation", {})
        if relation.get("kind") not in {"continue", "independent"}:
            raise ValueError("augmentation relation must be explicit")
        if relation["kind"] == "continue" and (left is None or relation.get("anchor_source_id") != left["source_id"]
                                                or relation.get("separator") not in {"", " "}):
            raise ValueError("augmentation continuation anchor/separator invalid")
        order = ((left["order"] + right["order"]) / 2 if left and right
                 else left["order"] + .5 if left else right["order"] - .5 if right else 0)
        sid = digest(canonical([document["input_digest"], expected_sha256.lower(), eid]))
        if sid in by_id:
            raise ValueError("augmentation source identity collision")
        additions.append(dict(source_id=sid, page=page - 1, order=order, kind="text", text=literal,
            bbox=box, level=None, continues_prev=False, raw={}, origin=item["origin"], evidence_id=eid,
            reviewer=item["reviewer"], evidence=dict(evidence, path=str(image)), relation=relation,
            derived_order=True, parent_input_digest=parent))
        if runtime:
            additions[-1]["runtime_provenance"] = copy.deepcopy(item.get("runtime_provenance", {}))
    result = copy.deepcopy(document)
    result["blocks"] = sorted(result["blocks"] + additions, key=lambda b: (b["page"], b["order"]))
    if [b for b in result["blocks"] if b["source_id"] in by_id] != originals:
        raise ValueError("augmentation changed original source data/order")
    info = dict(manifest_path=str(path), manifest_sha256=expected_sha256.lower(),
        parent_input_digest=parent, evidence_files=dict(previous.get("evidence_files", {}) if previous else {}, **evidence_files),
        added_source_ids=(previous["added_source_ids"] if previous else []) + [b["source_id"] for b in additions],
        origin="runtime_model" if runtime and not previous else "mixed" if runtime else "manual_original_image",
        count=(previous["count"] if previous else 0) + len(additions))
    if runtime:
        info.update(manual_source_count=previous.get("manual_source_count", previous["count"]) if previous else 0,
                    runtime_model_source_count=len(additions),
                    manifests=(previous.get("manifests", [dict(path=previous["manifest_path"], sha256=previous["manifest_sha256"])]) if previous else [])
                              + [dict(path=str(path), sha256=expected_sha256.lower())])
    result["augmentation"] = info
    result["input_digest"] = digest(canonical([document["input_digest"], expected_sha256.lower()]))
    return result


def verify_augmentation(document):
    info = document.get("augmentation")
    if not info:
        return
    if digest(Path(info["manifest_path"]).read_bytes()) != info["manifest_sha256"]:
        raise ValueError("augmentation manifest changed during conversion")
    for manifest in info.get("manifests", []):
        if digest(Path(manifest["path"]).read_bytes()) != manifest["sha256"]:
            raise ValueError("augmentation parent manifest changed during conversion")
    for path, expected in info["evidence_files"].items():
        if digest(Path(path).read_bytes()) != expected:
            raise ValueError("augmentation image evidence changed during conversion")
