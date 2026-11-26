"""Rebuild the same v050 tasks offline, then validate manual decisions in current structure."""
import copy
import ast
import json
from pathlib import Path
import re

from engine.v050.document import digest, save_json
from engine.v050.review import run_review, plan_tasks, _validated, _apply, FURNITURE
from .local import prepare


def replay(original, current, legacy_dir, manual_path, outdir, *, seed):
    legacy, out = Path(legacy_dir).resolve(), Path(outdir).resolve()
    job_path, local_path = legacy / "job.json", legacy / "local-plan.json"
    result_path, scope_path = legacy / "review/review-result.json", legacy / "review/requested-scopes.json"
    job = json.loads(job_path.read_text(encoding="utf-8"))
    if job["identity"]["input_digest"] != original["input_digest"]:
        raise ValueError("legacy manual original input identity differs")
    old_local = json.loads(local_path.read_text(encoding="utf-8"))
    raw_fields = ("source_id", "page", "order", "kind", "text", "bbox")
    if ([{k: b.get(k) for k in raw_fields} for b in old_local["blocks"]]
            != [{k: b.get(k) for k in raw_fields} for b in original["blocks"]]):
        raise ValueError("legacy source text/location/order differs")
    old_review = json.loads(result_path.read_text(encoding="utf-8"))
    scopes = json.loads(scope_path.read_text(encoding="utf-8")) if scope_path.exists() else {}
    if scopes and (scopes["identity"]["input_digest"] != original["input_digest"]
                   or scopes["identity"]["pdf_sha256"] != original["input_hashes"]["pdf"]):
        raise ValueError("legacy original PDF/scope identity differs")
    manual = json.loads(Path(manual_path).read_text(encoding="utf-8-sig"))
    baseline = prepare(original)
    count = len(old_review["stats"]["sample_pages"])
    options = dict(sample_pages=count, seed=seed, review_pages=scopes.get("review_pages", []),
                   review_boundaries=scopes.get("review_boundaries", []))
    tasks = plan_tasks(original, baseline, include_low=True, **options)
    old_tasks = {t["task_id"]: t for t in old_review["tasks"]}
    envelope = lambda t: {k: t.get(k) for k in ("task_id", "source_ids", "pages", "kind", "image_regions")}
    if any(t["task_id"] not in old_tasks or envelope(t) != envelope(old_tasks[t["task_id"]]) for t in tasks):
        raise ValueError("legacy task reconstruction differs; correct explicit seed/scope is required")
    if set(manual) - {t["task_id"] for t in tasks}:
        raise ValueError("legacy manual contains unknown tasks")
    # Verify every referenced image whose hash was recorded in the old prose.
    # Missing structured evidence is explicitly unresolved, never silently passed.
    accepted, evidence_status = {}, {}
    def image_references(text):
        values = re.findall(r"([A-Za-z]:[\\/][^\r\n;,]*?\.png)\s*(?:[;,]\s*|\(\s*|\s*)(?:SHA256)[= ]+([0-9a-fA-F]{64})", text, re.I)
        if "Images: " in text:
            embedded, _ = json.JSONDecoder().raw_decode(text.split("Images: ", 1)[1])
            if not isinstance(embedded, list) or any(not isinstance(v, dict) or "path" not in v or "sha256" not in v for v in embedded):
                raise ValueError("legacy Images evidence JSON invalid")
            values.extend((v["path"], v["sha256"]) for v in embedded)
        return values

    def cited(text):
        hashes = set(value.lower() for value in re.findall(r"SHA256[= ]+([0-9a-fA-F]{64})", text, re.I))
        hashes.update(value.lower() for _, value in image_references(text))
        for value in re.findall(r"SHA256\s*=\s*(\[[^\]]*\])", text, re.I):
            parsed = ast.literal_eval(value)
            if not isinstance(parsed, list) or any(not isinstance(v, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", v) for v in parsed):
                raise ValueError("legacy image hash list invalid")
            hashes.update(v.lower() for v in parsed)
        return hashes - {original["input_hashes"]["pdf"]}
    desired = set().union(*(cited(value.get("evidence", "")) for value in manual.values()))
    image_index = {}
    # Some historical receipts recorded the frozen image hash without a path.
    # Resolve only by exact bytes inside that same old run, never by page/title.
    for image in sorted(legacy.parent.rglob("*.png")):
        value = digest(image.read_bytes())
        if value in desired and value not in image_index:
            image_index[value] = str(image.resolve())
        if set(image_index) == desired:
            break
    evidence_files = {}
    for tid, value in manual.items():
        text = value.get("evidence", "")
        references = image_references(text)
        reason = None
        hashes = cited(text)
        if not hashes or hashes - set(image_index):
            reason = "legacy evidence has no verifiable original-image file/hash pair"
        for image, expected in references:
            if not Path(image).is_file() or digest(Path(image).read_bytes()) != expected.lower():
                reason = "legacy image evidence file/hash mismatch"
        for value_hash in hashes & set(image_index):
            evidence_files[image_index[value_hash]] = value_hash
        pdf_mentions = re.findall(r"PDF SHA256[= ]+([0-9a-fA-F]{64})", text)
        if any(value.lower() != original["input_hashes"]["pdf"] for value in pdf_mentions):
            reason = "legacy evidence PDF hash mismatch"
        physical = re.findall(r"physical pages?\s*[:=]?\s*(\[[0-9, ]+\]|\d+)", text, re.I)
        task_pages = {p + 1 for p in old_tasks[tid]["pages"]}
        for page_literal in physical:
            pages = json.loads(page_literal) if page_literal.startswith("[") else [int(page_literal)]
            if not set(pages).issubset(task_pages):
                reason = "legacy evidence explicitly contradicts task physical-page scope"
        if reason:
            evidence_status[tid] = dict(status="unresolved", reason=reason)
        else:
            accepted[tid] = value
    verified = run_review(original, baseline, out / "baseline-review", model="offline", max_calls=0,
                          max_output_tokens=0, manual_decisions=accepted, **options)
    blocks, operations, classification = copy.deepcopy(current["blocks"]), [], []
    valid = {d["task_id"]: d for d in verified["decisions"]}
    eligible = []
    for tid in manual:
        if tid in evidence_status:
            classification.append(dict(task_id=tid, **evidence_status[tid]))
            continue
        if tid not in valid:
            classification.append(dict(task_id=tid, status="stale_or_incompatible", reason="v050 original-context validation rejected decision"))
            continue
        task, response = old_tasks[tid], copy.deepcopy(accepted[tid]["response"])
        try:
            lookup = {b["source_id"]: b for b in blocks}
            explicit = any(v["edits"] or v["structure"] for v in response["decisions"])
            satisfied = explicit and all(not v["edits"] and all(lookup[v["source_id"]].get(k) == value
                for k, value in (v["structure"] or {}).items()) for v in response["decisions"])
            # The original validator rightly rejects a redundant edit. Validate
            # its exactly satisfied result as unchanged, retaining the old action.
            for value in response["decisions"]:
                if value["status"] == "edit" and not value["edits"] and all(
                        lookup[value["source_id"]].get(k) == v for k, v in (value["structure"] or {}).items()):
                    value.update(status="no_change", structure=None)
            values, _ = _validated(response, task, blocks,
                {b["source_id"] for b in blocks if b.get("role") in FURNITURE})
            status = "already_satisfied_by_automatic" if satisfied else "applicable" if explicit else "no_change_evidence_retained"
            applied = _apply(blocks, values, task, valid[tid]["cache_key"], "manual")
            for op in applied:
                op["legacy_task_id"] = tid
                op["legacy_source"] = str(legacy)
            operations.extend(applied)
            original_states = {b["source_id"]: b for b in baseline["blocks"]}
            unchanged_context = all(all(original_states[sid].get(k) == lookup[sid].get(k)
                for k in ("text", "role", "level", "omitted", "join_previous")) for sid in task["source_ids"])
            if explicit or unchanged_context:
                eligible.append(tid)
            classification.append(dict(task_id=tid, status=status, origin="manual", operations=len(applied),
                                       reviewer=accepted[tid]["reviewer"], evidence=accepted[tid]["evidence"],
                                       scope_validation="same-input task envelope; explicit physical-page mentions checked when present; other prose scope remains inherited"))
        except ValueError as exc:
            classification.append(dict(task_id=tid, status="manual_override_conflict", reason=str(exc)))
    receipt = dict(identity=dict(original_input_digest=original["input_digest"], seed=seed,
        files={str(p): digest(p.read_bytes()) for p in (job_path, local_path, result_path, Path(manual_path))}),
        classification=classification, verified_stats=verified["stats"], model_calls=0,
        eligible_task_ids=eligible, original_tasks=old_tasks,
        evidence_files=evidence_files,
        reviewed=dict(blocks=blocks, operations=operations),
        pending=[item for item in classification if item["status"] in {"unresolved", "stale_or_incompatible", "manual_override_conflict"}],
        historical_human_cost="unknown")
    save_json(out / "replay.json", receipt)
    return receipt
