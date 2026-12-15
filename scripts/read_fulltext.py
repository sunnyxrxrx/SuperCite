"""Stage 2 CLI: bounded acquisition or explicitly labelled local-document replay."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import os

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from citationclaw.core.document_schema import PaperIdentity, PaperVersion, SourceCandidate, sanitize_metadata, now
from citationclaw.core.fulltext_manager import FullTextManager, validate_document
from citationclaw.core.unified_citations import citation_contexts
from citationclaw.core.evidence_audit import error_record


def read(path):
    data = Path(path).read_text(encoding="utf-8-sig")
    # JSON strings can contain U+0085, U+2028 and U+2029. Only LF separates records.
    return [json.loads(line) for line in data.split("\n") if line.strip()] if Path(path).suffix == ".jsonl" else json.loads(data)


def write(path, rows):
    with Path(path).open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(sanitize_metadata(row), ensure_ascii=False) + "\n")


def analysis_config():
    """Reuse project config, or existing DeepSeek environment credentials in memory."""
    from citationclaw.app.config_manager import ConfigManager
    config = ConfigManager().get()
    if not config.effective_light_api_key() and os.environ.get("DEEPSEEK_API_KEY"):
        from scripts.setup_deepseek import BASE_URL
        config = config.model_copy(update={"openai_api_key": os.environ["DEEPSEEK_API_KEY"],
            "openai_base_url": os.environ.get("DEEPSEEK_BASE_URL") or BASE_URL,
            "openai_model": os.environ.get("DEEPSEEK_MODEL") or "deepseek-flash",
            "dashboard_model": os.environ.get("DEEPSEEK_MODEL") or "deepseek-flash"})
    return config


async def live(args, output, target):
    from citationclaw.app.config_manager import ConfigManager
    config = ConfigManager().get()
    manager = FullTextManager(api_key=config.openalex_api_key or None,
        content_budget_usd=args.content_budget_usd, output_dir=output, max_attempts=args.max_attempts,
        format_order=args.format_order, save_raw=args.save_raw)
    manager.fetcher.timeout = args.timeout
    manager.fetcher.max_requests = args.max_requests
    docs, logs = [], []
    try:
        identities = [PaperIdentity(**v) for v in read(args.discovery_dir / "paper_identities.jsonl")]
        candidates = [SourceCandidate(**v) for v in read(args.discovery_dir / "fulltext_candidates.jsonl")]
        versions = [PaperVersion(**v) for v in read(args.discovery_dir / "paper_versions.jsonl")]
        for identity in identities:
            if args.paper_id and identity.canonical_paper_id != args.paper_id:
                continue
            result = await manager.acquire(identity, [c for c in candidates if c.canonical_paper_id == identity.canonical_paper_id],
                versions=versions, required_version_id=args.version_id, target=target,
                require_target_citations=bool(target))
            if result.document:
                docs.append(result.document)
        return docs, logs
    finally:
        logs.extend(manager.fetcher.logs)
        logs.extend(manager.logs)
        write(output / "fulltext_acquisition_log.jsonl", logs)
        await manager.close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--local-manifest", type=Path, help="JSON list: identity,candidate,path,data_kind; no network")
    mode.add_argument("--discovery-dir", type=Path, help="Stage 1 output; requires --online")
    p.add_argument("--online", action="store_true")
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--paper-id")
    p.add_argument("--version-id")
    p.add_argument("--target-metadata", type=Path)
    p.add_argument("--analyze", action="store_true", help="Use existing configured LLM extraction and review")
    p.add_argument("--format-order", nargs=3, default=["html", "tei_xml", "pdf"])
    p.add_argument("--max-attempts", type=int, default=4)
    p.add_argument("--max-requests", type=int, default=8)
    p.add_argument("--timeout", type=float, default=15.)
    p.add_argument("--content-budget-usd", type=float, default=0.)
    p.add_argument("--save-raw", action="store_true", help="Only save when candidate carries a known permissive license")
    args = p.parse_args(argv)
    if bool(args.discovery_dir) != bool(args.online):
        p.error("Use --online with --discovery-dir only; local replay never makes acquisition requests")
    if not 0 < args.timeout <= 60 or not 1 <= args.max_requests <= 100:
        p.error("timeout must be >0 and <=60; max-requests must be 1..100")
    if args.analyze and not args.target_metadata:
        p.error("--analyze requires --target-metadata")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest = {"stage": 2, "started_at": now(), "mode": "live" if args.online else "local_replay",
                "status": "started", "model_requested": args.analyze, "pdf_download_requests": 0}
    write(output / "started_manifest.jsonl", [manifest])
    print("STAGE2_STARTED", output, flush=True)
    documents, logs, contexts = [], [], []
    target = read(args.target_metadata) if args.target_metadata else None
    try:
        if args.online:
            documents, logs = asyncio.run(live(args, output, target))
        else:
            from citationclaw.core.html_fulltext import HTMLFullTextParser
            from citationclaw.core.tei_fulltext import TEIFullTextParser
            from citationclaw.core.pdf_document_adapter import PDFDocumentAdapter
            parsers = {"html": HTMLFullTextParser(), "tei_xml": TEIFullTextParser(), "pdf": PDFDocumentAdapter()}
            for item in read(args.local_manifest):
                if item.get("data_kind") not in {"offline_fixture", "cached_real_replay", "live_acquired_replay"}:
                    raise ValueError("Every local input needs an explicit data_kind")
                candidate, identity = SourceCandidate(**item["candidate"]), PaperIdentity(**item["identity"])
                path = Path(item["path"])
                if not path.is_absolute():
                    path = args.local_manifest.resolve().parent / path
                if path.stat().st_size > 20_000_000:
                    raise ValueError("Local document exceeds byte limit")
                doc = parsers[candidate.source_type].parse(path.read_bytes(), candidate, retrieved_at=item.get("retrieved_at"))
                status, reason = validate_document(doc, identity, candidate, final_url=candidate.url)
                if status in {"identity_mismatch", "version_mismatch", "version_uncertain"}:
                    doc.identity_status = "mismatch"
                doc.raw_document_path = str(path.resolve())
                logs.append({"event": "local_document_replay", "path": str(path.resolve()), "data_kind": item["data_kind"],
                    "parse_status": doc.parse_status, "identity_check": status, "identity_reason": reason,
                    "document_id": doc.document_id, "content_hash": doc.content_hash, "network_request": False, "timestamp": now()})
                documents.append(doc)
            write(output / "fulltext_acquisition_log.jsonl", logs)
        for doc in documents:
            found = citation_contexts(doc, target) if target and doc.identity_status != "mismatch" and doc.parse_status in {"ok", "partial"} else []
            contexts.extend({"citing_paper_id": doc.canonical_paper_id, "target_paper_id": target.get("canonical_paper_id"), **c,
                "purpose": None, "sentiment": None, "verification_status": "pending_model_review"} for c in found if c.get("section") != "References")
        write(output / "unified_documents.jsonl", [doc.to_dict() for doc in documents])
        write(output / "citation_contexts.jsonl", contexts)
        if args.analyze:
            from citationclaw.app.config_manager import ConfigManager
            from citationclaw.skills.base import SkillContext
            from citationclaw.skills.phase4_citation_extract import CitationExtractSkill
            cfg = analysis_config()
            rows = [{"Paper_Title": d.title, "Citing_Paper_ID": d.canonical_paper_id,
                "Target_Paper_ID": target.get("canonical_paper_id"), "Citing_Paper": target.get("title"), "Target_Metadata": target} for d in documents]
            write(output / "phase4_input.jsonl", rows)
            result = asyncio.run(CitationExtractSkill().run(SkillContext(cfg, print), input_file=output / "phase4_input.jsonl",
                output_file=output / "phase4_output.jsonl", target_title=target.get("title"), unified_documents=documents))
            manifest["model_analysis"] = result.data
            write(output / "citation_evidence.jsonl", read(result.data["citation_evidence_file"]))
            manifest["model_statuses"] = [r.get("Citation_Evidence_Status") for r in read(output / "phase4_output.jsonl")]
        else:
            write(output / "citation_evidence.jsonl", [])  # No model conclusions are invented.
        events = read(output / "fulltext_acquisition_log.jsonl")
        manifest["pdf_download_requests"] = sum(e.get("event") == "document_request" and e.get("source_type") == "pdf" for e in events)
        manifest.update(status="complete" if documents and all(d.parse_status in {"ok", "partial"} and d.identity_status == "matched" for d in documents) else "partial" if documents else "failed",
            documents=len(documents), citation_contexts=len(contexts), purpose_analysis="requested" if args.analyze else "not_requested")
        manifest["document_statuses"] = [{"document_id": d.document_id, "parse_status": d.parse_status,
            "completeness_status": d.completeness_status, "identity_status": d.identity_status} for d in documents]
        if manifest["status"] == "complete" and any(d.completeness_status != "structurally_complete" for d in documents):
            manifest["status"] = "partial"
        if args.analyze and any(s in {"not_configured", "model_failed", "document_invalid"} for s in manifest.get("model_statuses", [])):
            manifest["status"] = "partial"
        return 0 if manifest["status"] == "complete" else 2
    except Exception as error:
        manifest.update(status="failed", error=error_record(error))
        return 2
    finally:
        manifest["finished_at"] = now()
        write(output / "run_manifest.jsonl", [manifest])
        print(json.dumps(manifest, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
