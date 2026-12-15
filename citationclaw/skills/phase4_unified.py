"""Unified-document entry point; reuses CitationExtractSkill extraction/review."""
import json
from pathlib import Path
from citationclaw.skills.base import SkillResult
from citationclaw.core.citation_identity import relation_key
from citationclaw.core.unified_document import UnifiedDocument
from citationclaw.core.unified_citations import citation_contexts, bind_verified_items
from citationclaw.core.evidence_audit import enrich_evidence
from citationclaw.core.evidence_audit import error_record
from citationclaw.config.prompt_loader import PromptLoader


def load_document_ref(ref, run_dir):
    path = Path(ref["index_path"]).resolve()
    if not path.is_relative_to(Path(run_dir).resolve()):
        raise ValueError("Document index must stay inside the current run directory")
    if path.stat().st_size > 100_000_000:
        raise ValueError("Document index exceeds size limit")
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            value = json.loads(line)
            if value.get("document_id") == ref["document_id"]:
                if value.get("content_hash") != ref.get("content_hash"):
                    raise ValueError("Document reference content hash differs from index")
                return value
    raise ValueError("Referenced document missing from index")


async def run_unified(skill, ctx, kwargs):
    enabled=getattr(ctx.config,'fulltext_enabled',False) and getattr(ctx.config,'lazy_fulltext',False)
    session=None
    if enabled:
        from citationclaw.core.lazy_reading import LazyReadingSession
        session=kwargs.get('reading_session') or LazyReadingSession(ctx.config,Path(kwargs['output_file']).parent,metrics=ctx.extras.get('resource_metrics'),cache=ctx.extras.get('shared_cache'))
        kwargs={**kwargs,'_stage3_session':session}
    try:
        return await _run_unified(skill,ctx,kwargs)
    finally:
        if session:
            try:session.save(session.plan)
            finally:await session.close()


