"""Phase 2a: prepare citation metadata, self-citation flags and author metrics."""
from __future__ import annotations

import asyncio
import json as _json
from pathlib import Path
from typing import List, Optional, Tuple

from citationclaw.core.citation_identity import index_work_id, relation_key
from citationclaw.core.metadata_cache import MetadataCache
from citationclaw.core.metadata_collector import MetadataCollector
from citationclaw.core.pipeline_adapter import PipelineAdapter
from citationclaw.core.pipeline_records import write_records
from citationclaw.core.self_citation import SelfCitationDetector
from citationclaw.skills.base import SkillContext, SkillResult


class MetadataCollectionSkill:
    name = "phase2_metadata"

    async def run(self, ctx: SkillContext, **kwargs) -> SkillResult:
        if ctx.cancel_check and ctx.cancel_check():
            output = Path(kwargs["output_file"])
            write_records(output, [])
            return SkillResult(name=self.name, data={
                "output_file": str(output), "total": 0, "relation_ids": [], "cancelled": True,
            })
        cache_dir = kwargs.get("cache_dir")
        cache = kwargs.get("metadata_cache")
        if cache is None and getattr(ctx.config,'fulltext_enabled',False):
            from citationclaw.core.shared_cache import SharedCache
            from citationclaw.core.lazy_reading import DEFAULT_CACHE_ROOT
            shared=ctx.extras.get('shared_cache') or SharedCache(ctx.config.cache_root or DEFAULT_CACHE_ROOT,enabled=ctx.config.cache_enabled)
            cache=MetadataCache(shared_cache=shared,refresh=ctx.config.refresh_metadata)
        if cache is None:
            cache=MetadataCache(Path(cache_dir)/'metadata.json') if cache_dir else MetadataCache()
        collector = MetadataCollector(
            s2_api_key=getattr(ctx.config, "s2_api_key", None),
            openalex_api_key=getattr(ctx.config, "openalex_api_key", None),
        )
        try:
            return await self._prepare(ctx, kwargs, collector, cache)
        finally:
            try:
                await cache.flush()
            finally:
                await collector.close()

    async def _prepare(self, ctx, kwargs, collector, metadata_cache):
        config = ctx.config
        output_file = Path(kwargs["output_file"])
        result_dir = output_file.parent
        result_dir.mkdir(parents=True, exist_ok=True)
        output_prefix = kwargs.get("output_prefix", "paper")
        citing_files = kwargs.get("citing_files")
        if citing_files is None:
            citing_files = [(Path(kwargs["input_file"]), kwargs.get("target_title", ""))]
        canonical_titles = kwargs.get("canonical_titles") or [title for _, title in citing_files if title]
        target_metadata_map = kwargs.get("target_metadata_map") or {}
        progress = ctx.progress or (lambda *_args: None)
        adapter = PipelineAdapter()

        # 结构化作者提取：WOS→S2→MinerU（有 wos_api_key 时启用）
        _wos_key = getattr(config, 'wos_api_key', '') or ''
        _s2_key_for_fetcher = getattr(config, 's2_api_key', '') or ''
        from citationclaw.core.structured_author_fetcher import StructuredAuthorFetcher
        structured_fetcher: Optional[StructuredAuthorFetcher] = None
        if _wos_key:
            structured_fetcher = StructuredAuthorFetcher(
                wos_api_key=_wos_key,
                s2_api_key=_s2_key_for_fetcher,
                mineru_api_token=getattr(config, 'mineru_api_token', ''),
                openai_api_key=config.effective_light_api_key(),
                openai_base_url=config.effective_light_base_url(),
                model=config.dashboard_model or config.openai_model,
                log_callback=ctx.log,
            )
            ctx.log(f"📋 WOS 结构化作者提取已启用（WOS + S2 双源融合）")
        else:
            ctx.log("⚪ 未配置 WOS Key，使用默认 S2+OpenAlex 流程")
        self_cite_detector = SelfCitationDetector()

        # ── Phase 2a: 查询目标论文作者（用于自引检测）──
        target_authors_map: dict = {}  # canonical → [{name, affiliation}]
        for ct in (canonical_titles or []):
            if ctx.cancel_check and ctx.cancel_check():
                break
            ctx.log(f"[自引检测] 查询目标论文作者: {ct[:50]}...")
            try:
                target_meta = (target_metadata_map or {}).get(ct)
                if not target_meta:
                    target_meta = await collector.collect(ct)
                if target_meta:
                    target_authors_map[ct] = target_meta.get("authors", [])
                    names = [a.get("name", "") for a in target_authors_map[ct]]
                    ctx.log(f"  → 找到 {len(names)} 位作者: {', '.join(names[:5])}")
                else:
                    target_authors_map[ct] = []
            except Exception:
                target_authors_map[ct] = []

        # ── Phase 2b: 作者信息采集 (structured APIs) ──
        ctx.log("=" * 50)
        _s2_key = getattr(config, 's2_api_key', '') or ''
        if _s2_key:
            ctx.log(
                f"Phase 2 · 作者信息采集: S2 优先模式 (API Key: {_s2_key[:6]}***) — 高速并行查询"
            )
        else:
            ctx.log(
                "Phase 2 · 作者信息采集: S2 优先模式 (无 API Key — 免费限速 1req/s，建议填入 S2 Key 提速)"
            )
        ctx.log("=" * 50)

        # Flatten all Phase 1 files into papers
        all_papers: List[Tuple[dict, str]] = []  # (paper_dict, canonical_title)
        for citing_file, canonical in citing_files:
            citing_file = Path(citing_file)
            if not citing_file.exists():
                continue
            flat = adapter.flatten_phase1_file(citing_file)
            for p in flat:
                target_title = canonical or (p.get("target_metadata") or {}).get("title") or p.get("Citing_Paper", "")
                all_papers.append((p, target_title))

        total = len(all_papers)
        if total == 0:
            ctx.log("Phase 1 未找到任何施引论文")
        ctx.log(f"共 {total} 篇施引论文待查询")

        # Query metadata for each paper (parallel, 10 workers)
        all_author_dicts: List[dict] = []
        s2_author_ids: dict = {}
        oa_author_ids: dict = {}
        api_hits = 0
        api_queries = 0

        # Dedup first
        seen_dedup: set = set()
        deduped_papers: List[Tuple[int, dict, str]] = []  # (original_index, paper, canonical)
        for i, (paper, canonical) in enumerate(all_papers):
            title = paper["paper_title"]
            link = paper["paper_link"]
            target = paper.get("target_metadata") or {}
            dedup_key = f"{index_work_id(paper.get('metadata') or {}) or link or title.lower()}::{index_work_id(target) or canonical}"
            if dedup_key in seen_dedup:
                continue
            seen_dedup.add(dedup_key)
            deduped_papers.append((i, paper, canonical))

        total = len(deduped_papers)
        ctx.log(f"去重后 {total} 篇，开始并行查询 (10 workers)...")

        # Parallel fetch with semaphore
        sem = asyncio.Semaphore(10)
        results_slots: List[Optional[dict]] = [None] * total  # ordered results

        async def _fetch_one(idx: int, paper: dict, canonical: str):
            nonlocal api_hits, api_queries
            async with sem:
                if (ctx.cancel_check and ctx.cancel_check()):
                    return
                title = paper["paper_title"]
                paper_link = paper.get("paper_link", "")
                try:
                    if getattr(metadata_cache,'_shared',None) is not None:
                        cached=paper.get('metadata') or await metadata_cache.get(doi=paper.get('doi',''),title=title,
                            canonical_paper_id=paper.get('canonical_paper_id') or index_work_id(paper))
                    else:
                        cached = paper.get("metadata") or await metadata_cache.get(title=title)
                    if cached:
                        metadata = cached
                        api_hits += 1
                    else:
                        # WOS→S2→OpenAlex 结构化提取（有 wos_api_key 时优先）
                        wos_authors = []
                        wos_source = ""
                        if structured_fetcher:
                            try:
                                wos_authors, wos_source = await structured_fetcher.fetch(title)
                            except Exception:
                                wos_authors = []

                        if wos_authors:
                            # WOS/S2 结构化结果直接使用，跳过 collector
                            metadata = {
                                "title": title,
                                "doi": "", "s2_id": "", "arxiv_id": "",
                                "year": paper.get("paper_year"),
                                "cited_by_count": 0, "influential_citation_count": 0,
                                "pdf_url": "", "oa_pdf_url": "", "venue": "",
                                "authors": wos_authors,
                                "sources": [wos_source],
                            }
                        else:
                            # Fallback: S2-first via collector
                            metadata = await collector.collect(title, paper_url=paper_link)

                        if metadata:
                            await metadata_cache.update(metadata.get("doi", ""), title, metadata)
                        api_queries += 1

                    # ── DEBUG: per-paper author detail ──
                    if metadata:
                        _src = ",".join(metadata.get("sources", [])) or "?"
                        _authors = metadata.get("authors", [])
                        ctx.log(
                            f"  ┌─[{_src}] {title[:52]}"
                        )
                        for _a in _authors[:10]:
                            _n = _a.get("name", "?")
                            _af = (_a.get("affiliation", "") or "—")[:45]
                            _afsrc = f" [{_a['affiliation_source']}]" if _a.get("affiliation_source") else ""
                            ctx.log(f"  │  {_n} | {_af}{_afsrc}")
                        if len(_authors) > 10:
                            ctx.log(f"  │  …共 {len(_authors)} 位")
                        ctx.log("  └─")

                    results_slots[idx] = metadata
                except Exception as e:
                    # Don't let one paper's API failure crash the entire batch
                    ctx.log(f"  metadata 查询异常 ({title[:40]}): {str(e)[:60]}")
                    results_slots[idx] = None

        try:
            tasks = [
                _fetch_one(idx, paper, canonical)
                for idx, (_, paper, canonical) in enumerate(deduped_papers)
            ]
            await asyncio.gather(*tasks)
        finally:
            await metadata_cache.flush()

        # Build records_data in order and log sequentially
        records_data: List[Tuple[dict, Optional[dict], str]] = []
        gs_fallback_count = 0
        for idx, (orig_i, paper, canonical) in enumerate(deduped_papers):
            metadata = results_slots[idx]

            # Build GS author list from Phase 1 data (always available as fallback)
            import re as _re
            gs_authors = []
            for key in (paper.get("authors_raw") or {}):
                m = _re.match(r'author_\d+_(.*)', key)
                name = m.group(1) if m else key
                if name:
                    gs_authors.append({"name": name, "affiliation": "", "country": ""})

            if metadata is None:
                # All APIs failed → build from GS data entirely
                gs_fallback_count += 1
                metadata = {
                    "title": paper.get("paper_title", ""),
                    "year": paper.get("paper_year"),
                    "doi": "", "s2_id": "", "arxiv_id": "",
                    "cited_by_count": 0, "influential_citation_count": 0,
                    "pdf_url": "", "oa_pdf_url": "", "venue": "",
                    "authors": gs_authors,
                    "sources": [paper.get("source", "scholar")],
                }
            elif not metadata.get("authors") and gs_authors:
                # API found paper but returned no authors → use GS authors
                metadata["authors"] = gs_authors

            # Final check: if STILL no authors, try filtering empty-name entries
            # (S2 sometimes returns authors with IDs but no names)
            if metadata.get("authors"):
                valid_authors = [a for a in metadata["authors"] if a.get("name", "").strip()]
                if not valid_authors and gs_authors:
                    metadata["authors"] = gs_authors
                elif valid_authors:
                    metadata["authors"] = valid_authors

            # Cap unreasonable author counts (e.g. arXiv consortium papers)
            _MAX_AUTHORS = 100
            if metadata.get("authors") and len(metadata["authors"]) > _MAX_AUTHORS:
                ctx.log(
                    f"  ⚠ {paper['paper_title'][:40]}... 有 {len(metadata['authors'])} 位作者，"
                    f"截断为前 {_MAX_AUTHORS} 位"
                )
                metadata["authors"] = metadata["authors"][:_MAX_AUTHORS]

            src_tag = ",".join(metadata.get("sources", [])) or "scholar"
            n_authors = len(metadata.get("authors", []))
            ctx.log(
                f"  [{idx+1}/{total}] [{src_tag}] {paper['paper_title'][:55]}... ({n_authors} 位作者)"
            )

            # Collect authors + IDs for Phase 3 enrichment
            for a in (metadata or {}).get("authors", []):
                all_author_dicts.append(a)
                name_lower = a.get("name", "").lower()
                s2_id = a.get("s2_id", "")
                oa_id = a.get("openalex_id", "")
                if s2_id:
                    s2_author_ids[name_lower] = s2_id
                if oa_id:
                    oa_author_ids[name_lower] = oa_id

            records_data.append((paper, metadata, canonical))
            progress(idx + 1, total)

        api_found = len(records_data) - gs_fallback_count
        ctx.log(
            f"Phase 2 完成: API找到 {api_found} / GS兜底 {gs_fallback_count} / "
            f"缓存 {api_hits} / 共 {len(records_data)} 篇"
        )

        # ── DEBUG: save per-paper author breakdown to JSON ──
        try:
            import json as _dbg_json
            _debug_records = []
            for _i, (_paper, _meta, _canon) in enumerate(records_data):
                _debug_records.append({
                    "idx": _i + 1,
                    "title": _paper.get("paper_title", ""),
                    "canonical": _canon,
                    "source": ",".join((_meta or {}).get("sources", [])) or "gs_fallback",
                    "authors": [
                        {
                            "name": _a.get("name", ""),
                            "affiliation": _a.get("affiliation", ""),
                            "affiliation_source": _a.get("affiliation_source", ""),
                            "s2_id": _a.get("s2_id", ""),
                        }
                        for _a in (_meta or {}).get("authors", [])
                    ],
                })
            _debug_file = result_dir / f"{output_prefix}_author_debug.json"
            _debug_file.write_text(
                _dbg_json.dumps(_debug_records, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            ctx.log(f"📄 作者调试文件: {_debug_file}")
        except Exception as _e:
            ctx.log(f"调试文件保存失败: {_e}")

        if gs_fallback_count > len(records_data) * 0.5:
            ctx.log(
                f"⚠ {gs_fallback_count} 篇论文 API 未找到（S2/OpenAlex 均未收录），"
                f"作者信息仅来自 Google Scholar（无机构），PDF 下载来源有限"
            )

        # ── Self-citation detection (BEFORE PDF download — skip downloading self-citations) ──
        ctx.log("[自引检测] 标记自引论文...")
        self_cite_map: dict = {}  # index → bool
        self_cite_count = 0
        for i, (paper, metadata, canonical) in enumerate(records_data):
            target_authors = (
                (paper.get("target_metadata") or {}).get("authors")
                or target_authors_map.get(canonical, [])
            )
            paper_authors = (metadata or {}).get("authors", [])
            result = self_cite_detector.check(target_authors, paper_authors)
            is_self = result.get("is_self_citation", False)
            self_cite_map[i] = is_self
            if is_self:
                self_cite_count += 1
                matched = result.get("matched_pair", ("?", "?"))
                ctx.log(
                    f"  ↩️ 自引: {paper.get('paper_title', '')[:40]}... "
                    f"(匹配: {matched[0]} ↔ {matched[1]})"
                )

        non_self_count = len(records_data) - self_cite_count
        ctx.log(
            f"[自引检测] {self_cite_count} 篇自引 / {non_self_count} 篇需分析 / {len(records_data)} 篇总计"
        )

        # Snapshot API authors NOW — before any enrichment (for Excel comparison)
        import copy
        api_snapshots: dict = {}  # idx → raw API author list (deep copy)
        for idx, (paper, metadata, canonical) in enumerate(records_data):
            api_snapshots[idx] = copy.deepcopy((metadata or {}).get("authors", []))

        # ── Phase 2c: 查询作者 h-index (S2 author API) ──
        # Deduplicate authors for enrichment
        seen_authors: dict = {}
        for a in all_author_dicts:
            name = a.get("name", "").strip()
            if name and name.lower() not in seen_authors:
                seen_authors[name.lower()] = a
        unique_authors = list(seen_authors.values())

        # Batch lookup author details via OpenAlex Author API (parallel)
        # Gets h-index AND fills in missing affiliation/country/citation_count
        author_details: dict = {}  # name_lower → {h_index, affiliation, country, citation_count}
        oa_lookups = [(name, oid) for name, oid in oa_author_ids.items() if oid]

        if oa_lookups:
            ctx.log(f"[作者详情] 并行查询 {len(oa_lookups)} 位作者 (OpenAlex Author API)...")
            detail_sem = asyncio.Semaphore(10)

            async def _fetch_author_detail(name_lower: str, oid: str):
                async with detail_sem:
                    try:
                        data = await collector.openalex.get_author(oid)
                        if data:
                            author_details[name_lower] = {
                                "h_index": data.get("h_index", 0),
                                "affiliation": data.get("affiliation", ""),
                                "citation_count": data.get("citation_count", 0),
                            }
                    except Exception:
                        pass

            await asyncio.gather(*[_fetch_author_detail(n, o) for n, o in oa_lookups])

            enriched_h = 0
            enriched_affil = 0
            # Enrich all author dicts: h-index, affiliation, citation_count
            for a in all_author_dicts:
                name_lower = a.get("name", "").strip().lower()
                detail = author_details.get(name_lower)
                if not detail:
                    continue
                if detail.get("h_index") and not a.get("h_index"):
                    a["h_index"] = detail["h_index"]
                    enriched_h += 1
                if detail.get("affiliation") and not a.get("affiliation"):
                    a["affiliation"] = detail["affiliation"]
                    enriched_affil += 1
                if detail.get("citation_count") and not a.get("citation_count"):
                    a["citation_count"] = detail["citation_count"]

            # Also enrich in records_data (for adapter output)
            for _, metadata, _ in records_data:
                if not metadata:
                    continue
                for a in metadata.get("authors", []):
                    name_lower = a.get("name", "").strip().lower()
                    detail = author_details.get(name_lower)
                    if not detail:
                        continue
                    if detail.get("h_index") and not a.get("h_index"):
                        a["h_index"] = detail["h_index"]
                    if detail.get("affiliation") and not a.get("affiliation"):
                        a["affiliation"] = detail["affiliation"]
                    if detail.get("citation_count") and not a.get("citation_count"):
                        a["citation_count"] = detail["citation_count"]

            # Enrich unique_authors for prefilter
            for a in unique_authors:
                name_lower = a.get("name", "").strip().lower()
                detail = author_details.get(name_lower)
                if detail and detail.get("h_index") and not a.get("h_index"):
                    a["h_index"] = detail["h_index"]
                if detail and detail.get("affiliation") and not a.get("affiliation"):
                    a["affiliation"] = detail["affiliation"]

            ctx.log(
                f"  → h-index: {enriched_h} 位补充 / 机构: {enriched_affil} 位补充 / "
                f"共 {len(author_details)} 位查到详情"
            )

        # NOTE: S2 Author API fallback moved to AFTER PDF parse
        # (PDF extraction provides affiliations for most authors,
        #  S2 Author API only needed for the remaining few)
        prepared = []
        for index, (paper, metadata, canonical) in enumerate(records_data):
            target = paper.get("target_metadata") or target_metadata_map.get(canonical) or {}
            paper["target_metadata"] = target
            identity = {
                "Target_Paper_ID": index_work_id(target),
                "Citing_Paper_ID": index_work_id(metadata or {}),
                "Citing_Paper": canonical,
                "Paper_Link": paper.get("paper_link", ""),
                "Paper_Title": paper.get("paper_title", ""),
            }
            prepared.append({
                "relation_id": relation_key(identity),
                "paper": paper,
                "metadata": metadata,
                "canonical_title": canonical,
                "self_citation": {"is_self_citation": self_cite_map.get(index, False), "method": "pre-checked"},
                "api_authors_snapshot": api_snapshots.get(index, []),
                "pdf_path": None,
                "pdf_authors_snapshot": [],
            })
        write_records(output_file, prepared)
        return SkillResult(name=self.name, data={
            "output_file": str(output_file), "total": len(prepared),
            "reused": api_hits, "queried": api_queries, "self_citations": self_cite_count,
            "relation_ids": [record["relation_id"] for record in prepared],
            "cancelled": bool(ctx.cancel_check and ctx.cancel_check()),
        })
