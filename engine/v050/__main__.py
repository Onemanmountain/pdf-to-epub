"""python -m engine.v050 --input PARSED_BOOK --outdir OUTPUT --title TITLE"""
import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .document import ingest
from .runner import run


def main(argv=None):
    parser = argparse.ArgumentParser(description="v0.5.0: MinerU first draft, local cleanup, budgeted targeted review, EPUB checks")
    parser.add_argument('--version', action='version', version=__version__)
    parser.add_argument("--input", help="Existing MinerU folder containing extracted/markdown.md and middle_json.json")
    parser.add_argument("--pdf", help="Original PDF; required when starting local parsing or disambiguating inputs")
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--author", default="")
    parser.add_argument("--review", choices=("offline", "nous"), default="offline")
    parser.add_argument("--max-calls", type=int, default=0)
    parser.add_argument("--output-token-budget", type=int, default=0)
    parser.add_argument("--input-token-estimate-budget", type=int)
    parser.add_argument("--per-call-output-tokens", type=int, default=2048)
    parser.add_argument("--sample-pages", type=int, default=3)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--review-task", action="append", help="Limit new reviews to a task ID in local review plans; repeatable")
    parser.add_argument('--review-page', type=int, action='append', default=[], help='Add a physical page to review (1-based); repeatable, existing budgets still apply')
    parser.add_argument('--review-boundary', type=int, action='append', default=[], help='Add boundary N to N+1 to review (physical pages, 1-based); repeatable')
    parser.add_argument("--markdown-only", action="store_true")
    parser.add_argument("--manual-decisions", help="Explicit reviewed decision JSON; recorded as manual, never a model response")
    parser.add_argument("--model", default="openai/gpt-6.1-sol")
    parser.add_argument("--hermes-root")
    parser.add_argument("--hermes-python")
    args = parser.parse_args(argv)
    if not args.input and not args.pdf:
        parser.error("supply --input or --pdf")
    if any(p < 1 for p in args.review_page + args.review_boundary):
        parser.error('explicit review page numbers start at 1')
    if args.review != "offline" and (args.max_calls <= 0 or args.output_token_budget <= 0):
        parser.error("external review needs explicit positive --max-calls and --output-token-budget")
    if (min(args.max_calls, args.output_token_budget, args.sample_pages) < 0
            or args.per_call_output_tokens <= 0
            or args.input_token_estimate_budget is not None and args.input_token_estimate_budget < 0):
        parser.error('budgets/sample count must be nonnegative; per-call output tokens must be positive')
    callback, model = None, "offline"
    try:
        if args.review == "nous":
            from engine.nous_vision import NousVisionClient
            from .review import NousAdapter
            callback = NousAdapter(NousVisionClient(model=args.model, hermes_root=args.hermes_root,
                                                   python=args.hermes_python, timeout=180))
            model = args.model
        folder = args.input
        if folder is None:
            folder = ingest(args.pdf, Path(args.outdir).resolve().with_name(Path(args.outdir).name + "-parser"))
        manual = json.loads(Path(args.manual_decisions).read_text(encoding="utf-8-sig")) if args.manual_decisions else None
        result = run(folder, args.outdir, title=args.title, author=args.author, pdf=args.pdf,
                     callback=callback, model=model, max_calls=args.max_calls,
                     max_output_tokens=args.output_token_budget, max_input_tokens=args.input_token_estimate_budget,
                     per_call_output_tokens=args.per_call_output_tokens, sample_pages=args.sample_pages,
                     seed=args.seed, make_epub=not args.markdown_only, manual_decisions=manual,
                     task_ids=args.review_task, review_pages=[p - 1 for p in args.review_page],
                     review_boundaries=[p - 1 for p in args.review_boundary])
    except Exception as exc:
        print(f"[error] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({k: result[k] for k in ("status", "elapsed_seconds", "package_verified")}, ensure_ascii=False))
    print("[done] Markdown -> " + result["outputs"]["markdown"])
    if result["outputs"].get("epub"):
        print("[done] EPUB -> " + result["outputs"]["epub"])
    print("转换报告 -> " + str(Path(args.outdir).resolve() / "job.json"))
    if result.get("pending_review"):
        print(f"[review] {len(result['pending_review'])} 项保留原文或等待复核；包检查通过不代表全文逐字核验。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
