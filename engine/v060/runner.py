"""Explicit v060 orchestration reusing v050 input, review and export contracts."""
from __future__ import annotations

import copy
from collections import Counter
import hashlib
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import shutil
import sys
import time
from typing import Any

from engine import epub_content, epub_package, qc  # actual packaging dependencies, inventoried before execution
from engine.v050.document import canonical, digest, directory_lock, load_document, save_json
from engine.v050.export import configure_pandoc
from engine.v050.review import run_review, _stats, plan_tasks, _requested_scopes, _same_scope, _visible_blocks
from .export import export_book
from .augment import augment, verify_augmentation
from .history import replay
from .layout import load_layout, attach_layout, verify_layout
from .runtime_review import RuntimeProtocol, FURNITURE_POLICY
from . import __version__
from .local import normalize_passes, prepare
from .visual_candidates import detect, nominate
from .phrase_loops import record_loops
from .reporting import classify_findings, write_findings
from .toc_planner import plan_book_toc
from .text_screen import screen_book_text, verify_screen_findings


TOC_OUTPUT_TOKENS = 8192


def _emit_stage(message):
    """Stream human-readable stage progress to stderr without polluting stdout JSON."""
    try:
        sys.stderr.write(f"[stage] {message}\n")
        sys.stderr.flush()
    except OSError:
        pass


def _file_digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def dependency_inventory():
    """Hash loaded project and relevant third-party modules, including native bindings."""
    root = Path(__file__).resolve().parents[2]
    files = {}
    for name, module in list(sys.modules.items()):
        if not (name == "engine" or name.startswith(("engine.", "pymupdf", "markdown_it", "mdurl", "PIL"))):
            continue
        source = getattr(module, "__file__", None)
        if not source:
            continue
        path = Path(source).resolve()
        if path.suffix == ".pyc" and path.with_suffix(".py").is_file():
            path = path.with_suffix(".py")
        if path.is_file():
            key = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
            files[key] = dict(path=str(path), sha256=_file_digest(path))
    # CLI executes as __main__, and the comparison script is an executable input too.
    for path in [*Path(__file__).parent.glob("*.py"), root / "scripts" / "v060_compare.py"]:
        if path.is_file():
            files[path.relative_to(root).as_posix()] = dict(path=str(path), sha256=_file_digest(path))
    return dict(files=files, python=dict(executable=sys.executable, version=sys.version,
        executable_sha256=_file_digest(sys.executable)),
        packages={name: importlib.metadata.version(name) for name in ("PyMuPDF", "markdown-it-py", "mdurl", "Pillow")})


def _implementation_update(previous, current):
    """Allow only SHA changes of identically located v050/v060 Python files."""
    old, new = copy.deepcopy(previous), copy.deepcopy(current)
    old_files = old.get("dependencies", {}).get("files", {})
    new_files = new.get("dependencies", {}).get("files", {})
    if set(old_files) != set(new_files):
        raise ValueError("implementation update cannot change dependency paths or keys")
    changes = []
    for name in old_files:
        before, after = old_files[name], new_files[name]
        if before == after:
            continue
        if (not name.startswith(("engine/v050/", "engine/v060/")) or not name.endswith(".py")
                or set(before) != set(after) or "sha256" not in before
                or {k:v for k,v in before.items() if k != "sha256"} != {k:v for k,v in after.items() if k != "sha256"}):
            raise ValueError("implementation update only permits project Python source hash changes")
        changes.append(dict(path=name, old_sha256=before["sha256"], new_sha256=after["sha256"]))
        after["sha256"] = before["sha256"]
    if old != new or not changes:
        raise ValueError("implementation update requires identical inputs, configuration, budgets, transport and non-code dependencies")
    return changes


def _snapshot_implementation_update(out, artifacts, previous_bytes, previous, current, changes):
    """Commit a durable audit before replacing the current top-level job."""
    artifacts.mkdir()
    snapshot = artifacts / "implementation-update"
    snapshot.mkdir()
    old_job = snapshot / "previous-job.json"
    old_job.write_bytes(previous_bytes)
    originals = {}
    for area in ("units", "attempts"):
        for source in sorted((out / "review" / area).glob("*.json")):
            relative = Path("review") / area / source.name
            target = snapshot / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            originals[relative.as_posix()] = digest(source.read_bytes())
    receipt = dict(schema="v060_implementation_update_v1", no_new_requests=True,
        timestamp_utc=datetime.now(timezone.utc).isoformat(), policy_version=FURNITURE_POLICY,
        previous_job=dict(path=str(old_job), sha256=digest(previous_bytes)),
        previous_identity=previous, current_identity=current, changes=changes,
        original_review_files=originals, snapshot_directory=str(snapshot))
    path = snapshot / "migration.json"
    save_json(path, receipt)
    return dict(path=str(path), sha256=digest(path.read_bytes()), no_new_requests=True,
                previous_identity_sha256=digest(canonical(previous)), changes=changes)


