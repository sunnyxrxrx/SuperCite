"""Phase 4: assess notable citing authors and prepare export-compatible records."""
from __future__ import annotations

import asyncio
import json as _json
from pathlib import Path

from citationclaw.core.author_record_postprocess import AuthorRecordPostprocessor
from citationclaw.core.citation_identity import document_key
from citationclaw.core.pipeline_adapter import PipelineAdapter
from citationclaw.core.pipeline_records import read_records
from citationclaw.core.scholar_prefilter import ScholarPreFilter
from citationclaw.core.scholar_search_agent import ScholarSearchAgent
from citationclaw.core.scholar_search_cache import ScholarSearchCache
from citationclaw.skills.base import SkillContext, SkillResult


class ScholarAssessSkill:
    name = "phase4_scholar_assess"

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
        if kwargs.get("scholar_cache") is None:
            from citationclaw.core.scholar_investigation import VERIFIED_AUTHOR_CACHE, run_assessment
            cache_dir = Path(kwargs.get("cache_dir") or "data/cache") / VERIFIED_AUTHOR_CACHE
            ctx.log("Phase 4 · 施引学者身份与荣誉核验")
            data = await run_assessment(records, output_file, kwargs.get("descriptions"), ctx, cache_dir)
            return SkillResult(name=self.name, data=data)

        # Legacy callers injecting the previous paper-level cache.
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

        # ── Phase 4: 学者影响力评估（仅非自引论文）──
        ctx.log("=" * 50)
        ctx.log("Phase 4 · 学者影响力评估: 预过滤 + 搜索候选学者")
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
        scholar_cache = kwargs.get("scholar_cache") or (
            ScholarSearchCache(Path(cache_dir) / "scholar_search.json") if cache_dir else ScholarSearchCache()
        )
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
        )

        search_agent.distinguish_failures = True
        candidate_names = {c.get("name", "").strip().lower() for c in candidates}
        papers_with_candidates = {}
        for paper, metadata, canonical in non_self_cite_records:
            if not metadata:
                continue
            paper_authors = metadata.get("authors", [])
            if any(a.get("name", "").strip().lower() in candidate_names for a in paper_authors):
                key = document_key(paper, metadata)
                if key and (key not in papers_with_candidates or
                            len(paper_authors) > len(papers_with_candidates[key][1].get("authors", []))):
                    papers_with_candidates[key] = (paper, metadata)

        n_search = len(papers_with_candidates)
        ctx.log(f"[搜索LLM] {n_search} 篇独立非自引论文含候选学者，并发 {max(1, config.parallel_author_search)}")

        # Parallel search LLM calls with retry + real-time logging
        search_sem = asyncio.Semaphore(max(1, config.parallel_author_search))
        paper_scholar_map: dict = {}
        failures = set()
        global_seen_keys: set = set()
        global_unique_count = 0
        search_done = 0

        async def _search_one(idx: int, key: str, paper: dict, metadata: dict):
            nonlocal search_done, global_unique_count
            title = paper.get("paper_title", "")

            async with search_sem:
                if (ctx.cancel_check and ctx.cancel_check()):
                    return

                # Check cache first
                # Old title-only negatives could include transient API failures.
                cache_key = f"work:v2:{key}"
                cached_scholars = scholar_cache.get(cache_key)
                if cached_scholars is not None:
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
                        ctx.log(f"  [{search_done}/{n_search}] 💾 {title[:45]}... → 无知名学者")
                    return

                # Retry up to 2 times on connection errors
                raw = []
                for attempt in range(3):
                    try:
                        raw = await search_agent.search_paper_authors(
                            paper_title=title,
                            authors=metadata.get("authors", []),
                        )
                        break  # Success
                    except Exception as e:
                        if attempt < 2:
                            await asyncio.sleep(3 * (attempt + 1))  # 3s, 6s backoff
                        else:
                            ctx.log(f"  [{idx+1}/{n_search}] {title[:45]}... → ⚠ 失败: {str(e)[:40]}")
                            raw = None

                search_done += 1

                # Process results immediately (real-time logging)
                if raw is None:
                    failures.add(key)
                    ctx.log(f"  [{search_done}/{n_search}] {title[:45]}... → 核验未完成，未缓存")
                    return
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

                if raw and not found:
                    failures.add(key)
                    ctx.log(f"  [{search_done}/{n_search}] {title[:45]}... → 学者信息不完整，未缓存")
                    return
                if found:
                    paper_scholar_map[key] = found
                    labels = "; ".join(f"{s['tier']}: {s['name']}" for s in found)
                    ctx.log(f"  [{search_done}/{n_search}] {title[:45]}... → {labels}")
                else:
                    ctx.log(f"  [{search_done}/{n_search}] {title[:45]}... → 无知名学者")

                # Store to cache (both found and not-found)
                await scholar_cache.update(cache_key, found)

        try:
            await asyncio.gather(*[
                _search_one(idx, key, paper, metadata)
                for idx, (key, (paper, metadata)) in enumerate(papers_with_candidates.items())
            ])
        finally:
            await search_agent.close()
            await scholar_cache.flush()

        cache_final = scholar_cache.stats()
        ctx.log(
            f"Phase 4 完成: {global_unique_count} 位知名学者（去重）/ {n_search} 篇论文"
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

                key = document_key(paper, metadata)
                paper_scholars = [] if is_self else paper_scholar_map.get(key, [])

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
                status = ("self_citation" if is_self else "search_failed" if key in failures
                          else "matched" if paper_scholars else "not_found" if key in papers_with_candidates
                          else "not_searched")
                next(iter(record.values()))["scholar_search_status"] = status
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
            "candidate_papers": n_search, "search_failures": len(failures),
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
