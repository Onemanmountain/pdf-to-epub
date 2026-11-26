"""Run local variants without opening acceptance labels or changing source inputs."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine.v050.document import save_json
from engine.v060.local import PASSES
from engine.v060.runner import run


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--inputs-root", required=True)
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--contract", required=True)
    parser.add_argument("--book", action="append", required=True, help="folder name/title; repeatable")
    parser.add_argument("--variant", action="append", choices=("none", *PASSES, "combined"),
                        help="Run only these variants; repeatable. Default: all five.")
    args = parser.parse_args(argv)
    root = Path(args.outdir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    summary_path = root / ("comparison-" + timestamp + ".json")
    summary = dict(started_utc=timestamp, scope="full cached MinerU local preparation/export; independent image acceptance is separate",
                   runs=[], human_review_seconds="unknown", conversational_reasoning_cost="unknown",
                   historical_ocr_cost="unknown", new_project_api_calls=0, new_ocr_calls=0)
    started = time.monotonic()
    save_json(summary_path, summary)
    for book in args.book:
        for label, selected in [("none", ()), *[(name, (name,)) for name in PASSES], ("combined", PASSES)]:
            if args.variant is not None and label not in args.variant:
                continue
            destination = root / book / label
            unit_started = time.monotonic()
            row = dict(book=book, variant=label, passes=list(selected), directory=str(destination), status="started")
            summary["runs"].append(row)
            save_json(summary_path, summary)
            try:
                report = run(Path(args.inputs_root) / book, destination, title=book, passes=selected, contract=args.contract)
                row.update(status=report["status"], package_verified=report["package_verified"],
                           outputs=report["outputs"], local_stats=report["stages"]["local"],
                           review_origins=report["review_origins"])
            except Exception as exc:
                row.update(status="failed", error=f"{type(exc).__name__}: {exc}")
            finally:
                row["elapsed_seconds"] = time.monotonic() - unit_started
                summary["elapsed_seconds"] = time.monotonic() - started
                save_json(summary_path, summary)
                print(json.dumps({k: row[k] for k in ("book", "variant", "status", "elapsed_seconds")}, ensure_ascii=False), flush=True)
    print(str(summary_path), flush=True)
    return int(any(row["status"] == "failed" for row in summary["runs"]))


if __name__ == "__main__":
    raise SystemExit(main())