async def _run_unified(skill, ctx, kwargs):
    papers = skill._read_jsonl(Path(kwargs["input_file"]))
    session=kwargs.get('_stage3_session')
    if session:
        from citationclaw.core.lazy_reading import plan_relations
        session.plan=plan_relations(papers,fulltext_budget=ctx.config.fulltext_budget,relation_limit=kwargs.get('relation_limit',0))
    used_documents={}
    documents = kwargs.get("unified_documents")
    results, evidence = [], []
    stats = {"total": len(papers), "extracted": 0, "model_failed": 0, "no_context": 0, "document_missing": 0}
    for index, paper in enumerate(papers):
        if session and not session.plan[index]['selected']:
            paper.update(Fulltext_Review_Status='not_checked',Fulltext_Exclusion_Reason=session.plan[index]['reason'],
                Citation_Descriptions=[],Citation_Evidence=[],Citation_Evidence_Status='not_checked',citing_desc_source='not_checked',Citing_Description='未进入本轮正文核查')
            results.append(paper)
            continue
        raw = (documents[index] if isinstance(documents, list) and index < len(documents) else
               documents.get(relation_key(paper)) if isinstance(documents, dict) else None)
        raw = raw or paper.get("UnifiedDocument") or paper.get("unified_document")
        if not raw and paper.get("UnifiedDocumentRef"):
            try:
                raw = load_document_ref(paper["UnifiedDocumentRef"], Path(kwargs["input_file"]).parent)
            except Exception as error:
                paper.update(Citation_Evidence_Error=error_record(error), Citation_Evidence_Status="document_invalid",
                    Citation_Descriptions=[], Citation_Evidence=[], citing_desc_source="document_invalid", Citing_Description="统一文档索引不可用")
                results.append(paper)
                continue
        if not raw:
            if session:
                paper.setdefault('Target_Metadata',(kwargs.get('target_metadata_map') or {}).get(paper.get('Target_Paper_ID')) or {})
                raw=await session.document(paper)
        if not raw:
            paths = kwargs.get("pdf_paths") or []
            path = paths[index] if index < len(paths) else paper.get("PDF_Path")
            if path and Path(path).is_file():
                from citationclaw.core.pdf_document_adapter import PDFDocumentAdapter
                from types import SimpleNamespace
                c = SimpleNamespace(canonical_paper_id=paper.get("Citing_Paper_ID") or "unknown", version_id="unknown", provider="legacy_pdf",
                    url=paper.get("PDF_Source_URL") or None, source_type="pdf")
                raw = PDFDocumentAdapter().from_path(path, c)
                # Do not invent an original download URL for legacy local files.
                raw.source_url = paper.get("PDF_Source_URL") or None
        paper["Citation_Descriptions"], paper["Citation_Evidence"] = [], []
        if not raw:
            paper.update(citing_desc_source="unavailable", Citation_Evidence_Status="document_missing", Citing_Description="全文不可用")
            stats["document_missing"] += 1
            results.append(paper)
            continue
        doc = UnifiedDocument.from_dict(raw)
        used_documents[doc.document_id]=doc
        target_title = paper.get("Citing_Paper") or kwargs.get("target_title", "")
        target = paper.get("Target_Metadata") or (kwargs.get("target_metadata_map") or {}).get(paper.get("Target_Paper_ID")) or {}
        target = {"title": target_title, "authors": kwargs.get("target_authors", []), "year": kwargs.get("target_year"), **target}
        provenance = {"target_paper_id": paper.get("Target_Paper_ID"), "citing_paper_id": paper.get("Citing_Paper_ID") or doc.canonical_paper_id,
            "relation_id": relation_key(paper), "document_id": doc.document_id, "source_type": doc.source_type,
            "source_url": doc.source_url, "version_id": doc.version_id, "content_hash": doc.content_hash,
            "document_version": doc.version_id, "document_hash": doc.content_hash}
        paper.update(provenance)
        identity_conflict = paper.get("canonical_citing_paper_id") and paper["canonical_citing_paper_id"] != doc.canonical_paper_id
        if doc.parse_status not in {"ok", "partial"} or identity_conflict:
            paper.update(Citation_Evidence_Status="document_invalid", citing_desc_source="document_invalid", Citing_Description="全文解析或身份核验未通过")
            results.append(paper)
            continue
        contexts = citation_contexts(doc, target)
        if session:
            from citationclaw.core.selective_reader import initial_contexts
            contexts,scope=initial_contexts(doc,target,budget=ctx.config.reading_budget)
            paper['Reading_Scope']=scope
            paper['Fulltext_Review_Status']='located_pending_analysis' if contexts else 'read_no_target_context'
            session.plan[index]['fulltext_checked']=True
        paper["Citation_Evidence"] = contexts
        if not contexts:
            paper.update(Citation_Evidence_Status="no_context", citing_desc_source="document_no_context", Citing_Description="当前文档未定位到目标引用")
            stats["no_context"] += 1
        elif not ctx.config.effective_light_api_key() and session is None:
            paper.update(Citation_Evidence_Status="not_configured", citing_desc_source="model_not_configured", Citing_Description="已定位原文；未配置用途分析模型")
        else:
            async def extract():
                model_ctx=ctx
                if session:
                    from dataclasses import replace
                    previous=ctx.extras.get('model_audit')
                    def audit(event):
                        session.metrics.model_audit(event)
                        if previous:previous(event)
                    model_ctx=replace(ctx,extras={**ctx.extras,'model_audit':audit})
                result=await skill._llm_extract(model_ctx, PromptLoader(), getattr(ctx.config, "dashboard_model", "") or ctx.config.openai_model,
                    paper.get("Paper_Title") or doc.title, target["title"], contexts)
                extract.last_error=getattr(skill,'last_model_error',None)
                return result
            cache_state=None
            if session:
                from citationclaw.core.evidence_cache import analyze_cached,analysis_version
                target={**target,'_target_id':paper.get('Target_Paper_ID')}
                version=analysis_version(ctx.config,doc,reading_budget=ctx.config.reading_budget,tag=ctx.config.analysis_version_tag)
                items,cache_state,cache_error=await analyze_cached(session.cache,session.metrics,doc,target,contexts,version,extract,
                    refresh=ctx.config.refresh_evidence,configured=bool(ctx.config.effective_light_api_key()),secrets=(ctx.config.effective_light_api_key(),))
                paper['Analysis_Version']=version
                paper['Evidence_Cache_Status']=cache_state
                if cache_error:paper['Citation_Evidence_Error']=cache_error
            else:items=await extract()
            if items is None:
                stats["model_failed"] += cache_state!='not_configured'
                paper.update(Citation_Evidence_Status="model_failed", citing_desc_source="llm_failed", Citing_Description="引用用途分析失败")
                paper["Citation_Evidence_Error"] = paper.get('Citation_Evidence_Error') or getattr(skill, "last_model_error", None)
                if cache_state=='not_configured':
                    paper.update(Citation_Evidence_Status='not_configured',citing_desc_source='model_not_configured')
            else:
                items = [enrich_evidence(item, provenance) for item in bind_verified_items(items, contexts, doc)]
                for item in items:
                    if paper.get("Is_Self_Citation") is True:
                        item.update(include_in_positive_findings=False, exclusion_reason="self_citation")
                paper["Citation_Descriptions"] = items
                paper["Citing_Description"] = "\n".join(skill._format_output(item) for item in items)
                paper["citing_desc_source"] = doc.source_type
                paper["Citation_Evidence_Status"] = "reviewed" if items else "no_verified_quotes"
                if cache_state=='hit':paper['Citation_Evidence_Status']='reviewed_cached'
                stats["extracted"] += bool(items)
                evidence.extend(items)
        paper["UnifiedDocument_ID"] = doc.document_id
        results.append(paper)
    output = Path(kwargs["output_file"])
    output.parent.mkdir(parents=True, exist_ok=True)
    if session:
        index_path=output.with_name(output.stem+'.unified_documents.jsonl')
        with index_path.open('w',encoding='utf-8') as stream:
            for doc in used_documents.values():stream.write(json.dumps(doc.to_dict(),ensure_ascii=False)+'\n')
        for paper in results:
            doc=used_documents.get(paper.get('document_id'))
            if doc:paper['UnifiedDocumentRef']={'index_path':str(index_path.resolve()),'document_id':doc.document_id,'content_hash':doc.content_hash}
    with output.open("w", encoding="utf-8") as stream:
        for paper in results:
            stream.write(json.dumps(paper, ensure_ascii=False) + "\n")
    sidecar = output.with_suffix(".evidence.jsonl")
    with sidecar.open("w", encoding="utf-8") as stream:
        for paper in results:
            stream.write(json.dumps({"relation_id": relation_key(paper), "status": paper.get("Citation_Evidence_Status"),
                "document_id": paper.get("document_id"), "source_type": paper.get("source_type"),
                "contexts": paper.get("Citation_Evidence", []), "paragraphs": paper.get("Citation_Descriptions", [])}, ensure_ascii=False) + "\n")
    flat = output.with_name(output.stem + ".citation_evidence.jsonl")
    with flat.open("w", encoding="utf-8") as stream:
        for item in evidence:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    return SkillResult(skill.name, {"output_file": str(output), "evidence_file": str(sidecar), "citation_evidence_file": str(flat), **stats})