def _after_review(document, passes, reviewed, layout_decisions=None, *, base_structure_overrides=None):
    changed = copy.deepcopy(document)
    edits = {b["source_id"]: b for b in reviewed["blocks"]}
    changed["blocks"] = [dict(b, text=edits.get(b["source_id"], b)["text"]) for b in document["blocks"]]
    overrides = copy.deepcopy(base_structure_overrides or {})
    for block in document["blocks"]:
        if block.get("origin") == "runtime_model":
            overrides.setdefault(block["source_id"], {})["join_previous"] = False
    for op in reviewed["operations"]:
        if op.get("kind") == "review_structure":
            change = overrides.setdefault(op["source_id"], {})
            change[op["field"]] = op["new"]
            if op["field"] == "omitted" and op["new"]:
                change["omission_reason"] = edits[op["source_id"]].get("omission_reason", "image-reviewed furniture")
    result = prepare(changed, passes, structure_overrides=overrides)
    # A missing line explicitly continuing an existing paragraph must not erase
    # that paragraph's already established continuation onto the following page.
    visible = _visible_blocks(result["blocks"])
    for added, following in zip(visible, visible[1:]):
        relation = added.get("relation", {})
        previous = edits.get(following["source_id"], {})
        if (added.get("origin") == "runtime_model" and relation.get("kind") == "continue"
                and added.get("role") == following.get("role") == "body"
                and previous.get("join_previous")
                and previous.get("join_previous_source_id") == relation.get("anchor_source_id")):
            following.update(join_previous=True, join_previous_source_id=added["source_id"],
                             join_separator=previous.get("join_separator", ""))
            result["operations"].append(dict(op="preserve_source_continuation_after_addition", origin="runtime_model",
                source_ids=[added["source_id"], following["source_id"]],
                original_anchor_source_id=relation["anchor_source_id"]))
    result["reviewed_text_hashes"] = {sid: digest(b["text"]) for sid, b in edits.items()
        if any(op.get("kind") == "review_text" and op["source_id"] == sid for op in reviewed["operations"])}
    result["operations"].extend(reviewed["operations"])
    receipt = layout_decisions or reviewed.get("source_layout")
    if receipt:
        result = attach_layout(document, result, receipt)
    return result


def review_costs(usage, initial_calls, transport):
    """Separate local inference from external requests without hiding failed attempts.

    project_api_calls is retained as the historical all-callback counter. New
    callers should use model_calls and the explicit local/external counters.
    """
    transport = transport or {}
    provider = transport.get("provider")
    local = provider == "ollama" and transport.get("locality") == "local"
    external = provider in {"nous", "openai_compat"} or transport.get("adapter") in {
        "engine.v050.review.NousAdapter", "engine.v060.cloud_client.CloudReviewAdapter"}
    calls, new_calls = usage["calls"], usage["calls"] - initial_calls
    return dict(model_calls=calls, new_model_calls=new_calls,
        local_model_calls=calls if local else 0, new_local_model_calls=new_calls if local else 0,
        external_api_calls=calls if external else 0, new_external_api_calls=new_calls if external else 0,
        unclassified_model_calls=0 if local or external else calls,
        project_api_calls=calls, new_project_api_calls=new_calls,
        project_api_calls_definition="Legacy counter of all model requests, including local inference.",
        known_tokens=usage["input_tokens"] + usage["output_tokens"], unknown_usage_calls=usage["unknown_usage_calls"],
        failed_calls=usage["failed_calls"], reserved_output_tokens=usage["reserved_output_tokens"],
        request_duration_seconds=usage["duration_seconds"], unknown_duration_calls=usage["unknown_duration_calls"],
        project_api_cost=0 if local or not calls else "unknown",
        local_compute_cost="unknown" if local and calls else 0)


def _resolve_toc_issues(prepared, events):
    if not events:
        return
    prepared["issues"] = [i for i in prepared["issues"] if i["issue_id"] not in events]
    prepared["operations"].extend(events.values())
    issues = prepared["issues"]
    prepared["stats"].update(issues=len(issues), operations=len(prepared["operations"]),
        issue_kinds=dict(Counter(i["kind"] for i in issues)), issue_severity=dict(Counter(i["severity"] for i in issues)))


def _review_usage(folder):
    """Account for readable receipts even if another receipt cannot be read."""
    paid, errors = [], []
    for path in sorted(folder.glob("*.json")):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            _stats([row], 0)  # Also reject well-formed JSON with an invalid receipt shape.
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            errors.append(dict(file=path.name, error=type(exc).__name__))
        else:
            paid.append(row)
    usage = _stats(paid, 0)
    for key in ("calls", "unknown_usage_calls", "unknown_duration_calls"):
        usage[key] += len(errors)
    return usage, errors


def _toc_costs(costs, stage, new_call, transport):
    planned = int(bool(stage) and stage["status"] != "skipped_no_candidates")
    retries = len(stage.get("transport_retries", ()))
    calls = planned + retries
    new_call = calls if new_call else 0
    raw = stage.get("usage") or {}
    incoming, outgoing = (raw.get(k) for k in ("input_tokens", "output_tokens"))
    tokens = sum(n for n in (incoming, outgoing) if type(n) is int and n >= 0)
    elapsed = stage.get("elapsed_seconds", 0.0)
    failed = retries + int(stage.get("status") in {"call_failed", "invalid_json", "invalid_plan"})
    costs.update(global_toc_calls=calls, new_global_toc_calls=new_call, global_toc_tokens=tokens,
                 global_toc_input_tokens=incoming if calls else 0, global_toc_output_tokens=outgoing if calls else 0,
                 global_toc_elapsed_seconds=elapsed, global_toc_failed_calls=failed, global_toc_retries=retries)
    if not calls:
        return
    # The planner is an external callback unless the caller identifies local inference.
    scope = "local_model" if (transport or {}).get("locality") == "local" else "external_api"
    costs[scope + "_calls"] += calls
    costs["new_" + scope + "_calls"] += new_call
    for key in ("model_calls", "project_api_calls"):
        costs[key] += calls
        costs["new_" + key] += new_call
    costs["known_tokens"] += tokens
    costs["unknown_usage_calls"] += retries + int(incoming is None or outgoing is None)
    costs["request_duration_seconds"] += elapsed
    costs["failed_calls"] += failed
    if scope == "external_api":
        costs["project_api_cost"] = "unknown"
    else:
        costs["local_compute_cost"] = "unknown"


