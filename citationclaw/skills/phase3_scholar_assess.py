"""Phase 3: assess notable citing authors and prepare export-compatible records."""
from __future__ import annotations

import asyncio
import json as _json
from pathlib import Path

from citationclaw.core.author_record_postprocess import AuthorRecordPostprocessor
from citationclaw.core.pipeline_adapter import PipelineAdapter
from citationclaw.core.pipeline_records import read_records
from citationclaw.core.scholar_prefilter import ScholarPreFilter
from citationclaw.core.scholar_search_agent import ScholarSearchAgent, ScholarSearchOutcome
from citationclaw.core.scholar_search_cache import ScholarSearchCache
from citationclaw.skills.base import SkillContext, SkillResult


class ScholarAssessSkill:
    name = "phase3_scholar_assess"

    async def run(self, ctx: SkillContext, **kwargs) -> SkillResult:
        records = read_records(Path(kwargs["input_file"]))
        config = ctx.config
        output_file = Path(kwargs["output_file"])
        output_file.parent.mkdir(parents=True, exist_ok=True)
        if ctx.cancel_check and ctx.cancel_check():
            output_file.write_text("", encoding="utf-8")
            return SkillResult(name=self.name, data={
                "output_file": str(output_file), "total": 0, "relation_ids": [], "cancelled": True,
            })
        adapter = PipelineAdapter()
        prefilter = ScholarPreFilter()
        postprocessor = AuthorRecordPostprocessor(ctx.log)
        records_data = [
            (record["paper"], record["metadata"], record["canonical_title"]) for record in records
        ]
        self_cite_map = {
            index: record["self_citation"].get("is_self_citation", False)
            for index, record in enumerate(records)
        }
        api_snapshots = {index: record["api_authors_snapshot"] for index, record in enumerate(records)}
        pdf_snapshots = {
            index: record.get("pdf_authors_snapshot", []) for index, record in enumerate(records)
        }
        pdf_paths = [Path(record["pdf_path"]) if record.get("pdf_path") else None for record in records]
        progress = ctx.progress or (lambda *_args: None)
        # Build non_self_cite_records (self_cite_map already computed above)
        non_self_cite_records = [
            (paper, metadata, canonical)
            for i, (paper, metadata, canonical) in enumerate(records_data)
            if not self_cite_map.get(i, False)
        ]

        # ── Phase 3: 学者影响力评估（仅非自引论文）──
        ctx.log("=" * 50)
        ctx.log("Phase 3 · 学者影响力评估: 预过滤 + 搜索候选学者")
        ctx.log("=" * 50)

        # Collect authors from NON-self-cite papers only
        non_self_authors: dict = {}
        for paper, metadata, canonical in non_self_cite_records:
            for a in (metadata or {}).get("authors", []):
                name = a.get("name", "").strip()
                if name and name.lower() not in non_self_authors:
                    non_self_authors[name.lower()] = a
        unique_non_self_authors = list(non_self_authors.values())

        # Pre-filter with enriched h-index data
        candidates, non_candidates = prefilter.filter_candidates(unique_non_self_authors)
        ctx.log(
            f"[预过滤] {len(unique_non_self_authors)} 位作者（非自引）→ "
            f"{len(candidates)} 位候选, {len(non_candidates)} 位普通学者"
        )

        # Search candidates per-paper using search LLM (skip self-cite papers)
        cache_dir = kwargs.get("cache_dir")
        identity_scope=getattr(config,'fulltext_enabled',False) and getattr(config,'lazy_fulltext',False)
        def investigation_key(paper,metadata):
            if not identity_scope:return paper.get('paper_title','').lower().strip()
            from citationclaw.core.document_schema import normalize_doi,stable_id
            from citationclaw.core.citation_identity import index_work_id
            doi=normalize_doi((metadata or {}).get('doi'))
            return ('doi:'+doi) if doi else index_work_id(metadata or {}) or stable_id('unresolved_investigation',paper,metadata)
        scholar_cache = kwargs.get("scholar_cache")
        if scholar_cache is None and identity_scope:
            from citationclaw.core.shared_cache import SharedCache
            from citationclaw.core.lazy_reading import DEFAULT_CACHE_ROOT
            from citationclaw.core.document_schema import stable_id
            import hashlib
            version=stable_id('scholar_analysis',config.openai_model,config.openai_base_url,hashlib.sha256(Path(__import__('citationclaw.core.scholar_search_agent',fromlist=['x']).__file__).read_bytes()).hexdigest())
            shared=ctx.extras.get('shared_cache') or SharedCache(config.cache_root or DEFAULT_CACHE_ROOT,enabled=config.cache_enabled)
            scholar_cache=ScholarSearchCache(shared_cache=shared,analysis_version=version)
        if scholar_cache is None:
            scholar_cache=ScholarSearchCache(Path(cache_dir)/'scholar_search.json') if cache_dir else ScholarSearchCache()
        cache_stats = scholar_cache.stats()
        ctx.log(
            f"[学者缓存] 已加载 {cache_stats['total_entries']} 条历史记录"
        )

        scholar_results: dict = {}  # name → {tier, honors, ...}
        search_agent = ScholarSearchAgent(
            api_key=config.openai_api_key,
            base_url=config.openai_base_url,
            model=config.openai_model,
            log_callback=ctx.log,
            metrics=ctx.extras.get('resource_metrics'),
        )

        candidate_names = {c.get("name", "").strip().lower() for c in candidates}
        papers_with_candidates = []
        for paper, metadata, canonical in non_self_cite_records:
            if not metadata:
                continue
            paper_authors = metadata.get("authors", [])
            if any(a.get("name", "").strip().lower() in candidate_names for a in paper_authors):
                papers_with_candidates.append((paper, metadata, canonical))

        n_search = len(papers_with_candidates)
        ctx.log(f"[搜索LLM] {n_search} 篇非自引论文含候选学者，并行搜索 (10 workers)...")

        # Parallel search LLM calls with retry + real-time logging
        search_sem = asyncio.Semaphore(max(1, config.parallel_author_search))
        paper_scholar_map: dict = {}  # paper_title_lower → list of scholar dicts
        investigation_map: dict = {}
        global_seen_keys: set = set()
        global_unique_count = 0
        search_done = 0

        async def _search_one(idx: int, paper: dict, metadata: dict):
            nonlocal search_done, global_unique_count
            title = paper.get("paper_title", "")

            async with search_sem:
                if (ctx.cancel_check and ctx.cancel_check()):
                    return

                # Check cache first
                key=investigation_key(paper,metadata)
                scoped={'canonical_paper_id':key if not key.startswith('unresolved_investigation:') else None} if getattr(scholar_cache,'_shared',None) is not None else {}
                cached = scholar_cache.get_outcome(title,**scoped)
                if cached is not None:
                    cached_scholars = cached["scholars"]
                    investigation_map[key] = {**cached, "from_cache": True, "attempts": []}
                    search_done += 1
                    if cached_scholars:
                        paper_scholar_map[key] = cached_scholars
                        for s in cached_scholars:
                            name_keys = ScholarSearchAgent._extract_name_keys(s.get("name", ""))
                            if not (name_keys & global_seen_keys):
                                global_unique_count += 1
                            global_seen_keys.update(name_keys)
                        labels = "; ".join(f"{s['tier']}: {s['name']}" for s in cached_scholars)
                        ctx.log(f"  [{search_done}/{n_search}] 💾 {title[:45]}... → {labels}")
                    else:
                        ctx.log(f"  [{search_done}/{n_search}] 💾 {title[:45]}... → 已调查，未识别出符合条件的重要学者")
                    return

                # Only classified transient failures may be retried; never cache failures.
                outcome = None
                attempts = []
                for attempt in range(3):
                    try:
                        outcome = await search_agent.search_paper_authors(
                            paper_title=title,
                            authors=metadata.get("authors", []),
                        )
                    except Exception as e:
                        outcome = search_agent._failure(e)
                    if not isinstance(outcome, ScholarSearchOutcome):
                        outcome = ScholarSearchOutcome("uncertain", error={"type": "InvalidOutcome", "message": "Investigation returned no typed status"})
                    attempts.append({"status": outcome.status, "error": outcome.error, "retryable": outcome.retryable})
                    if outcome.status != "failed" or not outcome.retryable or attempt == 2:
                        break
                    await asyncio.sleep(3 * (attempt + 1))

                investigation_map[key] = {
                    "status": outcome.status, "error": outcome.error,
                    "retryable": outcome.retryable, "checked_at": outcome.checked_at,
                    "from_cache": False, "attempts": attempts,
                }
                raw = outcome.scholars

                search_done += 1

                # Process results immediately (real-time logging)
                found = []
                if raw:
                    for r in raw:
                        if r.name and r.tier:
                            found.append({
                                "name": r.name, "tier": r.tier,
                                "honors": [r.honors] if r.honors else [],
                                "affiliation": r.affiliation,
                                "country": r.country, "position": r.position,
                            })
                            name_keys = ScholarSearchAgent._extract_name_keys(r.name)
                            if not (name_keys & global_seen_keys):
                                global_unique_count += 1
                            global_seen_keys.update(name_keys)

                if found:
                    paper_scholar_map[key] = found
                    labels = "; ".join(f"{s['tier']}: {s['name']}" for s in found)
                    ctx.log(f"  [{search_done}/{n_search}] {title[:45]}... → {labels}")
                elif outcome.status == "ok_empty":
                    ctx.log(f"  [{search_done}/{n_search}] {title[:45]}... → 已调查，未识别出符合条件的重要学者")
                else:
                    ctx.log(f"  [{search_done}/{n_search}] {title[:45]}... → 调查未完成: {outcome.status}")

                await scholar_cache.update(title, found, status=outcome.status, checked_at=outcome.checked_at,**scoped)

        try:
            await asyncio.gather(*[
                _search_one(idx, paper, metadata)
                for idx, (paper, metadata, canonical) in enumerate(papers_with_candidates)
            ])
        finally:
            await search_agent.close()
            await scholar_cache.flush()

        cache_final = scholar_cache.stats()
        ctx.log(
            f"Phase 3 完成: {global_unique_count} 位知名学者（去重）/ {n_search} 篇论文"
            f"（缓存命中 {cache_final['hits']} / 新查询 {cache_final['misses']}）"
        )

        # Scholar verification is now integrated into the search prompt
        # (self-verification step 5 in SCHOLAR_SEARCH_PROMPT)

        # ── Build merged JSONL with scholar data ──
        merged_file = output_file
        record_idx = 0
        with open(merged_file, "w", encoding="utf-8") as f:
            for i, (paper, metadata, canonical) in enumerate(records_data):
                is_self = self_cite_map.get(i, False)

                # Look up scholars by paper title (not by author name matching)
                paper_title_key = investigation_key(paper,metadata)
                paper_scholars = [] if is_self else paper_scholar_map.get(paper_title_key, [])

                self_cite_result = {"is_self_citation": is_self, "method": "pre-checked"}

                # PDF download info
                _pdf = pdf_paths[i] if i < len(pdf_paths) else None
                _pdf_ok = _pdf is not None
                _pdf_rel = str(_pdf) if _pdf else ""

                record_idx += 1
                record = adapter.to_legacy_record(
                    paper=paper,
                    metadata=metadata,
                    self_citation=self_cite_result,
                    renowned_scholars=paper_scholars,
                    citing_paper=canonical,
                    record_index=record_idx,
                    api_authors_snapshot=api_snapshots.get(i),
                    pdf_authors_snapshot=pdf_snapshots.get(i),
                    pdf_downloaded=_pdf_ok,
                    pdf_path=_pdf_rel,
                )
                investigation = investigation_map.get(paper_title_key) or {
                    "status": "uncertain", "error": {"type": "NotInvestigated", "message": "Self-citation excluded" if is_self else "No candidates passed the prefilter"},
                    "retryable": False, "attempts": [],
                }
                inner = record[str(record_idx)]
                if getattr(config,'fulltext_enabled',False) and getattr(config,'lazy_fulltext',False):
                    inner['Fulltext_Metadata']=records[i].get('metadata') or {}
                    inner['Fulltext_Review_Status']='not_requested'
                unified = records[i].get("unified_document")
                if unified:
                    if records[i].get("unified_document_ref"):
                        inner["UnifiedDocumentRef"] = records[i]["unified_document_ref"]
                    else:
                        inner["UnifiedDocument"] = unified
                    inner["UnifiedDocument_ID"] = unified["document_id"]
                    inner["document_authors_snapshot"] = records[i].get("document_authors_snapshot", [])
                inner["Scholar_Investigation"] = investigation
                inner["Scholar_Investigation_Status"] = investigation["status"]
                inner["Scholar_Investigation_Error"] = investigation.get("error")
                f.write(_json.dumps(record, ensure_ascii=False) + "\n")

        # ── Affiliation enrichment: fill 未知机构 for top-tier scholars only ──
        if not (ctx.cancel_check and ctx.cancel_check()):
            await postprocessor.enrich_unknown_affiliations(merged_file, config, paper_scholar_map)

        # ── Data validation: fix country labels & detect non-country content ──
        ctx.log("[数据校验] 修正国家标签...")
        fixed_count = 0
        if not (ctx.cancel_check and ctx.cancel_check()):
            fixed_count = await postprocessor.validate_and_fix_records(merged_file, config)
        if fixed_count:
            ctx.log(f"  → 修正了 {fixed_count} 条记录的国家/字段信息")
        exported = [
            next(iter(_json.loads(line).values()))
            for line in output_file.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        return SkillResult(name=self.name, data={
            "output_file": str(output_file), "total": len(records),
            "total_authors": len(unique_non_self_authors),
            "candidates_searched": len(candidates), "scholars_found": global_unique_count,
            "relation_ids": [record["Citation_Relation_ID"] for record in exported],
            "cancelled": bool(ctx.cancel_check and ctx.cancel_check()),
        })

    @staticmethod
    def _deduplicate_authors(papers):
        seen = {}
        for paper in papers:
            for author in paper.get("authors", []):
                name = author.get("name", "").strip().lower()
                if name and name not in seen:
                    seen[name] = author
        return list(seen.values())

    @staticmethod
    def _annotate_papers(papers, scholar_results):
        for paper in papers:
            paper["Renowned_Scholars"] = [
                {
                    "name": author["name"], "tier": scholar_results[author["name"]]["tier"],
                    "honors": scholar_results[author["name"]].get("honors", []),
                }
                for author in paper.get("authors", [])
                if scholar_results.get(author.get("name"), {}).get("tier")
            ]
        return papers
