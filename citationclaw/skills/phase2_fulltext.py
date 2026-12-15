"""Optional unified Phase 2 branch; a supplied document never triggers a PDF download."""
import json
from pathlib import Path
from citationclaw.core.unified_document import UnifiedDocument
from citationclaw.core.paper_resolver import PaperResolver
from citationclaw.core.source_discovery import SourceDiscovery
from citationclaw.core.fulltext_manager import FullTextManager
from citationclaw.core.pipeline_records import write_records
from citationclaw.skills.base import SkillResult


async def run_fulltext(skill, ctx, kwargs, records):
    supplied = kwargs.get("unified_documents")
    output = Path(kwargs["output_file"])
    enabled = getattr(ctx.config, "fulltext_enabled", False) or kwargs.get("fulltext_manager") is not None
    manager = kwargs.get("fulltext_manager")
    defer = enabled and getattr(ctx.config,"lazy_fulltext",False) and kwargs.get("defer_fulltext",True)
    own_manager = enabled and manager is None and not defer
    if own_manager:
        manager = FullTextManager(format_order=getattr(ctx.config, "fulltext_format_order", ["html", "tei_xml", "pdf"]),
            max_attempts=getattr(ctx.config, "fulltext_max_attempts", 4), api_key=getattr(ctx.config, "openalex_api_key", None),
            content_budget_usd=getattr(ctx.config, "fulltext_content_budget_usd", 0.), output_dir=output.parent)
    missing, missing_indices = [], []
    try:
        for index, record in enumerate(records):
            if ctx.cancel_check and ctx.cancel_check():
                break
            raw = (supplied[index] if isinstance(supplied, list) and index < len(supplied) else
                   supplied.get(record["relation_id"]) if isinstance(supplied, dict) else None)
            raw = raw or record.get("unified_document") or record.get("paper", {}).get("unified_document")
            if not raw and defer:
                record['fulltext_status']='deferred_pending_scope'
            if not raw and enabled and not defer:
                meta = {**(record.get("metadata") or {})}
                meta.setdefault("title", record["paper"].get("paper_title", ""))
                batch = PaperResolver().resolve([meta])
                versions, candidates, _ = SourceDiscovery().discover(batch)
                target = record["paper"].get("target_metadata") or {"title": record["canonical_title"]}
                result = await manager.acquire(batch.identities[0], candidates, versions=versions,
                    target=target, require_target_citations=bool(target.get("title")))
                raw = result.document
                record["fulltext_status"] = result.status
                record["fulltext_attempts"] = result.attempts
            if raw:
                doc = UnifiedDocument.from_dict(raw)
                record["unified_document"] = doc.to_dict()
                record["document_id"] = doc.document_id
                record["document_authors_snapshot"] = doc.authors
                record["pdf_path"] = doc.raw_document_path if doc.source_type == "pdf" else None
                meta = record.get("metadata") or {}
                record["metadata"] = meta
                if not meta.get("authors"):
                    meta["authors"] = doc.authors
                    meta["authors_source"] = doc.source_type
                # Unknown document affiliations never replace reliable database data.
                if doc.identity_status == "matched":
                    for author in meta.get("authors", []):
                        found = next((a for a in doc.authors if a.get("name", "").casefold() == author.get("name", "").casefold()), {})
                        if not author.get("affiliation") and found.get("affiliation"):
                            author.update(affiliation=found["affiliation"], affiliation_source=doc.source_type)
            elif not enabled:
                missing.append(record)
                missing_indices.append(index)
        if missing:
            clients = []
            try:
                await skill._prepare(ctx, kwargs, missing, clients)
            finally:
                for client in reversed(clients):
                    await client.close()
        index_path = output.with_name(output.stem + ".unified_documents.jsonl")
        for record in records:
            doc = record.get("unified_document")
            if doc:
                record["unified_document_ref"] = {"index_path": str(index_path.resolve()), "document_id": doc["document_id"], "content_hash": doc["content_hash"]}
        write_records(output, records)
        with index_path.open("w", encoding="utf-8") as stream:
            for record in records:
                if record.get("unified_document"):
                    stream.write(json.dumps(record["unified_document"], ensure_ascii=False) + "\n")
        if manager:
            log_path = output.with_name(output.stem + ".fulltext_acquisition_log.jsonl")
            with log_path.open("w", encoding="utf-8") as stream:
                for event in [*manager.fetcher.logs, *manager.logs]:
                    stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        return SkillResult(skill.name, {"output_file": str(output), "total": len(records), "cancelled": bool(ctx.cancel_check and ctx.cancel_check()),
            "pdf_paths": [r.get("pdf_path") for r in records], "unique_pdfs": len({r.get("pdf_path") for r in records if r.get("pdf_path")}),
            "unified_documents": [r.get("unified_document") for r in records], "document_index": str(index_path),
            "relation_ids": [r["relation_id"] for r in records]})
    finally:
        if own_manager:
            await manager.close()
