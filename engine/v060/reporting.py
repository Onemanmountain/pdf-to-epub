"""Evidence-bound presentation of review findings; never changes book decisions."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from pathlib import Path

from engine.v050.document import save_json


LABELS = {
    "resolved_elsewhere": "已由其他任务处理（旧提示）",
    "duplicate_notice": "重复提示（并入所指记录）",
    "model_rejected": "大模型回答被拒，未完成处理",
    "unreviewed": "尚未大模型复核的疑点",
    "uncertain": "判断仍不确定",
    "review_failed": "处理失败或证据冲突",
    "new_notice": "修改后新增的待核提示",
    "unclassified": "其他未决记录",
}
KINDS = {
    "uncertain_furniture": "页眉页码疑点",
    "paragraph_boundary": "跨页段落关系疑点",
    "contents_like_page": "疑似目录页结构",
    "embedded_heading": "正文引文被当作标题的疑点",
    "dialogue_heading": "对话问句被当作标题的疑点",
    "visual_facsimile": "短语极端循环，需看原图确认是否为手写影印件",
    "ocr_phrase_loop": "OCR 出现短语极端循环",
}
INACTIVE = {"resolved_elsewhere", "duplicate_notice"}


def classify_findings(pending, reviewed, prepared):
    """Keep every raw row, retiring only specifically evidenced stale notices.

    A source overlap or a successful page sample is NOT sufficient to close a
    finding. Furniture needs an applied omission on that exact source, linked
    to a successful decision, and the omission must survive in the final plan.
    Failure records always remain active, even when other tasks overlap them.
    """
    tasks = {t["task_id"]: t for t in reviewed.get("tasks", [])}
    blocks = {b["source_id"]: b for b in prepared.get("blocks", [])}
    decisions = {d["task_id"]: d for d in reviewed.get("decisions", [])}
    items = []
    for index, raw in enumerate(pending, 1):
        task = tasks.get(raw.get("task_id"), raw)
        ids = list(raw.get("source_ids", task.get("source_ids", [])))
        sources = sorted((blocks[s] for s in ids if s in blocks),
                         key=lambda b: (b["page"], b.get("order", 0)))
        kinds = task.get("kinds") or [task.get("kind", "unknown")]
        pages = sorted(set(task.get("pages", [task["page"]] if "page" in task else [])
                           + [b["page"] for b in sources]))
        status = raw.get("status", "unknown")
        if status == "rejected":
            category = "model_rejected" if raw.get("origin") == "model" else "review_failed"
        elif status in {"runtime_extension_conflict", "failed", "stale_or_incompatible", "manual_override_conflict",
                        "previous_failure_or_interruption", "backend_unavailable"}:
            category = "review_failed"
        elif status == "uncertain":
            category = "uncertain"
        elif status == "new_after_review":
            category = "new_notice"
        elif status in {"low_priority_unreviewed", "unreviewed", "offline_unreviewed", "not_selected",
                        "budget_exhausted", "input_estimate_budget_exhausted", "local_review_required"}:
            category = "unreviewed"
        else:
            category = "unclassified"
        evidence = []
        if status in {"already_omitted", "low_priority_unreviewed", "new_after_review"} and kinds == ["uncertain_furniture"] and ids:
            for sid in ids:
                if not blocks.get(sid, {}).get("omitted"):
                    break
                matches = []
                for op in reviewed.get("operations", []):
                    decision = decisions.get(op.get("task_id"), {})
                    if (op.get("kind") == "review_structure" and op.get("source_id") == sid
                            and op.get("field") == "omitted" and op.get("new") is True
                            and op.get("task_id") != raw.get("task_id")
                            and any(d.get("source_id") == sid and d.get("status") == "edit"
                                    and d.get("structure", {}).get("omitted") is True
                                    for d in decision.get("decisions", []))):
                        matches.append(dict(source_id=sid, task_id=op["task_id"],
                                            cache_key=decision.get("cache_key"), origin=decision.get("origin"),
                                            applied_field="omitted", applied_value=True))
                if not matches:
                    break
                evidence.extend(matches)
            else:
                category = "resolved_elsewhere"
        item = dict(finding_id=f"F{index:03d}", raw=deepcopy(raw), task_id=raw.get("task_id"),
                    issue_ids=raw.get("issue_ids", task.get("issue_ids", [raw["issue_id"]] if "issue_id" in raw else [])),
                    kinds=kinds, physical_pages=[p + 1 for p in pages], source_ids=ids,
                    sources=[dict(source_id=b["source_id"], physical_page=b["page"] + 1,
                                  text=b.get("text", ""), omitted=bool(b.get("omitted")),
                                  join_previous=bool(b.get("join_previous"))) for b in sources],
                    missing_source_ids=[s for s in ids if s not in blocks],
                    detection_reason=task.get("reason", ""), original_status=status,
                    category=category, resolution_evidence=evidence if category == "resolved_elsewhere" else [],
                    quality_verdict="not_assessed")
        items.append(item)

    # A contents-like warning describes a page, not one independently reviewed
    # paragraph. After additions, the old page warning may be a strict subset of
    # the new one. Keep the newer/superset warning active; never label it fixed.
    for item in items:
        if (item["category"] not in {"unreviewed", "new_notice"}
                or item["kinds"] != ["contents_like_page"]
                or not item["source_ids"] or item["missing_source_ids"]):
            continue
        same = [other for other in items if other is not item
                and other["category"] in {"unreviewed", "new_notice"}
                and other["kinds"] == item["kinds"] and other["physical_pages"] == item["physical_pages"]
                and not other["missing_source_ids"]]
        candidates = [other for other in same if
                      (set(other["source_ids"]) == set(item["source_ids"]) and other["finding_id"] > item["finding_id"])
                      or (item["kinds"] == ["contents_like_page"]
                          and set(item["source_ids"]) < set(other["source_ids"])
                          and other["original_status"] == "new_after_review")]
        if candidates:
            target = max(candidates, key=lambda v: (len(v["source_ids"]), v["finding_id"]))
            item.update(category="duplicate_notice", duplicate_of=target["finding_id"])
    by_id = {i["finding_id"]: i for i in items}
    for item in items:
        if item["category"] == "duplicate_notice":
            while by_id[item["duplicate_of"]]["category"] == "duplicate_notice":
                item["duplicate_of"] = by_id[item["duplicate_of"]]["duplicate_of"]
        item["active"] = item["category"] not in INACTIVE
        item["category_label"] = LABELS[item["category"]]
        item["explanation"] = {
            "resolved_elsewhere": "原低优先级提示未单独发出请求，但另一个任务已处理同一来源，最终计划保留了该修改。",
            "duplicate_notice": "同页目录提示在补入来源后再次产生；保留范围较完整的一条，旧条目仅作追溯。",
            "unreviewed": "此项尚未完成大模型复核，具体原因见原记录。",
            "model_rejected": "已调用大模型，但回答未通过校验，本项不能据此修改成品。",
            "uncertain": "已有判断仍不足以确定修改，继续保留未决。",
            "review_failed": "处理或证据校验失败，继续保留未决，不能用同页其他成功任务覆盖。",
            "new_notice": "修改后出现新的结构提示，尚无对应的完成证据。",
            "unclassified": "尚无足够信息归档，保留原状态和原因。",
        }[item["category"]]
    counts = Counter(i["category"] for i in items)
    summary = dict(schema="v062_review_summary_v1", raw_count=len(items),
                   active_count=sum(i["active"] for i in items),
                   counts={name: counts[name] for name in LABELS},
                   note="Counts describe workflow findings, not confirmed errors or original-image quality scores.")
    reconciled=[dict(task_id=unit['task_id'], source_id=v['source_id'], **v['derived_policy'])
                for unit in reviewed.get('decisions',[]) for v in unit.get('decisions',[])
                if v.get('derived_policy',{}).get('source')=='original_page_geometry']
    headings=[dict(task_id=unit['task_id'], **v['derived_policy'])
              for unit in reviewed.get('decisions',[]) for v in unit.get('decisions',[])
              if v.get('derived_policy',{}).get('source')=='printed_heading_context']
    return dict(schema="v062_review_findings_v1", summary=summary, items=items,
                printed_boundary_decisions=reconciled, printed_heading_decisions=headings)


def _cell(value):
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "&#124;").replace("\r", "").replace("\n", "<br>")


def render_findings(findings, title):
    summary = findings["summary"]
    lines = [f"# {title}：提示与处理状态", "",
             "页码均为 PDF 物理页码，从 1 开始。原始记录全部保留；提示数不是已确认错误数。",
             "已由其他任务处理只表示修改已应用，不替代原图质量验收。未决项也不自动认定为错误。", "",
             f"原始提示 {summary['raw_count']} 项；当前未决 {summary['active_count']} 项。", "",
             "| 分类 | 数量 |", "|---|---:|"]
    lines.extend(f"| {LABELS[k]} | {n} |" for k, n in summary["counts"].items() if n)
    for decision in findings.get('printed_boundary_decisions',[]):
        label=lambda join: '同段' if join else '分段'
        lines.extend(['',f"任务 `{decision['task_id']}` 的本地版面判据与大模型意见不同。"
                      f"大模型判断{label(decision['model_join'])}，印刷行测量支持{label(decision['derived_value'])}，已采用版面结果。"])
    for decision in findings.get('printed_heading_decisions',[]):
        role='引文题名' if decision['derived_value']=='inset_title' else '对白正文'
        lines.extend(['',f"任务 `{decision['task_id']}` 中大模型保留章节标题。原文邻段与排版支持{role}，成品按{role}排入章内。"])
    lines += ["", "| 编号 | 物理页 | 提示内容 | 状态 | 原文定位片段 |", "|---|---|---|---|---|"]
    for item in findings["items"]:
        excerpts = []
        for b in item["sources"]:
            text = b["text"]
            excerpts.append(text if len(text) <= 100 else text[:40] + " … " + text[-45:])
        lines.append("| " + " | ".join(map(_cell, [item["finding_id"], ", ".join(map(str, item["physical_pages"])),
                     "、".join(KINDS.get(k, k) for k in item["kinds"]), item["category_label"], " → ".join(excerpts)])) + " |")
    lines += ["", "## 逐项处理证据", ""]
    for item in findings["items"]:
        lines += [f"### {item['finding_id']} · {item['category_label']}", "",
                  f"- 任务：`{item['task_id'] or '(修改后新增提示，无独立任务)'}`",
                  f"- 原状态：`{item['original_status']}`",
                  f"- 说明：{item['explanation']}",
                  f"- 检测理由：{_cell(item['detection_reason'])}",
                  f"- 原记录原因：{_cell(item['raw'].get('reason', ''))}"]
        if item.get("duplicate_of"):
            lines.append(f"- 并入：{item['duplicate_of']}；目标仍未决，不表示问题已修复。")
        for ev in item["resolution_evidence"]:
            lines.append(f"- 已应用证据：任务 `{ev['task_id']}`，来源 `{ev['source_id']}`，"
                         f"`omitted=true`；来源 `{ev['origin']}`，缓存 `{ev['cache_key']}`。")
        lines += [f"- 来源 `{s['source_id']}`（p{s['physical_page']}）：{_cell(s['text'])}" for s in item["sources"]]
        if item["missing_source_ids"]:
            lines.append(f"- 来源缺失，不能自动归档：{item['missing_source_ids']}")
        lines.append("")
    return "\n".join(lines)


def write_findings(findings, outdir, title):
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    machine, human = outdir / "review-findings.json", outdir / "review-findings.md"
    save_json(machine, findings)
    human.write_text(render_findings(findings, title), encoding="utf-8")
    return dict(json=str(machine.resolve()), markdown=str(human.resolve()))


def refresh_saved_report(attempt_path, outdir):
    """Read a hash-bound saved attempt, publishing a separate report only."""
    import hashlib
    import json
    from . import __version__

    attempt_path, outdir = Path(attempt_path).resolve(), Path(outdir).resolve()
    artifacts = attempt_path.with_name(attempt_path.stem + "-artifacts")
    if outdir == artifacts or outdir.is_relative_to(artifacts) or artifacts.is_relative_to(outdir):
        raise ValueError("report destination must be separate from original artifacts")
    if outdir.exists() and any(outdir.iterdir()):
        raise ValueError("report destination must be empty; original reports are never overwritten")
    attempt_bytes = attempt_path.read_bytes()
    attempt = json.loads(attempt_bytes)
    loaded, hashes = {}, {}
    for name in ("job.json", "review-result.json", "final-plan.json"):
        data = (artifacts / name).read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if attempt.get("artifact_sha256", {}).get(name) != sha:
            raise ValueError("saved artifact does not match attempt receipt: " + name)
        loaded[name], hashes[name] = json.loads(data), sha
    job = loaded["job.json"]
    findings = classify_findings(job.get("pending_review_raw", job.get("pending_review", [])),
                                 loaded["review-result.json"], loaded["final-plan.json"])
    findings["provenance"] = dict(reporter_version=__version__, source_run_version=job.get("version"),
        source_attempt=str(attempt_path), source_attempt_sha256=hashlib.sha256(attempt_bytes).hexdigest(),
        artifact_hashes=hashes, reporting_only=True, new_model_calls=0, new_ocr_calls=0,
        note="Historical execution evidence; this refresh does not rerun or revalidate book conversion.")
    return findings, write_findings(findings, outdir, attempt.get("invocation", {}).get("title", "书籍"))


def main(argv=None):
    import argparse
    import json
    parser = argparse.ArgumentParser(description="离线整理已保存的转换提示；不调用大模型、不修改成品")
    parser.add_argument("--attempt", required=True, help="原 attempts/000001.json 回执")
    parser.add_argument("--outdir", required=True, help="独立的空报告目录")
    args = parser.parse_args(argv)
    findings, paths = refresh_saved_report(args.attempt, args.outdir)
    print(json.dumps(dict(summary=findings["summary"], reports=paths), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
