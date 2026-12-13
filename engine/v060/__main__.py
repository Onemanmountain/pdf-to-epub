"""Daily v060 entry point with local rules and explicitly budgeted review."""
import argparse
from contextlib import ExitStack
from functools import partial
import json
from pathlib import Path
import sys
import time
from engine.v050.document import ingest, digest, save_json
from .runner import run
from .cloud_client import CloudReviewAdapter, OllamaTextClient, OpenAICompatClient
from .local import PASSES, normalize_passes
from .review_config import resolve_review
from . import __version__


RUNTIME_CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "V064_RUNTIME_CONTRACT.md"
_CLOUD = {"nous", "openai_compat"}
_CONNECTION = ("base_url", "api_key", "api_key_env", "hermes_root", "hermes_python", "timeout")


def _cloud_client(stack, settings, max_workers):
    client = OpenAICompatClient(**{key: settings.get(key) for key in (
        "provider", "model", "text_model", "reasoning_effort", *_CONNECTION) if key != "timeout" or key in settings},
        max_workers=max_workers)
    stack.callback(client.close)
    return client


def result_summary(report, outdir):
    """Stable launcher protocol; output paths always come from the actual attempt."""
    pending = report.get("pending_review", [])
    return dict(schema="pdf_to_epub_result_v1", engine="v060", version=__version__, status=report["status"],
                execution_origin=report.get("execution_origin", "unknown"),
                elapsed_seconds=report.get("elapsed_seconds"), package_verified=report.get("package_verified", False),
                outputs=report.get("outputs", {}), job=str(Path(outdir).resolve() / "job.json"),
                pending_review_count=len(pending), pending_review=pending, costs=report.get("costs", {}),
                review_summary=report.get("review_summary", {}), review_report=report.get("review_report", {}),
                runtime_evidence_summary=report.get("runtime_evidence_summary", {}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=f"v{__version__}: MinerU, local rules, local Ollama review by default, EPUB")
    parser.add_argument("--input")
    parser.add_argument("--outdir", help="Independent output directory; defaults to an input sibling ending in -v060")
    parser.add_argument("--title", help="Defaults to the PDF or input directory name")
    parser.add_argument("--author", default="")
    parser.add_argument("--pdf")
    parser.add_argument("--passes", default=",".join(PASSES), help="Default: all three local rules; none preserves the v050 automatic comparison")
    parser.add_argument("--contract", default=str(RUNTIME_CONTRACT), help="Daily runtime contract by default; explicit override for reproducible experiments")
    parser.add_argument("--markdown-only", action="store_true")
    parser.add_argument("--sample-pages", type=int, default=3)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--manual-decisions")
    parser.add_argument("--augmentation")
    parser.add_argument("--augmentation-sha256")
    parser.add_argument("--layout-decisions", help="Original-image evidence for paragraph whitespace inside existing sources")
    parser.add_argument("--layout-decisions-sha256")
    parser.add_argument("--legacy-dir")
    parser.add_argument("--legacy-manual")
    parser.add_argument("--legacy-seed", type=int)
    parser.add_argument("--review", choices=("offline", "ollama", "nous", "openai_compat"), default=None,
                        help="Defaults to review_config.json; cloud providers require file enablement")
    parser.add_argument("--no-global-toc", action="store_true", help="Disable cloud book-wide table of contents planning")
    parser.add_argument("--no-punctuation-normalize", action="store_true", help="Preserve half-width punctuation in Chinese prose")
    parser.add_argument("--review-config", help="Review JSON file; defaults to repository review_config.json")
    screen = parser.add_mutually_exclusive_group()
    screen.add_argument("--text-screen", dest="text_screen", action="store_true", default=None)
    screen.add_argument("--no-text-screen", dest="text_screen", action="store_false")
    parser.add_argument("--screen-provider", choices=("nous", "openai_compat", "ollama"))
    parser.add_argument("--screen-model")
    parser.add_argument("--screen-max-candidates", type=int,
                        help="Maximum text-screen candidates visually verified; 0 means unlimited (default 200)")
    parser.add_argument("--screen-min-confidence", choices=("high", "medium"),
                        help="Minimum text-screen confidence verified visually (default high)")
    parser.add_argument("--max-workers", type=int)
    parser.add_argument("--model")
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--output-token-budget", type=int)
    parser.add_argument("--input-token-estimate-budget", type=int)
    parser.add_argument("--per-call-output-tokens", type=int)
    parser.add_argument("--review-task", action="append")
    parser.add_argument("--review-page", type=int, action="append", default=[])
    parser.add_argument("--review-boundary", type=int, action="append", default=[])
    parser.add_argument("--hermes-root")
    parser.add_argument("--hermes-python")
    parser.add_argument("--resume-implementation-update", action="store_true",
                        help="仅重验既有响应，事前禁止新请求；不新增预算。保持原输入、配置、预算、模型和传输身份，仅允许项目 Python 实现更新")
    args = parser.parse_args(argv)
    if not args.input and not args.pdf:
        parser.error("supply existing --input or explicitly start MinerU with --pdf")
    if args.resume_implementation_update and not args.input:
        parser.error("implementation update replay requires existing --input; new OCR is forbidden")
    source = Path(args.pdf or args.input).resolve()
    args.title = args.title or (source.stem if args.pdf else source.name)
    output_source = Path(args.input).resolve() if args.input else source
    args.outdir = str(Path(args.outdir).resolve() if args.outdir else
                      output_source.with_name((output_source.name if args.input else source.stem) + "-v060"))
    if args.input:
        original = Path(args.input).resolve()
        output = Path(args.outdir)
        if output == original or original in output.parents or output in original.parents:
            parser.error("output and original parser directories must be separate and cannot contain one another")
    try:
        settings = resolve_review(args.review_config, review=args.review, model=args.model,
            max_calls=args.max_calls, output_token_budget=args.output_token_budget,
            input_token_estimate_budget=args.input_token_estimate_budget,
            per_call_output_tokens=args.per_call_output_tokens,
            hermes_root=args.hermes_root, hermes_python=args.hermes_python,
            text_screen=False if args.resume_implementation_update else args.text_screen,
            screen_provider=args.screen_provider, screen_model=args.screen_model,
            screen_max_candidates=args.screen_max_candidates,
            screen_min_confidence=args.screen_min_confidence)
    except ValueError as exc:
        parser.error(str(exc))
    if args.sample_pages < 0:
        parser.error("sample count must be nonnegative")
    if bool(args.legacy_dir) != bool(args.legacy_manual) or args.legacy_dir and args.legacy_seed is None:
        parser.error("legacy import needs directory, manual mapping and explicit original seed")
    if bool(args.augmentation) != bool(args.augmentation_sha256):
        parser.error("augmentation needs manifest and expected SHA-256 together")
    if bool(args.layout_decisions) != bool(args.layout_decisions_sha256):
        parser.error("source layout needs manifest and expected SHA-256 together")
    try:
        normalize_passes(args.passes)
        Path(args.contract).read_bytes()
        if args.augmentation:
            if digest(Path(args.augmentation).read_bytes()) != args.augmentation_sha256.lower():
                raise ValueError("augmentation manifest hash mismatch")
        if args.layout_decisions:
            if digest(Path(args.layout_decisions).read_bytes()) != args.layout_decisions_sha256.lower():
                raise ValueError("source layout manifest hash mismatch")
        if args.legacy_dir:
            Path(args.legacy_manual).read_bytes()
            (Path(args.legacy_dir) / "job.json").read_bytes()
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if any(value < 1 for value in args.review_page + args.review_boundary):
        parser.error("physical page and boundary numbers start at one")
    max_workers = settings.get("max_workers", 1) if args.max_workers is None else args.max_workers
    if not 1 <= max_workers <= 8:
        parser.error("--max-workers must be in 1..8")
    if settings["text_screen"]["enabled"] and settings["provider"] not in _CLOUD:
        parser.error("text screening requires a cloud vision verifier (--review nous or openai_compat)")
    # ExitStack invokes every registered close, even if setup, run or another close raises.
    with ExitStack() as stack:
        return _execute(args, settings, max_workers, parser, stack)


def _execute(args, settings, max_workers, parser, stack):
    callback, model, transport = None, "offline", None
    client = None
    image_loader = None
    toc_callback = None
    global_toc = False
    if settings["provider"] == "ollama":
        from .local_images import render_local_images, POLICY as IMAGE_POLICY
        image_loader = partial(render_local_images, max_edge=settings["image_max_edge"])
        from .ollama_review import OllamaAdapter, ADAPTER
        callback = OllamaAdapter(settings["endpoint"], settings["model"], num_ctx=settings["num_ctx"],
                                 timeout=settings["timeout"], keep_alive=settings["keep_alive"])
        model = settings["model"]
        if args.resume_implementation_update:
            # Replay validates old transport identity without contacting a service or generating tokens.
            try:
                previous = json.loads((Path(args.outdir) / "job.json").read_text(encoding="utf-8"))
                transport = previous["identity"]["configuration"]["transport_identity"]
                expected = {name: settings[name] for name in ("endpoint", "model", "num_ctx", "timeout", "keep_alive", "image_max_edge")}
                expected["image_policy"] = IMAGE_POLICY
                if not isinstance(transport, dict) or transport.get("adapter") != ADAPTER or any(
                        transport.get(name) != value for name, value in expected.items()):
                    raise ValueError("saved Ollama transport does not match current review configuration")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                parser.error(f"Cannot replay Ollama review: {exc}")
        else:
            transport = callback.preflight()
            transport.update(image_policy=IMAGE_POLICY, image_max_edge=settings["image_max_edge"])
    elif settings["provider"] in _CLOUD:
        from .local_images import render_local_images
        client = _cloud_client(stack, settings, max_workers)
        callback = CloudReviewAdapter(client, use_compact_protocol=settings["use_compact_protocol"],
                                      image_max_edge=settings["image_max_edge"])
        model, transport = settings["model"], callback.transport_identity()
        image_loader = partial(render_local_images, max_edge=settings["image_max_edge"])
        global_toc = settings["global_toc"] and not args.no_global_toc and not args.resume_implementation_update
        if global_toc:
            toc_callback = (partial(client.chat_text, reasoning_effort="low")
                            if settings["reasoning_effort"] == "none" and settings["text_model"] != settings["model"]
                            else client.chat_text)
    screen_cfg = settings["text_screen"]
    screen_callback = screen_vision_callback = screen_config = None
    if screen_cfg["enabled"] and not args.resume_implementation_update:
        assert client is not None  # main has already required a cloud vision backend.
        provider = screen_cfg["provider"]
        if provider == "ollama":
            screener = OllamaTextClient(**{key: screen_cfg[key] for key in (
                "endpoint", "model", "num_ctx", "timeout", "keep_alive")})
            stack.callback(screener.close)
            screen_callback = screener.chat_text
        else:
            compatible = provider == settings["provider"] and all(
                screen_cfg[key] == settings.get(key) for key in _CONNECTION if key in screen_cfg)
            screener = client if compatible else _cloud_client(stack, screen_cfg, screen_cfg["max_workers"])
            screen_callback = partial(screener.chat_text, model=screen_cfg["model"],
                                      reasoning_effort=screen_cfg["reasoning_effort"])
        screen_vision_callback = CloudReviewAdapter(client, use_compact_protocol=False,
                                                    image_max_edge=settings["image_max_edge"])
        # No credentials or environment-variable values in the persisted identity.
        screen_config = {key: value for key, value in screen_cfg.items() if key not in {"api_key", "api_key_env"}}
        screen_config["image_max_edge"] = min(1200, settings["image_max_edge"])
    folder, parse_record = args.input, None
    if folder is None:
        destination = Path(args.outdir).resolve().with_name(Path(args.outdir).name + "-parser")
        receipts = destination.with_name(destination.name + "-invocations")
        receipts.mkdir(parents=True, exist_ok=True)
        receipt_path = receipts / (str(time.time_ns()) + ".json")
        cached = (destination / "parse-receipt.json").is_file()
        parse_record = dict(status="started", source_pdf=str(Path(args.pdf).resolve()), parser_destination=str(destination),
                            cache_reused=cached, new_ocr_calls="unknown",
                            resource_cost="unknown", external_aided_features=False)
        save_json(receipt_path, parse_record)
        started = time.monotonic()
        try:
            sys.stderr.write("[stage] 正在复用已有 MinerU 解析缓存...\n" if cached else "[stage] 正在调用本地 MinerU 解析 PDF...\n")
            sys.stderr.flush()
            folder = ingest(args.pdf, destination)
            parse_record.update(status="complete", input_folder=str(folder), parse_receipt=str(destination / "parse-receipt.json"),
                                new_ocr_calls=0 if cached else 1)
        except BaseException as exc:
            parse_record.update(status="failed", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            parse_record["elapsed_seconds"] = time.monotonic() - started
            save_json(receipt_path, parse_record)
        parse_record["invocation_receipt"] = str(receipt_path)
    manual = json.loads(Path(args.manual_decisions).read_text(encoding="utf-8-sig")) if args.manual_decisions else None
    report = run(folder, args.outdir, title=args.title, author=args.author, pdf=args.pdf,
                 passes=args.passes, contract=args.contract, make_epub=not args.markdown_only, visual_detection=True,
                 sample_pages=args.sample_pages, seed=args.seed, manual_decisions=manual,
                 callback=callback, model=model, transport_identity=transport, image_loader=image_loader, max_calls=settings["max_calls"],
                 max_output_tokens=settings["output_token_budget"], max_input_tokens=settings["input_token_estimate_budget"],
                 per_call_output_tokens=settings["per_call_output_tokens"], task_ids=args.review_task,
                 review_pages=[p - 1 for p in args.review_page], review_boundaries=[p - 1 for p in args.review_boundary],
                 augmentation=args.augmentation, augmentation_sha256=args.augmentation_sha256,
                 layout_decisions=args.layout_decisions, layout_decisions_sha256=args.layout_decisions_sha256,
                 legacy_dir=args.legacy_dir, legacy_manual=args.legacy_manual, legacy_seed=args.legacy_seed,
                 ingest_receipt=parse_record, resume_implementation_update=args.resume_implementation_update,
                 toc_callback=toc_callback, global_toc=global_toc,
                 max_workers=max_workers, text_screen=screen_cfg["enabled"], screen_callback=screen_callback,
                 screen_vision_callback=screen_vision_callback, screen_config=screen_config,
                 normalize_punctuation=not args.no_punctuation_normalize)
    print(json.dumps(result_summary(report, args.outdir), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
