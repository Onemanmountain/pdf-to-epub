"""One local-first production path, with explicit external review budgets."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import time

from . import __version__
from .document import digest, directory_lock, load_document, save_json
from .export import export_book
from .local import prepare
from .paragraphs import inherit
from .review import run_review


def _after_review(document, initial, reviewed):
    """Recompute derived offsets after edits; retain explicit reviewed structure."""
    changed = copy.deepcopy(document)
    edits = {b["source_id"]: b for b in reviewed["blocks"]}
    changed["blocks"] = [dict(b, text=edits[b["source_id"]]["text"]) for b in document["blocks"]]
    overrides = {}
    for op in reviewed["operations"]:
        if op["kind"] == "review_structure":
            block = overrides.setdefault(op["source_id"], {})
            block[op["field"]] = op["new"]
            if op["field"] == "omitted" and op["new"]:
                block["omission_reason"] = edits[op["source_id"]].get("omission_reason", "reviewed running furniture")
    result = inherit(changed, prepare(changed, structure_overrides=overrides),
                     protected_join_sources={sid for sid, fields in overrides.items() if 'join_previous' in fields})
    result["reviewed_text_hashes"] = {sid: digest(b["text"]) for sid, b in edits.items()
                                      if any(op["kind"] == "review_text" and op["source_id"] == sid for op in reviewed["operations"])}
    result["operations"] += reviewed["operations"]
    return result


def run(folder, outdir, **options):
    document = load_document(folder, options.get('pdf'))
    out = Path(outdir).resolve()
    source_root = Path(document['input_folder']).resolve()
    if out == source_root or source_root.is_relative_to(out) or out.is_relative_to(source_root):
        raise ValueError('output must be separate from original parser inputs')
    # Protect export and the job receipt as well as the paid-request ledger.
    with directory_lock(out, '.job.lock'):
        return _run(document, folder, out, **options)


def _run(document, folder, out, *, title, author="", pdf=None, callback=None, model="offline",
        max_calls=0, max_output_tokens=0, max_input_tokens=None, per_call_output_tokens=2048,
        sample_pages=3, seed=0, make_epub=True, manual_decisions=None, image_loader=None, task_ids=None,
        review_pages=(), review_boundaries=()):
    started = time.monotonic()
    receipt_path = out / "job.json"
    identity = dict(contract="local_first_job_v1", input_digest=document["input_digest"], title=title, author=author)
    if receipt_path.exists():
        existing = json.loads(receipt_path.read_text(encoding="utf-8"))
        if existing.get("identity") != identity:
            raise ValueError("output directory belongs to different inputs or metadata")
    elif any(p.name != '.job.lock' for p in out.iterdir()):
        raise ValueError("output directory has no valid job receipt")
    report = dict(version=__version__, identity=identity, status="running", package_verified=False,
                  original_image_transcription_verified=False, model=model, stages={})
    save_json(receipt_path, report)
    try:
        stage_start = time.monotonic()
        local = inherit(document, prepare(document))
        save_json(out / "local-plan.json", local)
        report["stages"]["local"] = dict(**local["stats"], elapsed_seconds=time.monotonic() - stage_start)
        reviewed = run_review(document, local, out / "review", callback=callback, model=model,
                              max_calls=max_calls, max_output_tokens=max_output_tokens,
                              max_input_tokens=max_input_tokens, per_call_output_tokens=per_call_output_tokens,
                              sample_pages=sample_pages, seed=seed, manual_decisions=manual_decisions,
                              image_loader=image_loader, task_ids=task_ids,
                              review_pages=review_pages, review_boundaries=review_boundaries)
        report["stages"]["review"] = reviewed["stats"]
        prepared = _after_review(document, local, reviewed) if reviewed["operations"] else local
        save_json(out / "final-plan.json", prepared)
        stage_start = time.monotonic()
        output = export_book(document, prepared, out / "output", title=title, author=author, make_epub=make_epub)
        report["stages"]["export"] = dict(output, elapsed_seconds=time.monotonic() - stage_start)
        if load_document(folder, pdf)["input_digest"] != document["input_digest"]:
            raise ValueError("original inputs changed during conversion")
        pending = list(reviewed["pending"])
        original_issues = {i['issue_id'] for i in local['issues']}
        # A valid character patch can expose another problem (for example an
        # unmatched note marker). Its evidence has not yet been reviewed.
        pending.extend(dict(**issue, status="new_after_review") for issue in prepared['issues']
                       if issue['issue_id'] not in original_issues)
        report.update(status="complete_with_review_pending" if pending else "complete",
                      package_verified=output["package_verified"], outputs=output,
                      pending_review=pending, expansion_proposals=reviewed["expansion_proposals"],
                      residual_risk="Unflagged plausible OCR name/number/homograph errors may remain; no whole-book glyph verification is claimed.")
    except Exception as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        report["elapsed_seconds"] = time.monotonic() - started
        save_json(receipt_path, report)
    return report
