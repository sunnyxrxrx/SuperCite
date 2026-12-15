"""Resolve paper metadata and list untested full-text candidates (Stage 1 only)."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from citationclaw.core.document_schema import now, sanitize_metadata
from citationclaw.core.evidence_audit import error_record
from citationclaw.core.paper_resolver import PaperResolver, deduplicate_relations
from citationclaw.core.source_discovery import SourceDiscovery


def read_records(path):
    text = Path(path).read_text(encoding="utf-8-sig")
    if Path(path).suffix.casefold() == ".jsonl":
        result = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        value = json.loads(text)
        result = value if isinstance(value, list) else value.get("records", [value])
    if not all(isinstance(item, dict) for item in result):
        raise ValueError("Metadata input must contain JSON objects")
    return result


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(sanitize_metadata(value), stream, ensure_ascii=False, indent=2)


def write_jsonl(path, values):
    with Path(path).open("x", encoding="utf-8") as stream:
        for value in values:
            stream.write(json.dumps(sanitize_metadata(value), ensure_ascii=False) + "\n")


async def online_collect(seeds, args, output):
    from citationclaw.app.config_manager import ConfigManager
    from citationclaw.core.metadata_gateway import MetadataGateway
    config = ConfigManager().get()
    gateway = MetadataGateway(config=config, output_dir=output, timeout=args.timeout, request_budget=args.request_budget)
    try:
        records = await gateway.collect(seeds, args.supplement)
        return records, gateway.logs, gateway.requests
    finally:
        await gateway.close()
        # Preserve logs even if collection is interrupted or raises.
        write_jsonl(output / "metadata_calls.jsonl", gateway.logs)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="JSON/JSONL raw or normalized metadata; default mode is offline")
    parser.add_argument("--query", action="append", default=[], help="OA ID, DOI or title; requires --online")
    parser.add_argument("--online", action="store_true", help="Allow bounded metadata calls only; never full-text requests")
    parser.add_argument("--supplement", nargs="*", choices=("semantic_scholar", "arxiv", "crossref", "unpaywall"), default=[])
    parser.add_argument("--relations-file", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True, help="Must not already exist")
    parser.add_argument("--data-kind", choices=("offline_fixture", "cached_metadata_replay", "live_metadata_replay", "user_metadata"), default="user_metadata")
    parser.add_argument("--timeout", type=float, default=15.)
    parser.add_argument("--request-budget", type=int, default=16)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.input and not args.query:
        parser.error("Provide --input or --query")
    if (args.query or args.supplement) and not args.online:
        parser.error("--query and --supplement require --online")
    if not 1 <= args.request_budget <= 100 or not 0 < args.timeout <= 60:
        parser.error("request-budget must be 1..100 and timeout must be >0 and <=60")
    if len(args.query) > 20:
        parser.error("At most 20 queries per run")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest = {"schema_version": 1, "stage": 1, "started_at": now(), "status": "started",
                "data_kind": "live" if args.online else args.data_kind, "fulltext_requests": 0,
                "metadata_calls": 0, "request_budget": args.request_budget, "supplements": args.supplement,
                "source_availability_verified": False}
    # This file remains useful if the host cannot even initialize an event loop.
    write_json(output / "started_manifest.json", manifest)
    print(f"STAGE1_STARTED {output}", flush=True)
    logs = []
    try:
        records = read_records(args.input) if args.input else []
        if len(records) > 500:
            raise ValueError("Stage 1 bounded run accepts at most 500 input records")
        records = sanitize_metadata(records)
        write_jsonl(output / "input_records.jsonl", records)
        if args.input:
            manifest["input_sha256"] = hashlib.sha256(args.input.read_bytes()).hexdigest()
        seeds = records + [{"query": value} for value in args.query]
        if args.online:
            records, logs, manifest["metadata_calls"] = asyncio.run(online_collect(seeds, args, output))
        write_jsonl(output / "collected_records.jsonl", records)
        manifest["http_metadata_requests"] = sum(item.get("event") == "http_metadata_request" for item in logs)
        batch = PaperResolver().resolve(records)
        versions, candidates, events = SourceDiscovery().discover(batch)
        logs += events
        write_jsonl(output / "paper_identities.jsonl", [p.to_dict() for p in batch.identities])
        write_jsonl(output / "paper_versions.jsonl", [v.to_dict() for v in versions])
        write_jsonl(output / "fulltext_candidates.jsonl", [c.to_dict() for c in candidates])
        write_jsonl(output / "resolved_records.jsonl", [{"record_id": r.record_id, "provider": r.provider,
            "canonical_paper_id": batch.record_to_paper[r.record_id], "record": r.raw} for r in batch.records])
        if args.relations_file:
            edges = read_records(args.relations_file)
            relations = deduplicate_relations(edges, batch)
            write_jsonl(output / "citation_relations.jsonl", relations)
            manifest["citation_relations"] = len(relations)
        failed_calls = [item for item in logs if item.get("status") == "failed" or item.get("event") == "budget_exhausted"]
        manifest.update(status="partial" if failed_calls else "complete", identities=len(batch.identities),
            versions=len(versions), source_candidates=len(candidates),
            identity_statuses={status: sum(p.identity_status == status for p in batch.identities)
                               for status in ("resolved", "matched_heuristic", "ambiguous", "unresolved")},
            failures=len(failed_calls), no_sources=not bool(candidates))
        return 2 if failed_calls else 0
    except Exception as error:
        manifest.update(status="failed", error=error_record(error))
        logs.append({"event": "run_failed", "error": manifest["error"], "timestamp": now()})
        return 2
    finally:
        write_jsonl(output / "source_discovery_log.jsonl", logs)
        manifest["finished_at"] = now()
        write_json(output / "run_manifest.json", manifest)
        print(json.dumps(manifest, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
