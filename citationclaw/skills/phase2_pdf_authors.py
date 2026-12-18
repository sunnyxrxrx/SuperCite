"""Phase 2b: obtain PDFs, parse text and merge publication-time author data."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from pathlib import Path
from typing import List, Optional

from citationclaw.core.affiliation_validator import AffiliationValidator
from citationclaw.core.pdf_author_extractor import PDFAuthorExtractor
from citationclaw.core.pdf_downloader import PDFDownloader
from citationclaw.core.pdf_mineru_parser import MinerUParser
from citationclaw.core.pdf_parse_cache import PDFParseCache
from citationclaw.core.pipeline_records import read_records, write_records
from citationclaw.skills.base import SkillContext, SkillResult


class PDFAuthorsSkill:
    name = "phase2_pdf_authors"

    async def run(self, ctx: SkillContext, **kwargs) -> SkillResult:
        records = read_records(Path(kwargs["input_file"]))
        if ctx.cancel_check and ctx.cancel_check():
            output = Path(kwargs["output_file"])
            write_records(output, records)
            return SkillResult(name=self.name, data={
                "output_file": str(output), "total": len(records), "cancelled": True,
                "pdf_paths": [record.get("pdf_path") for record in records],
                "relation_ids": [record["relation_id"] for record in records],
            })
        clients = []
        try:
            if kwargs.get("prefer_structured"):
                from citationclaw.core.structured_fulltext import prepare_structured_evidence

                await prepare_structured_evidence(records, ctx.config, cancel=ctx.cancel_check)
                located = sum(bool(r.get("structured_contexts")) for r in records)
                ctx.log(f"[HTML/TEI] 已定位 {located} 条关系，其余走 PDF")
            return await self._prepare(ctx, kwargs, records, clients)
        finally:
            for client in reversed(clients):
                try:
                    await client.close()
                except Exception as error:
                    ctx.log(f"[PDF authors] client cleanup failed: {type(error).__name__}")

    async def _prepare(self, ctx, kwargs, records, clients):
        config = ctx.config
        cache_dir = kwargs.get("cache_dir")
        parsed_dir = Path(cache_dir) / "pdf_parsed" if cache_dir else None
        records_data = [
            (record["paper"], record["metadata"], record["canonical_title"]) for record in records
        ]
        self_cite_map = {
            index: record["self_citation"].get("is_self_citation", False)
            for index, record in enumerate(records)
        }
        self_cite_count = sum(bool(value) for value in self_cite_map.values())
        pdf_snapshots = {}
        progress = ctx.progress or (lambda *_args: None)
        # ── Phase 2 · PDF 下载 + 解析 + 交叉验证 ──
        ctx.log("=" * 50)
        ctx.log("Phase 2 · PDF 并行下载 + MinerU 解析 + 作者交叉验证")
        ctx.log(
            "[PDF下载提示] 即将进入 Phase 2 PDF 下载，下载过程中可能会打开浏览器窗口进行自动化下载。"
            "若出现登录、机构访问、Cloudflare 或验证码页面，请手动完成验证后保持浏览器打开。"
            "通常情况下，验证只需要完成一次，后续下载会复用登录状态和验证结果。"
        )
        ctx.log("=" * 50)

        downloader = PDFDownloader(
            cache_dir=Path(cache_dir) / "pdf_cache" if cache_dir else None,
            scraper_api_keys=config.scraper_api_keys if config.citation_source == "google_scholar" else [],
            llm_api_key=config.openai_api_key,
            llm_base_url=config.openai_base_url,
            llm_model=getattr(config, 'dashboard_model', '') or config.openai_model,
            cdp_debug_port=getattr(config, 'cdp_debug_port', 0),
            prefer_open_access=config.citation_source in ("semantic_scholar", "openalex"),
        )
        clients.append(downloader)
        parser = MinerUParser(
            **({"output_base": parsed_dir} if parsed_dir else {}),
            log_callback=ctx.log,
            mineru_api_token=getattr(config, 'mineru_api_token', ''),
        )
        parse_cache = PDFParseCache(parsed_dir) if parsed_dir else PDFParseCache()
        author_extractor = PDFAuthorExtractor(
            api_key=config.effective_light_api_key(),
            base_url=config.effective_light_base_url(),
            model=config.dashboard_model or config.openai_model,  # Use lightweight model
        )
        validator = AffiliationValidator()

        # Build download-friendly dicts with all URL sources (including GS paper_link)
        dl_papers = []
        for paper, metadata, canonical in records_data:
            _meta = metadata or {}
            dl_papers.append({
                "paper_id": paper.get("paper_id"),
                "doi": _meta.get("doi", ""),
                "pdf_url": _meta.get("pdf_url", ""),
                "oa_pdf_url": _meta.get("oa_pdf_url", ""),
                "s2_id": _meta.get("s2_id", ""),
                "arxiv_id": _meta.get("arxiv_id", ""),
                "venue": _meta.get("venue", ""),
                "paper_link": paper.get("paper_link", ""),
                "gs_pdf_link": paper.get("gs_pdf_link", ""),
                "gs_all_versions": paper.get("gs_all_versions", ""),
                "Paper_Title": paper.get("paper_title", ""),
                "title": paper.get("paper_title", ""),
                "paper_year": paper.get("paper_year"),
                "authors": _meta.get("authors", []),
                "authors_raw": paper.get("authors_raw", {}),
            })

        # Parallel PDF download — skip self-citations (saves time + bandwidth)
        _DL_CONCURRENCY = 10
        def needs_pdf(i):
            return not self_cite_map[i] and not records[i].get("structured_contexts")

        need_download = sum(needs_pdf(i) for i in range(len(dl_papers)))
        ctx.log(
            f"[PDF下载] 并行下载 {need_download} 篇非自引论文 "
            f"(跳过 {self_cite_count} 篇自引) ({_DL_CONCURRENCY} workers)..."
        )

        pdf_paths: List[Optional[Path]] = [None] * len(dl_papers)
        from citationclaw.core.citation_identity import document_groups
        shared_documents = document_groups(records_data)
        download_indices = [
            next(i for i in indices if needs_pdf(i))
            for indices in shared_documents.values()
            if any(needs_pdf(i) for i in indices)
        ]
        download_batch = [dl_papers[i] for i in download_indices]
        first_attempt_failures: dict[int, list] = {}

        def _pdf_user_log(message: str):
            text = str(message).strip()
            if not text:
                return
            if config.citation_source in ("semantic_scholar", "openalex"):
                ctx.log(text)
                return
            lower = text.lower()
            hidden_markers = (
                "all sources failed",
                " failed",
                "failed ",
                "timeout",
                "exception",
                "unavailable",
                "not found",
                "no pii",
                "no acm doi",
                "cdp_returned_none",
                "放弃",
                "失败",
                "超时",
            )
            if any(marker in lower for marker in hidden_markers):
                return
            ctx.log(text)

        def _tag_pdf_failures(failures, attempt: int) -> list:
            tagged = []
            for failure in failures or []:
                if not isinstance(failure, dict):
                    continue
                entry = dict(failure)
                stage = entry.get("stage", "?")
                entry["stage"] = f"attempt{attempt}/{stage}"
                tagged.append(entry)
            return tagged

        def _should_retry_pdf_failures(failures) -> bool:
            transient_statuses = {408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
            transient_errors = (
                "timeout",
                "connect",
                "network",
                "remote",
                "read",
                "write",
                "protocol",
                "proxy",
            )
            for failure in failures or []:
                if not isinstance(failure, dict):
                    continue
                status = failure.get("http_status")
                if isinstance(status, int) and status in transient_statuses:
                    return True
                error_type = str(failure.get("error_type", "")).lower()
                detail = str(failure.get("detail", "")).lower()
                if any(marker in error_type or marker in detail for marker in transient_errors):
                    return True
            return False

        if download_batch:
            batch_paths = await downloader.batch_download(
                download_batch,
                concurrency=_DL_CONCURRENCY,
                log=_pdf_user_log,
                label="PDF下载",
                per_paper_timeout=120 if config.citation_source in ("semantic_scholar", "openalex") else None,
            )
            for idx, pdf_path in zip(download_indices, batch_paths):
                pdf_paths[idx] = pdf_path
                src = dl_papers[idx].get("_pdf_source", "")
                if src:
                    records_data[idx][0]["_pdf_source"] = src
                failures = dl_papers[idx].get("_pdf_failures")
                if pdf_path:
                    dl_papers[idx].pop("_pdf_failures", None)
                    records_data[idx][0].pop("_pdf_failures", None)
                elif failures:
                    first_attempt_failures[idx] = list(failures)
                    records_data[idx][0]["_pdf_failures"] = failures

        failed_indices = [idx for idx in download_indices if pdf_paths[idx] is None]
        retry_indices = [
            idx for idx in failed_indices
            if _should_retry_pdf_failures(first_attempt_failures.get(idx) or dl_papers[idx].get("_pdf_failures"))
        ]
        skipped_retry = len(failed_indices) - len(retry_indices)
        if skipped_retry:
            ctx.log(
                f"[PDF下载] {skipped_retry} 篇没有记录到可重试的网络或服务错误，跳过重复下载；"
                f"{len(retry_indices)} 篇疑似临时失败进入补充获取"
            )
        if retry_indices:
            retry_batch = [dl_papers[i] for i in retry_indices]
            retry_paths = await downloader.batch_download(
                retry_batch,
                concurrency=_DL_CONCURRENCY,
                log=_pdf_user_log,
                label="PDF补充获取",
                per_paper_timeout=180,
            )
            retry_success = 0
            for idx, pdf_path in zip(retry_indices, retry_paths):
                pdf_paths[idx] = pdf_path
                src = dl_papers[idx].get("_pdf_source", "")
                if src:
                    records_data[idx][0]["_pdf_source"] = src
                if pdf_path:
                    retry_success += 1
                    dl_papers[idx].pop("_pdf_failures", None)
                    records_data[idx][0].pop("_pdf_failures", None)
                else:
                    combined_failures = (
                        _tag_pdf_failures(first_attempt_failures.get(idx), 1)
                        + _tag_pdf_failures(dl_papers[idx].get("_pdf_failures"), 2)
                    )
                    if combined_failures:
                        dl_papers[idx]["_pdf_failures"] = combined_failures
                        records_data[idx][0]["_pdf_failures"] = combined_failures

            if retry_success:
                ctx.log(f"[PDF下载] 补充获取完成，新增 {retry_success} 篇")

        # Reuse the same downloaded artifact for every target relation.
        for indices in shared_documents.values():
            representative = next(
                (i for i in indices if needs_pdf(i)), indices[0]
            )
            for i in indices:
                pdf_paths[i] = pdf_paths[representative]
                for field in ("_pdf_source", "_pdf_failures"):
                    if field in records_data[representative][0]:
                        records_data[i][0][field] = records_data[representative][0][field]
        downloaded = sum(bool(pdf_paths[i]) for i in download_indices)
        ctx.log(
            f"PDF 下载完成：已获取 {downloaded} 篇"
            f"（{self_cite_count} 篇自引已跳过）"
        )

        # Parse + extract authors + cross-validate (parallel, 10 workers for Cloud API)
        if downloaded > 0:
            ctx.log(
                f"[PDF解析] 并行解析 {downloaded} 篇 PDF (Cloud API → 本地 MinerU → PyMuPDF) + LLM 提取作者..."
            )
            parse_sem = asyncio.Semaphore(10)  # Cloud API can handle high concurrency
            validated_count = 0
            parse_counter = {"done": 0, "lock": asyncio.Lock()}

            async def _parse_and_validate(idx: int):
                nonlocal validated_count
                pdf_path = pdf_paths[idx]
                if not pdf_path:
                    return
                paper, metadata, canonical = records_data[idx]
                title = paper.get("paper_title", "")
                pkey = parser.paper_key({"doi": (metadata or {}).get("doi", ""), "title": title})

                async with parse_sem:
                    # Check cache
                    if parse_cache.has(pkey):
                        cached_authors = parse_cache.get_authors(pkey)
                        if cached_authors:
                            pdf_snapshots[idx] = cached_authors
                            api_authors = (metadata or {}).get("authors", [])
                            merged = validator.validate(api_authors, cached_authors)
                            if metadata:
                                metadata["authors"] = merged
                            validated_count += 1
                            async with parse_counter["lock"]:
                                parse_counter["done"] += 1
                                n = parse_counter["done"]
                            ctx.log(
                                f"  [解析 {n}/{downloaded}] 💾 {title[:50]}... (缓存)"
                            )
                            return

                    # Parse PDF (async: Cloud Agent → Cloud Precision → Local → PyMuPDF)
                    try:
                        if config.pdf_parser_backend == "pymupdf":
                            parsed = await asyncio.to_thread(parser.parse_pymupdf, pdf_path, pkey)
                        else:
                            parsed = await parser.parse_async(pdf_path, pkey)
                    except Exception as e:
                        async with parse_counter["lock"]:
                            parse_counter["done"] += 1
                            n = parse_counter["done"]
                        ctx.log(
                            f"  [解析 {n}/{downloaded}] ⚠ {title[:40]}... 失败: {str(e)[:50]}"
                        )
                        parsed = None
                    if not parsed:
                        return

                    # Store parse cache
                    parse_cache.store(pkey, {
                        "title": title,
                        "source": parsed.get("source", ""),
                        "has_content_list": bool(parsed.get("content_list")),
                    })

                    async with parse_counter["lock"]:
                        parse_counter["done"] += 1
                        n = parse_counter["done"]
                    ctx.log(
                        f"  [解析 {n}/{downloaded}] {title[:50]}... "
                        f"({parsed.get('source','?')})"
                    )

                    # Extract authors from first page via LLM
                    from citationclaw import live
                    with live.scope(**live.paper(paper)):
                        pdf_authors = await author_extractor.extract(
                            parsed.get("first_page_blocks", [])
                        )
                    if pdf_authors:
                        parse_cache.store_authors(pkey, pdf_authors)
                        pdf_snapshots[idx] = pdf_authors

                        # Cross-validate: PDF affiliation vs API affiliation
                        api_authors = (metadata or {}).get("authors", [])
                        merged = validator.validate(api_authors, pdf_authors)
                        if metadata:
                            metadata["authors"] = merged
                        validated_count += 1

            await asyncio.gather(*[_parse_and_validate(i) for i in download_indices])
            for indices in shared_documents.values():
                representative = next(
                    (i for i in indices if i in pdf_snapshots), None
                )
                if representative is None:
                    continue
                for i in indices:
                    if i == representative:
                        continue
                    pdf_snapshots[i] = pdf_snapshots[representative]
                    metadata = records_data[i][1]
                    if metadata:
                        metadata["authors"] = validator.validate(
                            metadata.get("authors", []), pdf_snapshots[representative]
                        )
            ctx.log(
                f"交叉验证: {validated_count} 篇作者机构已更新 (PDF优先)"
            )


        # ── S2 Author API: fill missing affiliations (AFTER PDF parse) ──
        # PDF extraction fills most affiliations. S2 Author API only for remaining.
        s2_fallback = defaultdict(list)
        for _, metadata, _ in records_data:
            if not metadata:
                continue
            for a in metadata.get("authors", []):
                if not a.get("affiliation") and a.get("s2_id"):
                    s2_fallback[str(a["s2_id"])].append(a)

        if s2_fallback:
            from citationclaw.core.s2_client import S2Client
            s2_for_authors = S2Client(api_key=getattr(config, 's2_api_key', None))
            clients.append(s2_for_authors)
            ctx.log(f"[S2补充] 批量查询 {len(s2_fallback)} 个仍缺机构的 S2 作者 ID...")
            s2_enriched = 0
            author_ids = list(s2_fallback)
            for start in range(0, len(author_ids), 100):
                if ctx.cancel_check and ctx.cancel_check():
                    break
                ids = author_ids[start:start + 100]
                try:
                    profiles = await s2_for_authors.get_author_batch(
                        ids, "authorId,affiliations,hIndex",
                    )
                except Exception as error:
                    ctx.log(f"[S2补充] {len(ids)} 个作者 ID 查询失败：{error}")
                    continue
                for author_id, profile in zip(ids, profiles):
                    if not isinstance(profile, dict) or str(profile.get("authorId")) != author_id:
                        continue
                    affiliations = profile.get("affiliations") or []
                    for author in s2_fallback[author_id]:
                        if affiliations:
                            author["affiliation"] = affiliations[0]
                            s2_enriched += 1
                        if profile.get("hIndex") and not author.get("h_index"):
                            author["h_index"] = profile["hIndex"]
            ctx.log(f"  → S2 补充了 {s2_enriched} 条作者记录的机构信息")

        # ── Phase 2e: 补查 pdf_only 作者的 h-index / ID (OpenAlex Author Search) ──
        # PDF-only authors have no openalex_id/h_index, would be filtered out by prefilter.
        # Search OpenAlex Author API by name to enrich them.
        pdf_only_authors: list = []  # (author_dict_ref, name)
        for _, metadata, _ in records_data:
            if not metadata:
                continue
            for a in metadata.get("authors", []):
                if a.get("affiliation_source") == "pdf_only" and not a.get("openalex_id"):
                    pdf_only_authors.append((a, a.get("name", "")))

        if pdf_only_authors:
            # Deduplicate by name
            seen_names: set = set()
            unique_pdf_only: list = []
            for a, name in pdf_only_authors:
                nl = name.strip().lower()
                if nl and nl not in seen_names:
                    seen_names.add(nl)
                    unique_pdf_only.append((a, name))

            ctx.log(
                f"[PDF作者补查] {len(unique_pdf_only)} 位 PDF-only 作者缺少 h-index/ID，"
                f"通过 OpenAlex Author API 按姓名补查..."
            )
            # Re-open collector for author search (collector was closed above)
            from citationclaw.core.openalex_client import OpenAlexClient
            oa_client = OpenAlexClient(api_key=config.openalex_api_key)
            clients.append(oa_client)
            enrich_sem = asyncio.Semaphore(10)
            pdf_only_enriched = 0

            # Build name→detail lookup (search once per unique name)
            pdf_only_details: dict = {}  # name_lower → author detail dict

            async def _search_pdf_only_author(name: str):
                async with enrich_sem:
                    try:
                        detail = await oa_client.search_author_by_name(name)
                        if detail:
                            pdf_only_details[name.strip().lower()] = detail
                    except Exception:
                        pass

            await asyncio.gather(*[_search_pdf_only_author(name) for _, name in unique_pdf_only])

            # Apply enrichment to all pdf_only author dicts across records_data
            for _, metadata, _ in records_data:
                if not metadata:
                    continue
                for a in metadata.get("authors", []):
                    if a.get("affiliation_source") != "pdf_only":
                        continue
                    nl = a.get("name", "").strip().lower()
                    detail = pdf_only_details.get(nl)
                    if not detail:
                        continue
                    if detail.get("h_index") and not a.get("h_index"):
                        a["h_index"] = detail["h_index"]
                        pdf_only_enriched += 1
                    if detail.get("openalex_id") and not a.get("openalex_id"):
                        a["openalex_id"] = detail["openalex_id"]
                    if detail.get("citation_count") and not a.get("citation_count"):
                        a["citation_count"] = detail["citation_count"]
                    # Keep PDF affiliation (more reliable), don't overwrite

            ctx.log(
                f"  → 查到 {len(pdf_only_details)} 个不同署名的候选档案，"
                f"为 {pdf_only_enriched} 条 PDF 作者记录补充了 h-index"
            )
        for index, record in enumerate(records):
            record["pdf_path"] = str(pdf_paths[index]) if pdf_paths[index] else None
            record["pdf_authors_snapshot"] = pdf_snapshots.get(index, [])
        output_file = Path(kwargs["output_file"])
        write_records(output_file, records)
        return SkillResult(name=self.name, data={
            "output_file": str(output_file), "total": len(records),
            "unique_pdfs": downloaded,
            "pdf_paths": [record["pdf_path"] for record in records],
            "relation_ids": [record["relation_id"] for record in records],
            "cancelled": bool(ctx.cancel_check and ctx.cancel_check()),
        })
