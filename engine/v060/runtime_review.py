"""v060 visual response extensions inside the existing bounded review loop.

Models name images and literal anchors. Only the program derives hashes, paths,
source offsets and manifests. This module never makes a model request.
"""
import base64
import copy
import json
from pathlib import Path

from engine.v050.document import canonical, digest, save_json
from engine.v050 import review as shared
from .augment import augment
from .focused_review import FACSIMILE_ANSWERS, missing_line_match
from .layout import load_layout, attach_layout, _parent_digest
from .printed_layout import heading_evidence, intra_block_break_evidence

SCHEMA = "targeted_review_v060_runtime_1"
MAX_LAYOUT_BREAKS = 8
MAX_ADDITIONS = 4
FURNITURE_POLICY = "v060_nominated_running_role_omission_v1"


def _json(value):
    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate runtime response JSON key")
            result[key] = item
        return result
    return json.loads(value, object_pairs_hook=unique) if isinstance(value, str) else copy.deepcopy(value)


def _save_manifest(path, value):
    save_json(path, value)
    return digest(path.read_bytes())


def _merge_layouts(items):
    """Give the layout reader one item per source without losing image proofs."""
    merged = {}
    for item in items:
        sid = item['source_id']
        if sid not in merged:
            merged[sid] = copy.deepcopy(item)
            continue
        target = merged[sid]
        target['breaks'].extend(copy.deepcopy(item['breaks']))
        target.setdefault('additional_layout_evidence', []).append(copy.deepcopy(item))
    for item in merged.values():
        item['breaks'].sort(key=lambda b: b['offset'])
    return list(merged.values())


