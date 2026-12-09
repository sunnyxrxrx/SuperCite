"""Cluster candidate author signatures, guide with identity clues, or confirm a reviewed subset."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from citationclaw.core.author_disambiguation import confirm_result, write_json


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for mode in ("cluster", "guided"):
        child = sub.add_parser(mode)
        source = child.add_mutually_exclusive_group(required=True)
        source.add_argument("--candidate-file", type=Path)
        source.add_argument("--author-id")
        child.add_argument("--focus-author-id")
        child.add_argument("--name-variants", nargs="+", default=[])
        if mode == "guided":
            child.add_argument("--profile-file", type=Path, required=True)
        child.add_argument("--limit", type=int, default=100, help="0 means all candidate signatures")
        child.add_argument("--output-dir", type=Path)
        child.add_argument("--worker-timeout", type=int, default=900)
        child.add_argument("--prepare-only", action="store_true", help="Fetch and validate features without model inference")
    confirm = sub.add_parser("confirm")
    confirm.add_argument("--result-dir", type=Path, required=True)
    review_source = confirm.add_mutually_exclusive_group(required=True)
    review_source.add_argument("--review-file", type=Path)
    review_source.add_argument("--cluster-id", action="append",
                               help="Confirm a cluster from this run (repeatable)")
    confirm.add_argument("--top-n", type=int, default=5)
    return parser


async def run(args):
    from citationclaw.app.config_manager import ConfigManager, DATA_DIR
    from citationclaw.skills.runtime import SkillsRuntime
    from scripts.setup_deepseek import redact

    if args.command == "confirm":
        result = json.loads((args.result_dir / "result.json").read_text(encoding="utf-8"))
        review = (
            json.loads(args.review_file.read_text(encoding="utf-8")) if args.review_file else
            {"run_fingerprint": result["run_fingerprint"], "accepted_cluster_ids": args.cluster_id}
        )
        selection, decisions = confirm_result(result, review, args.top_n)
        write_json(args.result_dir / "review.applied.json", review)
        write_json(args.result_dir / "attribution_decisions.json", decisions)
        confirmed_ids = {d["signature_id"] for d in decisions if d["decision"] == "confirmed"}
        write_json(args.result_dir / "confirmed_publications.json", list({
            r["paper_id"]: r["paper"] for r in result["records"] if r["signature_id"] in confirmed_ids
        }.values()))
        write_json(args.result_dir / "selected_publications.json", selection)
        manifest_path = args.result_dir / "run_manifest.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest.update(
                status="review_applied", confirmed_paper_count=selection["disambiguation"]["confirmed_paper_count"],
                review_file=str((args.result_dir / "review.applied.json").resolve()),
            )
            write_json(manifest_path, manifest)
        print(json.dumps({
            "selection_file": str(args.result_dir / "selected_publications.json"),
            "selected_count": len(selection["selected_publications"]),
            "confirmed_count": selection["disambiguation"]["confirmed_paper_count"],
        }, ensure_ascii=False))
        return 0
    config = ConfigManager().get()
    secrets = [
        value for key, value in config.model_dump().items()
        if ("key" in key or "token" in key) and isinstance(value, str) and value
    ]
    output = args.output_dir or DATA_DIR / ("disambiguation-" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    profile = (
        json.loads(args.profile_file.read_text(encoding="utf-8")) if args.command == "guided" else {}
    )
    print(f"Result directory: {output}", flush=True)
    result = await SkillsRuntime().run(
        "phase0_author_disambiguate", config=config,
        log=lambda message: print(redact(str(message), *secrets), flush=True),
        mode=args.command, output_dir=output, candidate_file=args.candidate_file,
        author_id=args.author_id, focus_author_id=args.focus_author_id,
        name_variants=args.name_variants, profile=profile,
        limit=args.limit, worker_timeout=args.worker_timeout,
        prepare_only=args.prepare_only,
    )
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.command != "confirm" and (args.limit < 0 or args.worker_timeout < 1):
        parser.error("limit must be >= 0 and worker-timeout must be positive")
    if args.command == "confirm" and args.top_n < 1:
        parser.error("top-n must be positive")
    try:
        raise SystemExit(asyncio.run(run(args)))
    except Exception as error:
        print(f"Disambiguation failed: {error}", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
