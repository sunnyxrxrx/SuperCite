from __future__ import annotations

from pathlib import Path
import json

from citationclaw.skills.base import SkillContext, SkillResult
from citationclaw.core.phase1_cache import Phase1Cache
from citationclaw.core.scraper import GoogleScholarScraper
from citationclaw.core.s2_client import S2Client


class CitationFetchSkill:
    name = "phase1_citation_fetch"

    async def run(self, ctx: SkillContext, **kwargs) -> SkillResult:
        try:
            return await self._run_inner(ctx, **kwargs)
        except Exception as e:
            ctx.log(f"[Phase1] fatal error: {e}")
            raise

    async def _run_inner(self, ctx: SkillContext, **kwargs) -> SkillResult:
        config = ctx.config
        if config.citation_source == "semantic_scholar":
            return await self._run_s2(ctx, **kwargs)
        url: str = kwargs["url"]
        output_file = kwargs.get("output_file")
        probe_only: bool = kwargs.get("probe_only", False)
        start_page: int = kwargs.get("start_page", 0)
        sleep_seconds: int = kwargs.get("sleep_seconds", config.sleep_between_pages)
        enable_year_traverse: bool = kwargs.get("enable_year_traverse", config.enable_year_traverse)
        cost_tracker = kwargs.get("cost_tracker")

        scraper = GoogleScholarScraper(
            api_keys=config.scraper_api_keys,
            log_callback=ctx.log,
            progress_callback=ctx.progress or (lambda _c, _t: None),
            debug_mode=config.debug_mode,
            premium=config.scraper_premium,
            ultra_premium=config.scraper_ultra_premium,
            retry_max_attempts=config.retry_max_attempts,
            retry_intervals=config.retry_intervals,
            session=config.scraper_session,
            no_filter=config.scholar_no_filter,
            geo_rotate=config.scraper_geo_rotate,
            dc_retry_max_attempts=config.dc_retry_max_attempts,
            cost_tracker=cost_tracker,
        )

        if probe_only:
            citation_count, estimated_pages = await scraper.detect_citation_count(url)
            return SkillResult(
                name=self.name,
                data={
                    "citation_count": citation_count,
                    "estimated_pages": estimated_pages,
                },
            )

        if output_file is None:
            raise ValueError("phase1_citation_fetch requires output_file when probe_only=False")

        out = Path(output_file)
        cache = Phase1Cache()

        # -- full cache hit: rebuild JSONL from cache, skip scraping --
        if cache.is_complete(url, require_year_traverse=enable_year_traverse):
            ctx.log(f"[Phase1 cache] full hit, skipping scrape: {url[:60]}...")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(cache.build_jsonl(url), encoding="utf-8")
            ctx.log(f"[Phase1 cache] reused {cache.paper_count(url)} papers")
            return SkillResult(name=self.name, data={"output_file": str(out), "from_cache": True})

        # -- page callback: write each page into cache --
        async def on_page(paper_dict: dict, year):
            await cache.add_papers(url, paper_dict, year=year)

        # -- year traverse: mark year complete --
        async def on_year_complete(year: int):
            await cache.mark_year_complete(url, year)

        await scraper.scrape(
            url=url,
            output_file=out,
            start_page=start_page,
            sleep_seconds=sleep_seconds,
            cancel_check=ctx.cancel_check,
            enable_year_traverse=enable_year_traverse,
            page_callback=on_page,
            year_complete_callback=on_year_complete,
            cached_years=set(
                int(y) for y, v in cache.cached_years(url).items()
                if v.get("complete")
            ) if enable_year_traverse else None,
        )

        # -- mark complete (only if not cancelled) --
        if not (ctx.cancel_check and ctx.cancel_check()):
            await cache.mark_complete(url)
            ctx.log(f"[Phase1 cache] saved {cache.paper_count(url)} papers")

        return SkillResult(name=self.name, data={"output_file": str(out), "from_cache": False})

    async def _run_s2(self, ctx: SkillContext, **kwargs) -> SkillResult:
        identifier = kwargs.get("paper_id") or kwargs.get("title") or kwargs.get("url")
        if not identifier:
            raise ValueError("S2 citation collection requires a title or paper ID.")
        client = S2Client(api_key=ctx.config.s2_api_key or None)
        try:
            # 1. 确认要查询那篇目标作品
            target = kwargs.get("target_metadata") or await client.resolve_paper(identifier)
            
            count = target.get("cited_by_count", 0) or 0
            ctx.log(f"[Phase1 S2] {target['title']}: {count} indexed citations")
            if kwargs.get("probe_only"):
                return SkillResult(name=self.name, data={
                    "citation_count": count, "estimated_pages": (count + 99) // 100,
                    "source": "semantic_scholar", "target_metadata": target,
                })
            out = Path(kwargs["output_file"])
            out.parent.mkdir(parents=True, exist_ok=True)
            # 2. 本次最多取多少篇施引论文
            limit = kwargs.get("max_papers", ctx.config.max_citing_papers)
            offset = int(kwargs.get("start_offset", 0)) # 从引用列表那个位置开始获取
            pages = []
            seen = set()
            collected = 0
            complete = False
            next_offset = offset
            collection_error = None

            # 3. 分页请求施引论文
            with out.open("w", encoding="utf-8") as stream:
                while not limit or collected < limit:
                    if ctx.cancel_check and ctx.cancel_check():
                        break
                    batch_size = min(100, limit - collected) if limit else 100
                    try:
                        # 核心请求
                        page = await client.get_citations_page(
                            target["s2_id"], offset=offset, limit=batch_size,
                            publication_year=kwargs.get("publication_year"),
                        )
                    except Exception as error:
                        if not kwargs.get("allow_partial", False):
                            raise
                        collection_error = str(error)
                        ctx.log(f"[Phase1 S2] partial collection: {collection_error}")
                        break
                    if not isinstance(page.get("data"), list):
                        if not kwargs.get("allow_partial", False):
                            raise RuntimeError("S2 citations response has no data list.")
                        collection_error = "S2 citations response has no data list."
                        break
                    pages.append(page)
                    paper_dict = {}
                    # 4. 保存标题、作者、年份、链接、PDF 元数据，以及S2提供的这条引用关系的 contexts、intents、isInfluential
                    for item in page.get("data", []):
                        raw = item.get("citingPaper") or {}
                        paper_id = raw.get("paperId")
                        if not paper_id or not raw.get("title") or paper_id in seen:
                            continue
                        seen.add(paper_id)
                        metadata = client._parse_paper(raw)
                        paper_dict[f"paper_{collected}"] = {
                            "paper_title": metadata["title"],
                            "paper_link": metadata["url"] or metadata["pdf_url"],
                            "paper_year": metadata["year"],
                            "citation": str(metadata["cited_by_count"] or 0),
                            "authors": {
                                f"author_{i}_{a['name']}": ""
                                for i, a in enumerate(metadata["authors"])
                            },
                            "gs_pdf_link": "",
                            "gs_all_versions": "",
                            "metadata": metadata,
                            "source": "semantic_scholar",
                            "citation_contexts": item.get("contexts") or [],
                            "citation_intents": item.get("intents") or [],
                            "is_influential": bool(item.get("isInfluential")),
                            "target_metadata": target,
                        }
                        collected += 1
                    next_offset = page.get("next")
                    complete = next_offset is None
                    stream.write(json.dumps({
                        f"s2_offset_{offset}": {
                            "paper_dict": paper_dict, "source": "semantic_scholar",
                            "target_metadata": target, "next_offset": next_offset,
                        },
                    }, ensure_ascii=False) + "\n")
                    stream.flush()
                    ctx.log(f"[Phase1 S2] collected {collected} citing papers")
                    if ctx.progress:
                        ctx.progress(collected, limit or max(count, collected, 1))
                    if complete:
                        break
                    if not isinstance(next_offset, int) or next_offset <= offset:
                        if kwargs.get("allow_partial", False):
                            collection_error = "S2 returned a non-advancing pagination offset."
                            next_offset = offset
                            break
                        raise RuntimeError("S2 returned a non-advancing pagination offset.")
                    offset = next_offset
            summary = {
                "source": "semantic_scholar", "target_metadata": target,
                "indexed_citation_count": count, "collected": collected,
                "max_papers": limit, "publication_year": kwargs.get("publication_year"),
                "complete": complete, "next_offset": next_offset,
                "cancelled": bool(ctx.cancel_check and ctx.cancel_check()),
                "error": collection_error,
            }
            out.with_suffix(".s2.json").write_text(
                json.dumps({**summary, "raw_pages": pages}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            return SkillResult(name=self.name, data={"output_file": str(out), **summary})
        finally:
            await client.close()