def _screen_costs(costs, name, stage, provider):
    calls = stage['calls']
    usage = stage['usage']
    tokens = usage['total_tokens']
    if tokens is None:
        tokens = (usage['input_tokens'] or 0) + (usage['output_tokens'] or 0)
    costs.update({name + '_calls': calls, name + '_tokens': tokens,
                  name + '_elapsed_seconds': stage['elapsed_seconds']})
    for key in ('model_calls', 'project_api_calls'):
        costs[key] += calls
        costs['new_' + key] += calls
    if provider == 'ollama':
        costs['local_model_calls'] += calls
        costs['new_local_model_calls'] += calls
        if calls:
            costs['local_compute_cost'] = 'unknown'
    elif provider in {'nous', 'openai_compat'}:
        costs['external_api_calls'] += calls
        costs['new_external_api_calls'] += calls
        if calls:
            costs['project_api_cost'] = 'unknown'
    else:
        costs['unclassified_model_calls'] += calls
    costs['known_tokens'] += tokens
    costs['request_duration_seconds'] += stage['duration_seconds']
    costs['unknown_usage_calls'] += usage['unknown_usage_calls']
    costs['failed_calls'] += stage['failed_calls']


def run(folder, outdir, *, title, author="", pdf=None, passes=(), contract,
        make_epub=True, sample_pages=0, seed=0, manual_decisions=None,
        callback=None, model="offline", max_calls=0, max_output_tokens=0, max_input_tokens=None,
        per_call_output_tokens=2048, task_ids=None, review_pages=(), review_boundaries=(), image_loader=None,
        transport_identity=None, augmentation=None, augmentation_sha256=None,
        legacy_dir=None, legacy_manual=None, legacy_seed=None, ingest_receipt=None,
        layout_decisions=None, layout_decisions_sha256=None, runtime_review=True, visual_detection=False,
        resume_implementation_update=False, toc_callback=None, global_toc=False, normalize_punctuation=False,
        max_workers=1, text_screen=False, screen_callback=None, screen_vision_callback=None, screen_config=None):
    """Opt-in local pipeline; external review retains the original explicit budgets."""
    started = time.monotonic()
    use_screen = bool(text_screen and screen_callback is not None and screen_vision_callback is not None
                      and not resume_implementation_update)
    screen_config = {key: (screen_config or {}).get(key, default) for key, default in dict(
        max_workers=max_workers, max_candidates=200, min_confidence='high', chunk_chars=3000, image_max_edge=1200).items()} | {
        key: screen_config[key] for key in ('provider', 'model', 'reasoning_effort', 'base_url', 'endpoint',
                                           'hermes_root', 'hermes_python', 'timeout', 'num_ctx', 'keep_alive')
        if screen_config and key in screen_config}
    out, source_root = Path(outdir).resolve(), Path(folder).resolve()
    if out == source_root or source_root.is_relative_to(out) or out.is_relative_to(source_root):
        raise ValueError("experiment output must be separate from parser inputs")
    with directory_lock(out, ".job.lock"):
        attempts = out / "attempts"
        attempts.mkdir(exist_ok=True)
        number = len(list(attempts.glob("*.json"))) + 1
        initial_paid_calls = _review_usage(out / "review/attempts")[0]["calls"]
        attempt_path = attempts / f"{number:06d}.json"
        artifacts = attempts / f"{number:06d}-artifacts"
        attempt: dict[str, Any] = dict(status="started", started_utc=datetime.now(timezone.utc).isoformat(), artifacts=str(artifacts),
                       invocation=dict(input_folder=str(source_root), title=title, author=author,
                                       passes=list(passes) if not isinstance(passes, str) else passes),
                       costs=dict(new_ocr_calls=0, new_project_api_calls=0, known_tokens=0,
                                  project_api_cost=0, human_review_seconds="unknown",
                                  conversational_reasoning_cost="unknown", historical_ocr_cost="unknown"))
        if ingest_receipt:
            attempt["costs"].update(new_ocr_calls=ingest_receipt.get("new_ocr_calls", "unknown"),
                ingest_elapsed_seconds=ingest_receipt.get("elapsed_seconds", "unknown"),
                ingest_resource_cost=ingest_receipt.get("resource_cost", "unknown"))
        save_json(attempt_path, attempt)
        report, toc_stage, new_toc_call = None, {}, 0
        screen_ledger = {}
        try:
            selected = normalize_passes(passes)
            contract_path = Path(contract).resolve()
            contract_info = dict(path=str(contract_path), sha256=digest(contract_path.read_bytes()))
            if callback is not None and (model == "offline" or max_calls <= 0 or max_output_tokens <= 0 or not transport_identity):
                raise ValueError("review callback requires explicit model, positive budgets and nonsecret transport identity")
            if bool(legacy_dir) != bool(legacy_manual) or legacy_dir and type(legacy_seed) is not int:
                raise ValueError("legacy import requires directory, manual mapping and explicit original seed")
            if bool(layout_decisions) != bool(layout_decisions_sha256):
                raise ValueError("source layout requires a manifest and expected hash together")
            original = load_document(folder, pdf)
            layout_receipt = load_layout(original, layout_decisions, layout_decisions_sha256) if layout_decisions else None
            if layout_receipt and any(i["origin"] == "runtime_model" for i in layout_receipt["items"]):
                raise ValueError("external layout manifests cannot claim runtime_model provenance")
            if augmentation and json.loads(Path(augmentation).read_bytes()).get("schema") != "v060_manual_augmentation_v1":
                raise ValueError("external augmentation manifests must use the manual provenance schema")
            document = augment(original, augmentation, augmentation_sha256) if augmentation else original
            saved_scope_path = out / "review/requested-scopes.json"
            if saved_scope_path.exists():
                saved = json.loads(saved_scope_path.read_text(encoding="utf-8"))
                if saved.get("identity") != dict(input_digest=document["input_digest"],
                        pdf_sha256=document["input_hashes"]["pdf"], page_count=document["page_count"]):
                    raise ValueError("saved requested scopes belong to different original inputs")
                review_pages = sorted(set(review_pages) | set(saved["review_pages"]))
                review_boundaries = sorted(set(review_boundaries) | set(saved["review_boundaries"]))
            dependencies = dependency_inventory()
            pandoc = configure_pandoc() if make_epub else None
            if pandoc:
                pandoc["sha256"] = _file_digest(pandoc["path"])
            receipt = out / "job.json"
            previous_bytes = receipt.read_bytes() if receipt.exists() else None
            previous_job = json.loads(previous_bytes) if previous_bytes is not None else {}
            previous_identity = previous_job.get("identity")
            use_toc = bool(global_toc and toc_callback is not None and not resume_implementation_update)
            if resume_implementation_update and previous_identity:
                # Retain the identity of a saved plan without allowing new text requests.
                use_toc = previous_identity["configuration"].get("global_toc", False)
            config: dict[str, Any] = dict(title=title, author=author, passes=list(selected), make_epub=make_epub,
                          visual_detection=visual_detection,
                          sample_pages=sample_pages, seed=seed, model=model, max_calls=max_calls,
                          max_output_tokens=max_output_tokens, max_input_tokens=max_input_tokens,
                          per_call_output_tokens=per_call_output_tokens, task_ids=sorted(task_ids) if task_ids is not None else None,
                          review_pages=sorted(set(review_pages)), review_boundaries=sorted(set(review_boundaries)),
                          transport_identity=transport_identity, augmentation=document.get("augmentation"),
                          source_layout=layout_receipt,
                          runtime_review_schema=RuntimeProtocol.schema if runtime_review else None,
                          legacy=dict(directory=str(Path(legacy_dir).resolve()), manual_sha256=digest(Path(legacy_manual).read_bytes()),
                                      seed=legacy_seed, files={str(p): digest(p.read_bytes()) for p in
                                      [Path(legacy_dir) / name for name in ("job.json", "local-plan.json", "review/review-result.json", "review/requested-scopes.json")]
                                      if p.is_file()}) if legacy_dir else None,
                          ingest_identity=dict(input_folder=ingest_receipt["input_folder"],
                              parse_receipt_sha256=digest(Path(ingest_receipt["parse_receipt"]).read_bytes())) if ingest_receipt else None,
                          manual_decisions_sha256=digest(canonical(manual_decisions or {})))
            if use_toc:
                config["global_toc"] = True
            if normalize_punctuation:
                config["normalize_punctuation"] = True
            if use_screen:
                config['text_screen'] = screen_config
            elif resume_implementation_update and previous_identity and 'text_screen' in previous_identity['configuration']:
                # Replay must not re-run screening or silently overwrite its verified corrections.
                raise ValueError('implementation update replay of text-screened jobs is not supported; use a separate output')
            identity = dict(contract="v060_runtime_pipeline_v1" if runtime_review else "v060_offline_experiment_v1", input_digest=document["input_digest"],
                            input_hashes=document["input_hashes"], acceptance_contract=contract_info,
                            configuration=config, configuration_sha256=digest(canonical(config)),
                            dependencies=dependencies, pandoc=pandoc)
            migration = None
            if type(resume_implementation_update) is not bool:
                raise ValueError("resume_implementation_update must be boolean")
            if previous_bytes is not None:
                if previous_identity != identity:
                    if not resume_implementation_update:
                        raise ValueError("experiment directory identity differs; use a separate variant/configuration directory")
                    changes = _implementation_update(previous_identity, identity)
                    migration = _snapshot_implementation_update(out, artifacts, previous_bytes, previous_identity, identity, changes)
            if not receipt.exists() and any(p.name not in {"attempts", ".job.lock"} for p in out.iterdir()):
                raise ValueError("experiment directory contains unreceipted outputs")
            report = dict(version=__version__, identity=identity, status="running", attempt=number,
                          evaluation_layer="F" if manual_decisions or augmentation or legacy_dir or layout_receipt else "A", stages={},
                          export_scope="Complete supplied MinerU input; visual review is limited to recorded task images, not full-book acceptance.",
                          original_image_transcription_verified=False, package_verified=False)
            if resume_implementation_update:
                report["implementation_update_replay"] = dict(no_new_requests=True, migration=migration)
            report["ingest"] = ingest_receipt or dict(status="cached_input", elapsed_seconds=0,
                new_ocr_calls=0, historical_ocr_cost="unknown")
            artifacts.mkdir(exist_ok=migration is not None)
            report["artifacts"] = dict(directory=str(artifacts), automatic_plan=str(artifacts / "automatic-plan.json"),
                                       final_plan=str(artifacts / "final-plan.json"), review_result=str(artifacts / "review-result.json"))
            save_json(receipt, report)
            save_json(artifacts / "job.json", report)
            _emit_stage(f"确定性版面整理（共 {document['page_count']} 页）...")
            stage = time.monotonic()
            automatic = record_loops(prepare(document, selected))
            local_elapsed = time.monotonic() - stage
            toc_overrides, toc_events, blank_events = {}, {}, {}
            if use_toc:
                toc_path = artifacts / "toc-plan.json"
                saved_toc = previous_job.get("artifacts", {}).get("toc_plan")
                if saved_toc:
                    toc_result = json.loads(Path(saved_toc).read_text(encoding="utf-8"))
                elif resume_implementation_update:
                    raise ValueError("implementation update requires the saved global TOC plan")
                else:
                    _emit_stage("全书目录层级全局规划中...")
                    toc_result = plan_book_toc(document, automatic, toc_callback, title=title, author=author,
                                               max_output_tokens=TOC_OUTPUT_TOKENS)
                    new_toc_call = int(toc_result["report"]["status"] != "skipped_no_candidates")
                    _emit_stage(
                        f"全书目录层级规划完成（{toc_result['report'].get('elapsed_seconds', 0):.1f}s，"
                        f"状态={toc_result['report'].get('status', 'unknown')}）"
                    )
                toc_stage = toc_result["report"]
                report["stages"]["global_toc"] = toc_stage
                save_json(toc_path, toc_result)
                report["artifacts"]["toc_plan"] = str(toc_path)
                save_json(receipt, report)
                stage = time.monotonic()
                toc_overrides = toc_result["overrides"]
                resolved = set(toc_result["resolved_issue_ids"])
                toc_events = {i["issue_id"]: dict(op="global_toc_resolved", origin="global_toc", issue_id=i["issue_id"],
                    page=i["page"], source_ids=i["source_ids"]) for i in automatic["issues"] if i["issue_id"] in resolved}
                if toc_overrides:
                    automatic = record_loops(prepare(document, selected, structure_overrides=toc_overrides))
                _resolve_toc_issues(automatic, toc_events)
            else:
                stage = time.monotonic()
            if visual_detection:
                inventory = detect(document, automatic)
                save_json(artifacts / 'visual-candidates.json', inventory)
                uncompressed = nominate(automatic, inventory, compress_boundaries=False)
                automatic = nominate(automatic, inventory)
                blank_events = {op["issue_id"]: op for op in automatic["operations"]
                                if op.get("op") == "blank_unparsed_page" and op.get("issue_id")}
                def task_counts(plan):
                    tasks = plan_tasks(document, plan, sample_pages, seed, include_low=True,
                                       review_pages=review_pages, review_boundaries=review_boundaries)
                    return dict(Counter(t["kind"] for t in tasks))
                report["queue_compression"] = dict(before=task_counts(uncompressed), after=task_counts(automatic))
            save_json(artifacts / "automatic-plan.json", automatic)
            report["stages"]["local"] = dict(elapsed_seconds=local_elapsed + time.monotonic() - stage, **automatic["stats"])
            history = None
            if legacy_dir:
                stage = time.monotonic()
                history = replay(original, automatic, legacy_dir, legacy_manual, artifacts / "legacy", seed=legacy_seed)
                if history["reviewed"]["operations"]:
                    automatic = _after_review(document, selected, history["reviewed"], base_structure_overrides=toc_overrides)
                    _resolve_toc_issues(automatic, toc_events)
                report["stages"]["legacy"] = dict(elapsed_seconds=time.monotonic() - stage,
                    classification=history["classification"], model_calls=0, historical_human_cost="unknown")
            if layout_receipt:
                automatic = attach_layout(document, automatic, layout_receipt)
                report["stages"]["source_layout"] = dict(origin="manual_original_image",
                    sources=len(layout_receipt["items"]), breaks=sum(len(i["breaks"]) for i in layout_receipt["items"]),
                    manifest_sha256=layout_receipt["manifest_sha256"])
            stage = time.monotonic()
            eligible = set(history["eligible_task_ids"]) if history else set()
            current_tasks = plan_tasks(document, automatic, sample_pages, seed, include_low=True,
                                      review_pages=review_pages, review_boundaries=review_boundaries)
            requested = _requested_scopes(document, automatic["blocks"], review_pages, review_boundaries)
            requested_ids = {task["task_id"] for task in current_tasks if any(_same_scope(task, scope) for scope in requested)}
            current_manual_ids = set(manual_decisions or {})
            if history:
                eligible = {t["task_id"] for t in current_tasks if t["task_id"] in eligible
                            and t["source_ids"] == history["original_tasks"][t["task_id"]]["source_ids"]
                            and t["pages"] == history["original_tasks"][t["task_id"]]["pages"]}
            # New explicit evidence/review instructions take precedence over
            # historical coverage, including uncertain/rejected new responses.
            eligible -= requested_ids | current_manual_ids
            selected_tasks = set(task_ids) if task_ids is not None else None
            transport = transport_identity or {}
            full_queue = bool(transport.get("supports_full_queue")) or (
                transport.get("provider") == "ollama" and transport.get("locality") == "local")
            defer_contents = full_queue and task_ids is None and not history
            if eligible:
                selected_tasks = (selected_tasks if selected_tasks is not None else {t["task_id"] for t in current_tasks
                    if full_queue or t.get("severity") != "low"} | requested_ids | current_manual_ids) - eligible
            runtime = RuntimeProtocol(document, out / "review", layout_receipt) if runtime_review else None
            active_review = callback is not None and not resume_implementation_update
            def _review_progress(done, total, new_calls):
                _emit_stage(f"视觉版面复核进度：{done}/{total}（新增请求 {new_calls} 次）")
            if active_review:
                _emit_stage(f"视觉版面复核中（候选任务 {len(current_tasks)} 项，模型={model}）...")
            reviewed = run_review(document, automatic, out / "review", model=model,
                                  callback=None if resume_implementation_update else callback,
                                  max_calls=max_calls, max_output_tokens=max_output_tokens, max_input_tokens=max_input_tokens,
                                  per_call_output_tokens=per_call_output_tokens, sample_pages=sample_pages, seed=seed,
                                  manual_decisions=manual_decisions, task_ids=selected_tasks, image_loader=image_loader,
                                  review_pages=review_pages, review_boundaries=review_boundaries, protocol=runtime,
                                  preserve_attempt_receipts=resume_implementation_update, local_queue=full_queue,
                                  defer_contents=defer_contents, max_workers=max_workers,
                                  progress=_review_progress if active_review else None)
            reviewed["pending"] = [item for item in reviewed["pending"] if item.get("task_id") not in eligible]
            reviewed["stats"]["pending_units"] = len(reviewed["pending"])
            reviewed["legacy_confirmed_task_ids"] = sorted(eligible)
            runtime_summary = dict(origin="runtime_model", layout_sources=0, layout_breaks=0, added_sources=0, rejected_extensions=0)
            runtime_artifacts = {}
            if runtime is not None:
                document, layout_receipt, runtime_summary, runtime_artifacts, conflicts = runtime.materialize(reviewed, artifacts)
                reviewed["pending"].extend(conflicts)
                reviewed["stats"]["pending_units"] = len(reviewed["pending"])
            runtime_summary.update(ordinary_reviewed_units=sum(d["origin"] == "model" for d in reviewed["decisions"]),
                ordinary_operations=sum(op.get("origin") == "model" for op in reviewed["operations"]),
                derived_policy_operations=sum(bool(op.get("derived_policy")) for op in reviewed["operations"]),
                furniture_policy_version=FURNITURE_POLICY,
                rejected_units=sum(p["status"] == "rejected" and p.get("origin") == "model" for p in reviewed["pending"]))
            if layout_receipt:
                reviewed["source_layout"] = layout_receipt
            save_json(artifacts / "review-result.json", reviewed)
            report["stages"]["review"] = dict(elapsed_seconds=time.monotonic() - stage, **reviewed["stats"])
            if active_review:
                _emit_stage(
                    f"视觉版面复核完成（{report['stages']['review']['elapsed_seconds']:.1f}s，"
                    f"新增请求 {reviewed['stats'].get('new_calls', 0)} 次）"
                )
            prepared = automatic
            if reviewed["operations"] or runtime_summary["layout_sources"] or runtime_summary["added_sources"]:
                prepared = _after_review(document, selected, reviewed, layout_receipt, base_structure_overrides=toc_overrides)
            if history and reviewed["operations"]:
                combined = dict(blocks=reviewed["blocks"], operations=history["reviewed"]["operations"] + reviewed["operations"])
                prepared = _after_review(document, selected, combined, layout_receipt, base_structure_overrides=toc_overrides)
            if prepared is not automatic:
                _resolve_toc_issues(prepared, toc_events | blank_events)
            seen_issues = {issue['issue_id'] for issue in automatic['issues']}
            seen_issues.update(raw_id for issue in automatic['issues'] for raw_id in issue.get('raw_loop_issue_ids', []))
            seen_issues.update(op['issue_id'] for op in automatic['operations']
                               if op.get('op') in {'blank_unparsed_page', 'v060_high_confidence_boundary'} and op.get('issue_id'))
            # Recompute the contents-page question after targeted insertions. Reuse the
            # same attempt directory and cumulative budgets for newly detected issues.
            if defer_contents:
                deferred = {p['task_id'] for p in reviewed['pending'] if p['status'] == 'awaiting_final_layout'}
                deferred_pages = {t['page'] for t in current_tasks if t['task_id'] in deferred}
                reviewed['pending'] = [p for p in reviewed['pending'] if p['task_id'] not in deferred]
                fresh = [i for i in prepared['issues'] if i['issue_id'] not in seen_issues or
                         (i['kind'] == 'contents_like_page' and i['page'] in deferred_pages)]
                if fresh:
                    follow_plan = dict(prepared, issues=fresh)
                    follow_tasks = plan_tasks(document, follow_plan, 0, seed, include_low=True)
                    follow_ids = {t['task_id'] for t in follow_tasks}
                    unavailable = any(p['status'] == 'backend_unavailable' for p in reviewed['pending'])
                    follow_active = callback is not None and not resume_implementation_update and not unavailable
                    if follow_active:
                        _emit_stage(f"二次复核版面变动（{len(follow_ids)} 项）...")
                    follow = run_review(document, follow_plan, out / 'review', model=model,
                        callback=None if resume_implementation_update or unavailable else callback,
                        max_calls=max_calls, max_output_tokens=max_output_tokens, max_input_tokens=max_input_tokens,
                        per_call_output_tokens=per_call_output_tokens, sample_pages=0, seed=seed,
                        task_ids=follow_ids, image_loader=image_loader, local_queue=True,
                        protocol=RuntimeProtocol(document, out / "review", layout_receipt),
                        preserve_attempt_receipts=resume_implementation_update, max_workers=max_workers,
                        progress=_review_progress if follow_active else None)
                    for field in ('tasks','decisions','pending','operations','expansion_proposals'):
                        reviewed[field].extend(x for x in follow[field] if x['task_id'] in follow_ids)
                    reviewed['blocks'] = follow['blocks']
                    if follow['operations']:
                        prepared = _after_review(document, selected, reviewed, layout_receipt, base_structure_overrides=toc_overrides)
                        _resolve_toc_issues(prepared, toc_events | blank_events)
                    for field in ('calls','failed_calls','duration_seconds','reserved_output_tokens','input_tokens','output_tokens','estimated_input_tokens','unknown_usage_calls'):
                        if field in follow['stats']: reviewed['stats'][field] = follow['stats'][field]
                    for field in ('new_calls','cache_hits','confirmed_units'):
                        reviewed['stats'][field] += follow['stats'][field]
                    reviewed['stats']['selected_units'] += len(follow_ids) - len(deferred)
                    seen_issues.update(i['issue_id'] for i in fresh)
                reviewed['stats'].update(reviewed_units=len(reviewed['decisions']),pending_units=len(reviewed['pending']))
                runtime_summary.update(ordinary_reviewed_units=sum(d['origin']=='model' for d in reviewed['decisions']),
                    ordinary_operations=sum(op.get('origin')=='model' for op in reviewed['operations']))
                report['stages']['review'] = dict(elapsed_seconds=time.monotonic()-stage, **reviewed['stats'])
                save_json(artifacts/'review-result.json',reviewed)
                save_json(out/'review/review-result.json',reviewed)
            if visual_detection:
                prepared['embedded_folios']={f['source_id']:f for f in inventory.get('embedded_folios',[])}
            if use_screen:
                stage = time.monotonic()
                def _screen_progress(kind, done, total):
                    if kind == 'start':
                        _emit_stage(f"全书文本异常筛查中（共 {total} 块）...")
                    else:
                        _emit_stage(f"全书文本异常筛查进度：{done}/{total} 块")
                screen = screen_book_text(document, prepared, screen_callback, progress=_screen_progress, **{key: screen_config[key] for key in (
                    'max_workers', 'max_candidates', 'min_confidence', 'chunk_chars')})
                screen_ledger['text_screen'] = (screen['report'], screen_config.get('provider'))
                screen_path = artifacts / 'text-screen.json'
                screen_artifact = dict(screen=screen)
                save_json(screen_path, screen_artifact)
                report['artifacts']['text_screen'] = str(screen_path)
                screen_stage = report['stages']['text_screen'] = dict(screen=screen['report'])
                _emit_stage(
                    f"全书文本异常筛查完成（{screen['report'].get('elapsed_seconds', 0):.1f}s，"
                    f"检出 {len(screen['findings'])} 条待原图核验）"
                )
                def _verify_progress(kind, done, total):
                    if kind == 'start' and total > 0:
                        _emit_stage(f"原图微裁片盲读双核验中（共 {total} 项）...")
                    elif kind == 'crop':
                        _emit_stage(f"原图微裁片核验进度：{done}/{total}")
                verified = verify_screen_findings(document, prepared, screen['findings'], screen_vision_callback,
                    max_workers=max_workers, image_max_edge=screen_config['image_max_edge'], confirm_edits=True,
                    progress=_verify_progress)
                screen_ledger['text_screen_vision'] = (verified['report'], transport.get('provider'))
                operations = verified['operations']
                updated = {op['source_id'] for op in operations}
                prepared['blocks'] = verified['blocks']
                prepared.setdefault('reviewed_text_hashes', {}).update({b['source_id']: digest(b['text'])
                    for b in verified['blocks'] if b['source_id'] in updated})
                prepared['operations'].extend(operations)
                prepared['stats']['operations'] = len(prepared['operations'])
                screen_artifact.update(vision={key: verified[key] for key in ('results', 'report', 'operations')})
                save_json(screen_path, screen_artifact)
                screen_stage.update(vision=verified['report'], elapsed_seconds=time.monotonic() - stage)
                _emit_stage(
                    f"原图微裁片核验完成（{verified['report'].get('elapsed_seconds', 0):.1f}s，"
                    f"确认修改 {len(operations)} 处）"
                )
            save_json(artifacts / "final-plan.json", prepared)
            _emit_stage("正在导出 Markdown 与封装 EPUB..." if make_epub else "正在导出 Markdown...")
            stage = time.monotonic()
            output = export_book(document, prepared, artifacts / "output", title=title, author=author, make_epub=make_epub,
                                 normalize_punctuation=normalize_punctuation)
            report["stages"]["export"] = dict(elapsed_seconds=time.monotonic() - stage)
            _emit_stage(f"导出与校验完成（{report['stages']['export']['elapsed_seconds']:.1f}s）")
            # Detect input, actual implementation/dependency or contract changes during a run.
            if load_document(folder, pdf)["input_digest"] != original["input_digest"]:
                raise ValueError("original inputs changed during experiment")
            verify_augmentation(document)
            if layout_receipt:
                verify_layout(document, layout_receipt, prepared["blocks"])
            if history:
                for path, expected in history["evidence_files"].items():
                    if digest(Path(path).read_bytes()) != expected:
                        raise ValueError("legacy original-image evidence changed during conversion")
            if digest(contract_path.read_bytes()) != contract_info["sha256"]:
                raise ValueError("acceptance contract changed during experiment")
            for info in dependencies["files"].values():
                if _file_digest(info["path"]) != info["sha256"]:
                    raise ValueError("actual dependency changed during experiment: " + info["path"])
            if pandoc and _file_digest(pandoc["path"]) != pandoc["sha256"]:
                raise ValueError("Pandoc changed during experiment")
            origins = CounterOrigin(reviewed["decisions"])
            assisted = bool(manual_decisions or augmentation or legacy_dir or layout_decisions)
            model_execution = bool(reviewed["stats"]["calls"] or origins["model"] or
                                   any(s['calls'] for s, _ in screen_ledger.values()) or
                                   toc_stage and toc_stage["status"] != "skipped_no_candidates")
            pending = list(reviewed["pending"])
            if history:
                pending.extend(history["pending"])

            pending.extend(dict(**issue, status="new_after_review") for issue in prepared["issues"]
                           if issue["issue_id"] not in seen_issues)
            findings = classify_findings(pending, reviewed, prepared)
            active_pending = [dict(i["raw"], finding_id=i["finding_id"], category=i["category"])
                              for i in findings["items"] if i["active"]]
            report.update(status="complete_with_review_pending" if active_pending else "complete", outputs=output,
                          pending_review=active_pending, pending_review_raw=pending,
                          review_summary=findings["summary"],
                          review_report=write_findings(findings, artifacts, title),
                          package_verified=output["package_verified"],
                          review_origins=origins, expansion_proposals=reviewed["expansion_proposals"],
                          current_review_origins=origins,
                          historical_manual_units=len(history["classification"]) if history else 0,
                          execution_origin="mixed" if assisted and model_execution else "session_assisted" if assisted
                              else "runtime_model" if model_execution else "local_only",
                          runtime_evidence_summary=runtime_summary, runtime_artifacts=runtime_artifacts,
                          final_input_digest=document["input_digest"],
                          manual_evidence_summary=dict(
                              legacy_classification_counts={status: sum(item["status"] == status for item in history["classification"])
                                  for status in sorted({item["status"] for item in history["classification"]})} if history else {},
                              legacy_operations=len(history["reviewed"]["operations"]) if history else 0,
                              manual_augmentation_sources=document.get("augmentation", {}).get("manual_source_count", document.get("augmentation", {}).get("count", 0)),
                              manual_layout_sources=sum(i["origin"] != "runtime_model" for i in layout_receipt["items"]) if layout_receipt else 0,
                              manual_layout_breaks=sum(len(i["breaks"]) for i in layout_receipt["items"] if i["origin"] != "runtime_model") if layout_receipt else 0,
                              current_manual_review_units=origins["manual"],
                              note="Historical units, legacy operations and new sources are separate denominators; do not sum as reviewed pages or automatic successes."),
                          costs=attempt["costs"],
                          residual_risk="Mechanical export checks are not original-image quality acceptance; omitted source lines remain outside these three local passes.")
            return report
        except BaseException as exc:
            attempt.update(status="interrupted" if not isinstance(exc, Exception) else "failed",
                           error=f"{type(exc).__name__}: {exc}")
            if report is not None:
                report.update(status=attempt["status"], error=attempt["error"])
            raise
        finally:
            usage, ledger_errors = _review_usage(out / "review/attempts")
            attempt["costs"].update(review_costs(usage, initial_paid_calls, transport_identity))
            _toc_costs(attempt["costs"], toc_stage, new_toc_call, transport_identity)
            for name, (screen_stats, provider) in screen_ledger.items():
                _screen_costs(attempt['costs'], name, screen_stats, provider)
            if ledger_errors:
                attempt["review_ledger_errors"] = ledger_errors
            attempt["elapsed_seconds"] = time.monotonic() - started
            if report is not None:
                report["costs"] = attempt["costs"]
                if ledger_errors:
                    report["review_ledger_errors"] = ledger_errors
                report["elapsed_seconds"] = attempt["elapsed_seconds"]
                save_json(out / "job.json", report)
                save_json(artifacts / "job.json", report)
                if attempt["status"] == "started":
                    attempt["status"] = report["status"]
                attempt["identity_sha256"] = digest(canonical(report["identity"]))
                attempt["report"] = report
                attempt["artifact_sha256"] = {p.relative_to(artifacts).as_posix(): digest(p.read_bytes())
                                               for p in artifacts.rglob("*") if p.is_file()}
            save_json(attempt_path, attempt)


def CounterOrigin(decisions):
    return {origin: sum(d["origin"] == origin for d in decisions) for origin in ("manual", "model")}