class RuntimeProtocol:
    schema = SCHEMA

    def __init__(self, document, directory, manual_layout=None):
        self.document = document
        self.directory = Path(directory).resolve()
        self.manual_layout = manual_layout
        self.manual_sources = {i["source_id"] for i in (manual_layout or {}).get("items", [])}
        self.seen_breaks = set()
        self.seen_slots = set()

    def prompt(self, task, blocks):
        if task.get("visual_candidates", {}).get("kind") == "facsimile":
            # The OCR can contain megabytes of repetition. Only the original pixels
            # are needed to classify it. The shared review key binds the full context.
            return "Classify the nominated original region.\nREQUEST=" + json.dumps(
                dict(task=task, targets=[]), ensure_ascii=False, separators=(",", ":"))
        prompt = shared._prompt(task, blocks).replace(shared.SCHEMA, SCHEMA, 1)
        prompt = prompt.replace("keys decisions and systemic.", "keys decisions, systemic, source_layouts and source_additions.")
        prompt = prompt.replace("Never invent an unregistered source.", "Use source_additions only for short clearly visible omissions, as specified below.")
        instructions = (
            "\nV060 EXTENSIONS: source_layouts and source_additions are arrays, empty when unnecessary. "
            "They use the SAME supplied images and targets; never inspect or infer other pages. "
            "image_index is the zero-based index in task.image_regions; program binds its actual PNG hash. "
            "Never provide a hash, file path, character offset or invented source ID. "
            "source_layouts: at most 8 total paragraph boundaries, each object exactly "
            '{"source_id":ID,"breaks":[{"before":"exact text immediately left of original newline",'
            '"after":"exact text immediately right of original newline"}],"image_index":0,"reason":"visible paragraph evidence"}. '
            "Each anchor is nonempty single-line <=96 characters and the combined before+newline+after "
            "must occur once in that original source. Layout cannot accompany text edits on that source. "
            "Only ordinary body sources may gain a paragraph boundary; preserve footnote markers. "
            "For layout/addition-only corrections, the ordinary source decisions remain no_change with edits=[] and structure=null. "
            "source_additions: at most 4 missing single lines, each <=200 plain characters; no whole-page transcription. "
            "Each object has physical_page (ONE-based), bbox (normalized ORIGINAL full-page coordinates, inside supplied crop), "
            "literal, image_index, reason, anchors, relation and optional page_start/page_end booleans. "
            'anchors={"after":{"source_id":ID,"literal":"unique exact anchor"},'
            '"before":{"source_id":ID,"literal":"unique exact anchor"}}. '
            "Both anchor sources must be adjacent targets on that page. At page start/end the absent side is null "
            "with page_start/page_end=true; both null only for a page with no registered sources. "
            'relation={"kind":"independent"} or {"kind":"continue","anchor_source_id":AFTER_ID,"separator":"" or " "}. '
            "Continue requires an ordinary body/toc_entry anchor and means append only this exact missing line. "
            "Only add a physically separate, visible missing line at the stated slot. A repeat elsewhere in the page "
            "does not rule out an omission here. Use uncertain/systemic for insufficient evidence. "
            "A systemic finding proposes follow-up only; it never authorizes additional calls.\n"
        )
        head, request = prompt.split("\nREQUEST=", 1)
        return head + instructions + "REQUEST=" + request

    def _evidence(self, task, request, index, bbox, cache_key, attempt_number):
        images = request.get("images")
        if type(index) is not int or not isinstance(images, list) or not 0 <= index < len(images):
            raise ValueError("runtime image_index is outside the original request")
        image = images[index]
        region = task["image_regions"][index]
        crop = image.get("crop_box")
        if image.get("page") != region["page"] or crop != region["crop_box"]:
            raise ValueError("runtime image page/crop differs from nominated request geometry")
        if (not isinstance(bbox, list) or len(bbox) != 4
                or any(type(v) not in (int, float) for v in bbox)
                or not crop[0] <= bbox[0] < bbox[2] <= crop[2]
                or not crop[1] <= bbox[1] < bbox[3] <= crop[3]):
            raise ValueError("runtime evidence bbox is outside the actually sent image crop")
        data = base64.b64decode(image["base64_png"], validate=True)
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("runtime evidence is not an actual PNG")
        import pymupdf
        pix = pymupdf.Pixmap(data)
        if pix.width != image.get("width") or pix.height != image.get("height"):
            raise ValueError("runtime evidence PNG dimensions differ from request")
        image_hash = digest(data)
        path = self.directory / "runtime-evidence" / (image_hash + ".png")
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_bytes() != data:
            raise ValueError("runtime evidence content-addressed path collision")
        path.write_bytes(data)
        provenance = dict(origin="runtime_model", task_id=task["task_id"], cache_key=cache_key,
                          attempt_number=attempt_number, image_index=index, physical_page=image["page"]+1,
                          crop_box=crop, image_sha256=image_hash,
                          request_prompt_sha256=digest(request["prompt"]),
                          pdf_sha256=self.document["input_hashes"]["pdf"])
        return dict(path=str(path), sha256=image_hash, audit_reference=f"runtime request {cache_key} attempt {attempt_number}"), provenance

    def _facsimile(self, payload, task, blocks, request, cache_key, attempt_number):
        if (not isinstance(payload, dict) or set(payload) != {"classification"}
                or payload["classification"] not in FACSIMILE_ANSWERS):
            raise ValueError("invalid local facsimile classification")
        items = task["visual_candidates"]["items"]
        if len(items) != 1 or len(task["pages"]) != 1 or len(request.get("images", [])) != 1:
            raise ValueError("facsimile review requires exactly one region on one page")
        candidate = items[0]
        ids, bbox, page = candidate["source_ids"], candidate["bbox"], task["page"]
        if (not ids or sorted(ids) != sorted(task["source_ids"]) or len(set(ids)) != len(ids)
                or candidate["loop_source_id"] not in ids or task["pages"] != [page]
                or task["image_regions"] != [dict(page=page, crop_box=bbox)]):
            raise ValueError("facsimile target or original image region differs from nomination")
        evidence, provenance = self._evidence(task, request, 0, bbox, cache_key, attempt_number)
        originals = {b["source_id"]: b for b in self.document["blocks"] if b["page"] == page}
        group = [b for b in blocks if b["source_id"] in ids]
        if [b["source_id"] for b in group] != ids:
            raise ValueError("facsimile source sequence differs from reading order")
        hashes = {}
        for block in group:
            sid = block["source_id"]
            original = originals.get(sid)
            box = block.get("bbox")
            if (not original or block.get("omitted") or original["text"] != block["text"]
                    or original.get("bbox") != box or not box
                    or not (bbox[0] <= box[0] < box[2] <= bbox[2] and bbox[1] <= box[1] < box[3] <= bbox[3])):
                raise ValueError("facsimile source changed or lies outside original image region")
            hashes[sid] = digest(block["text"])
        cap = candidate.get("caption_source_id")
        if cap is not None and (cap not in originals or cap in ids):
            raise ValueError("facsimile caption must be a separate source on this page")
        for sid, source in originals.items():
            box = source.get("bbox")
            if sid not in hashes and box and bbox[0] < box[2] and box[0] < bbox[2] and bbox[1] < box[3] and box[1] < bbox[3]:
                raise ValueError("facsimile overlaps a source outside the nominated group")
        answer = payload["classification"]
        observation_only = candidate.get("extent_uncertain") is True
        confirmed = answer == "handwritten_facsimile" and not observation_only
        reason = "Local visual classification of the region: " + answer
        if observation_only:
            reason += ". The source crop proves no complete manuscript boundary; keep the OCR issue open."
        values, systemic = shared._validated(dict(decisions=[dict(source_id=sid, status="no_change" if confirmed else "uncertain",
            edits=[], structure=None, reason=reason) for sid in ids],
            systemic=None), task, blocks)
        extension = dict(origin="runtime_model", response_sha256=digest(canonical(payload)))
        extension["facsimile_observation" if observation_only else "facsimile"] = dict(
            classification=answer, physical_page=page+1, bbox=bbox, source_ids=ids, source_text_sha256=hashes,
            loop_source_id=candidate["loop_source_id"], caption_source_id=cap, evidence=evidence, runtime_provenance=provenance)
        return values, systemic, extension

    def validate(self, response, task, blocks, allowed_omissions, *, request, cache_key, attempt_number):
        payload = _json(response)
        if request.get("prompt") != self.prompt(task, blocks):
            raise ValueError("runtime response is not bound to this exact prompt/context")
        if task.get("visual_candidates", {}).get("kind") == "facsimile":
            return self._facsimile(payload, task, blocks, request, cache_key, attempt_number)
        if (not isinstance(payload, dict) or not {"decisions", "systemic"} <= set(payload)
                or set(payload) - {"decisions", "systemic", "source_layouts", "source_additions"}):
            raise ValueError("unsupported runtime response fields")
        validation = {key: copy.deepcopy(payload[key]) for key in ("decisions", "systemic")}
        derived = {}
        for value in validation.get("decisions", []) if isinstance(validation.get("decisions"), list) else []:
            if not isinstance(value, dict):
                continue
            structure = value.get("structure")
            if (value.get("status") == "edit" and value.get("source_id") in allowed_omissions
                    and isinstance(structure, dict) and structure.get("role") in {"running_header", "running_footer"}
                    and "omitted" not in structure):
                structure["omitted"] = True
                derived[value["source_id"]] = dict(version=FURNITURE_POLICY,
                    source="runtime_model_explicit_role", original_structure=copy.deepcopy(next(
                        v["structure"] for v in payload["decisions"] if v.get("source_id")==value["source_id"])),
                    derived_field="omitted", derived_value=True)
        validation_task = task
        if any(isinstance(v, dict) and v.get("source_id") in allowed_omissions
               and isinstance(v.get("structure"), dict) and v["structure"].get("omitted") is True
               for v in validation.get("decisions", []) if isinstance(validation.get("decisions"), list)):
            # Authorize only already nominated furniture in this full-page task;
            # the shared validator still checks every original source role.
            validation_task = dict(task, kinds=sorted(set(task["kinds"]) | {"runtime_nominated_furniture"}))
        values, systemic = shared._validated(validation, validation_task, blocks, allowed_omissions)
        heading = heading_evidence(task, blocks)
        if (heading and not systemic and not payload.get('source_layouts') and not payload.get('source_additions')
                and all(v['status']=='no_change' for v in values)):
            target = next(v for v in validation['decisions'] if v['source_id']==heading['source_id'])
            target.update(status='edit', structure={'role':heading['role']},
                          reason='Adjacent printed prose and quotation context establish an in-chapter source.')
            values, systemic = shared._validated(validation, validation_task, blocks, allowed_omissions)
            derived[heading['source_id']]=dict(version='embedded_print_role_v1',source='printed_heading_context',
                    model_role='heading',derived_field='role',derived_value=heading['role'],evidence=heading)
        evidence=task.get('printed_boundary',{})
        relation=evidence.get('supported_relation')
        if (relation in ('join','separate') and task['kinds']==['paragraph_boundary']
                and len(values)==2 and not systemic and not payload.get('source_additions') and not payload.get('source_layouts')
                and all(v['status']!='uncertain' and not v['edits'] and not set(v['structure'])-{'join_previous'} for v in values)):
            right=max((b for b in blocks if b['source_id'] in task['source_ids']),key=lambda b:b['page'])
            answer=next(v for v in values if v['source_id']==right['source_id'])
            current=bool(right.get('join_previous'))
            model_join=answer['structure'].get('join_previous',current)
            joined=relation=='join'
            if model_join!=joined:
                override=next(v for v in validation['decisions'] if v['source_id']==right['source_id'])
                override.update(status='edit' if joined!=current else 'no_change',
                                structure={'join_previous':joined} if joined!=current else None,
                                reason='Printed margins and sentence ending support '+relation)
                values, systemic=shared._validated(validation,validation_task,blocks,allowed_omissions)
                derived[right['source_id']]=dict(version='printed_boundary_v1',source='original_page_geometry',
                    model_join=bool(model_join),derived_field='join_previous',derived_value=joined,evidence=evidence)
        for value in values:
            if value["source_id"] in derived:
                value["derived_policy"] = derived[value["source_id"]]
        layouts, additions = payload.get("source_layouts", []), payload.get("source_additions", [])
        if not isinstance(layouts, list) or not isinstance(additions, list) or len(layouts) > MAX_LAYOUT_BREAKS or len(additions) > MAX_ADDITIONS:
            raise ValueError("runtime extension arrays exceed per-response bounds")
        projected = copy.deepcopy(blocks)
        shared._apply(projected, values, task, cache_key, "model")
        by_id = {b["source_id"]: b for b in projected}
        originals = {b["source_id"]: b for b in self.document["blocks"]}
        changed_text = {v["source_id"] for v in values if v["edits"]}
        clean_layouts, clean_additions, vetoes = [], [], []
        accepted, proposed, slots = set(), set(), set()
        total_breaks = 0
        for i, item in enumerate(layouts):
            if not isinstance(item, dict) or set(item) != {"source_id", "breaks", "image_index", "reason"}:
                raise ValueError("invalid runtime layout fields (offsets are program-derived)")
            sid = item["source_id"]
            if sid not in task["source_ids"] or sid in self.manual_sources or sid in changed_text:
                raise ValueError("runtime layout source is outside scope, manual-covered or text-edited")
            source = originals[sid]
            if by_id[sid]["text"] != source["text"] or by_id[sid].get("role") != "body" or by_id[sid].get("omitted"):
                raise ValueError("runtime layout requires unchanged visible original body text")
            boundaries = item["breaks"]
            if not isinstance(boundaries, list) or not boundaries:
                raise ValueError("runtime layout requires literal paragraph anchors")
            total_breaks += len(boundaries)
            if total_breaks > MAX_LAYOUT_BREAKS:
                raise ValueError("runtime response has too many paragraph boundaries")
            evidence, provenance = self._evidence(task, request, item["image_index"], source["bbox"], cache_key, attempt_number)
            if provenance["physical_page"] != source["page"]+1:
                raise ValueError("runtime layout points to another page image")
            reason = self._reason(item)
            clean = []
            for boundary in boundaries:
                if not isinstance(boundary, dict) or set(boundary) != {"before", "after"}:
                    raise ValueError("runtime layout accepts only before/after literals")
                before, after = boundary["before"], boundary["after"]
                if any(not isinstance(v, str) or not v.strip() or len(v)>96 or "\n" in v or "\r" in v for v in (before,after)):
                    raise ValueError("runtime paragraph anchors must be bounded single lines")
                needle = before + "\n" + after
                if source["text"].count(needle) != 1:
                    raise ValueError("runtime paragraph anchors are absent or ambiguous")
                offset = source["text"].index(needle)+len(before)
                key = (sid, offset)
                if key in self.seen_breaks or key in proposed:
                    raise ValueError("duplicate runtime paragraph seam at an original newline offset")
                proposed.add(key)
                seam = dict(offset=offset, before=before, after=after)
                geometry = intra_block_break_evidence(self.document.get('pdf'), source['page'], source, before, after)
                if geometry and geometry.get('contradicts_split') is True:
                    vetoes.append(dict(source_id=sid, boundary=seam, geometry=geometry, model_reason=reason,
                                       evidence=evidence, runtime_provenance=provenance))
                else:
                    clean.append(seam)
                    accepted.add(key)
            if clean:
                clean_layouts.append(dict(evidence_id=f"{cache_key}-layout-{i}", source_id=sid,
                    source_text_sha256=digest(source["text"]), physical_page=source["page"]+1,
                    source_bbox=source["bbox"], breaks=clean, origin="runtime_model", reviewer="runtime_model",
                    reason=reason, evidence=evidence, runtime_provenance=provenance))
        for i, item in enumerate(additions):
            required = {"physical_page", "bbox", "literal", "anchors", "relation", "image_index", "reason"}
            if not isinstance(item, dict) or not required <= set(item) or set(item)-required-{"page_start", "page_end"}:
                raise ValueError("invalid runtime addition fields")
            page = item["physical_page"]
            if type(page) is not int or page-1 not in task["pages"]:
                raise ValueError("runtime addition physical page is outside the authorized task")
            if any(type(item[k]) is not bool for k in ("page_start", "page_end") if k in item):
                raise ValueError("runtime page edge flags must be booleans")
            anchors = item["anchors"]
            if not isinstance(anchors, dict) or set(anchors) != {"after", "before"}:
                raise ValueError("runtime addition requires explicit double anchors")
            clean_anchors = {}
            for side, anchor in anchors.items():
                if anchor is None:
                    clean_anchors[side] = None
                    continue
                if not isinstance(anchor, dict) or set(anchor) != {"source_id", "literal"}:
                    raise ValueError("runtime source anchor requires source_id and unique literal")
                sid, literal = anchor["source_id"], anchor["literal"]
                if sid not in task["source_ids"] or sid not in originals or not isinstance(literal, str) or not literal.strip() or len(literal)>96:
                    raise ValueError("runtime addition anchor is outside source scope")
                source = originals[sid]
                if (source["page"] != page-1 or by_id[sid]["text"] != source["text"]
                        or source["text"].count(literal) != 1 or by_id[sid].get("omitted")):
                    raise ValueError("runtime addition source literal/page is stale or ambiguous")
                clean_anchors[side] = dict(source_id=sid, text_sha256=digest(source["text"]))
            slot = (page, canonical(clean_anchors))
            if slot in slots | self.seen_slots:
                raise ValueError("runtime addition conflicts with another insertion slot")
            literal = item["literal"]
            if not isinstance(literal, str) or not literal.strip():
                raise ValueError("runtime addition is empty")
            relation = item["relation"]
            if not isinstance(relation, dict) or (set(relation) != {"kind"} if relation.get("kind")=="independent"
                    else set(relation) != {"kind", "anchor_source_id", "separator"}):
                raise ValueError("runtime addition relation fields invalid")
            left, right = (by_id[a['source_id']] if a else None for a in (clean_anchors['after'], clean_anchors['before']))
            match = missing_line_match(literal, relation.get('kind'), left['text'] if left else None,
                                       right['text'] if right else None)
            if match:
                raise ValueError("runtime addition duplicates an adjacent seam" if match == 'duplicate'
                                 else "runtime addition uncertain: a short repeated line equals an adjacent source")
            if relation.get("kind") == "continue":
                if not left or left.get("role") not in {"body", "toc_entry"} or left.get("footnote") or "<" in left["text"]:
                    raise ValueError("runtime continuation crosses a protected source")
                # A prefix without its adjoining note marker can be a partial
                # transcription of an existing referenced line, not an addition.
                if any(left['text'][:r['start']].strip() == literal.strip() for r in left.get('note_ref_spans', [])):
                    raise ValueError("runtime continuation uncertain: literal matches a source prefix before a note marker")
            evidence, provenance = self._evidence(task, request, item["image_index"], item["bbox"], cache_key, attempt_number)
            if provenance["physical_page"] != page:
                raise ValueError("runtime addition points to another page image")
            clean_additions.append(dict(evidence_id=f"{cache_key}-addition-{i}", physical_page=page,
                bbox=item["bbox"], literal=literal, anchors=clean_anchors, relation=relation,
                page_start=item.get("page_start", False), page_end=item.get("page_end", False),
                origin="runtime_model", reviewer="runtime_model", reason=self._reason(item),
                evidence=evidence, runtime_provenance=provenance))
            slots.add(slot)
        # Validate the whole response's new projections before the shared loop
        # commits its unit or ordinary text/structure decisions.
        unit_root = self.directory / "runtime-units" / cache_key
        if clean_layouts:
            manifest = self._layout_manifest(_merge_layouts(clean_layouts))
            path = unit_root / "layout.json"
            receipt = load_layout(self.document, path, _save_manifest(path, manifest))
            attach_layout(self.document, dict(blocks=projected, operations=[], stats={}), receipt)
        if clean_additions:
            manifest = self._augmentation_manifest(clean_additions)
            path = unit_root / "augmentation.json"
            augment(self.document, path, _save_manifest(path, manifest))
        self.seen_breaks.update(accepted)
        self.seen_slots.update(slots)
        vetoed_sources = {item['source_id'] for item in vetoes}
        for value in values:
            if value['source_id'] in vetoed_sources and value['status'] == 'no_change':
                value.update(status='uncertain', reason='A proposed paragraph break was vetoed by original printed line geometry.')
        return values, systemic, dict(layouts=clean_layouts, additions=clean_additions, layout_geometry_vetoes=vetoes,
                                     origin="runtime_model", response_sha256=digest(canonical(payload)))

    @staticmethod
    def _reason(item):
        reason = item["reason"]
        if not isinstance(reason, str) or not reason.strip() or len(reason)>1000:
            raise ValueError("runtime extension requires a bounded visible reason")
        return reason

    def _layout_manifest(self, items):
        return dict(schema="v060_source_layout_v1", parent_input_digest=_parent_digest(self.document),
                    pdf_sha256=self.document["input_hashes"]["pdf"], items=items)

    def _augmentation_manifest(self, items):
        return dict(schema="v060_runtime_augmentation_v1", parent_input_digest=_parent_digest(self.document),
                    base_input_digest=self.document["input_digest"],
                    pdf_sha256=self.document["input_hashes"]["pdf"], items=items)

    def materialize(self, reviewed, directory):
        """Revalidate final context and produce bounded, replayable manifests."""
        directory = Path(directory)
        by_id = {b["source_id"]: b for b in reviewed["blocks"]}
        layouts, additions, pending = [], [], []
        candidates = []
        seen = set()
        for decision in reviewed["decisions"]:
            extension = decision.get("extensions", {})
            for veto in extension.get('layout_geometry_vetoes', []):
                pending.append(dict(task_id=decision['task_id'], status='runtime_layout_geometry_veto',
                    source_ids=[veto['source_id']], reason='Original printed lines contradict the proposed paragraph break.',
                    evidence=veto))
            image = extension.get("facsimile")
            if image and image["classification"] == "handwritten_facsimile":
                candidates.append((decision["task_id"], image))
            group_layouts, group_additions = extension.get("layouts", []), extension.get("additions", [])
            try:
                seams = set()
                for item in group_layouts:
                    source = by_id[item["source_id"]]
                    if digest(source["text"]) != item["source_text_sha256"] or source.get("role") != "body" or source.get("omitted"):
                        raise ValueError("runtime layout was invalidated by a later source decision")
                    image_path = Path(item['evidence']['path'])
                    if not image_path.is_file() or digest(image_path.read_bytes()) != item['evidence']['sha256']:
                        raise ValueError("runtime layout image evidence changed before materialization")
                    for seam in item['breaks']:
                        key = (item['source_id'], seam['offset'])
                        if key in seams or key in seen:
                            raise ValueError("runtime layout duplicates a materialized source seam")
                        seams.add(key)
                for item in group_additions:
                    for anchor in item["anchors"].values():
                        if anchor is not None and (digest(by_id[anchor["source_id"]]["text"]) != anchor["text_sha256"] or by_id[anchor["source_id"]].get("omitted")):
                            raise ValueError("runtime addition anchor was invalidated by a later source decision")
                layouts.extend(group_layouts)
                additions.extend(group_additions)
                seen.update(seams)
            except ValueError as exc:
                pending.append(dict(task_id=decision["task_id"], status="runtime_extension_conflict", reason=str(exc),
                                    source_ids=[i["source_id"] for i in group_layouts]))
        document = self.document
        artifacts = {}
        if additions:
            path = directory / "runtime-augmentation.json"
            expected = _save_manifest(path, self._augmentation_manifest(additions))
            document = augment(document, path, expected)
            artifacts["augmentation"] = dict(path=str(path), sha256=expected)
        receipt = self.manual_layout
        layouts = _merge_layouts(layouts)
        if layouts:
            path = directory / "runtime-layout.json"
            items = copy.deepcopy((self.manual_layout or {}).get("items", [])) + layouts
            expected = _save_manifest(path, self._layout_manifest(items))
            receipt = load_layout(document, path, expected)
            artifacts["layout"] = dict(path=str(path), sha256=expected)
        facsimiles = []
        if candidates:
            from .facsimile import validate_scope
            final_blocks = [by_id.get(b["source_id"], b) for b in document["blocks"]]
            covered = {item["source_id"] for item in (receipt or {}).get("items", [])}
            # A validated continuation must retain a text anchor in the EPUB,
            # even when the new line falls just outside the image's source group.
            covered.update(b["relation"]["anchor_source_id"] for b in document["blocks"]
                           if b.get("relation", {}).get("kind") == "continue")
            for task_id, image in candidates:
                ids = set(image["source_ids"])
                if image["caption_source_id"]:
                    ids.add(image["caption_source_id"])
                try:
                    validate_scope(document, final_blocks, image)
                    if ids.intersection(covered):
                        raise ValueError("facsimile conflicts with a text layout, continuation anchor or confirmed region")
                    covered.update(ids)
                    facsimiles.append(image)
                except ValueError as exc:
                    pending.append(dict(task_id=task_id, status="runtime_extension_conflict",
                                        reason=str(exc), source_ids=image["source_ids"]))
        if facsimiles:
            path = directory / "runtime-facsimiles.json"
            manifest = dict(pdf_sha256=document["input_hashes"]["pdf"], items=facsimiles)
            artifacts["facsimiles"] = dict(path=str(path), sha256=_save_manifest(path, manifest))
            document = dict(document, facsimiles=facsimiles)
        # The runner may rebuild its final plan after an unrelated edit. Pass
        # the local receipts forward separately from immutable source blocks.
        boundaries = {sid: b['automatic_boundary'] for sid, b in by_id.items() if b.get('automatic_boundary')}
        if boundaries:
            document = dict(document, automatic_boundaries=boundaries)
        return document, receipt, dict(origin="runtime_model", layout_sources=len(layouts),
            layout_breaks=sum(len(i["breaks"]) for i in layouts), added_sources=len(additions),
            facsimile_regions=len(facsimiles), rejected_extensions=len(pending)), artifacts, pending
