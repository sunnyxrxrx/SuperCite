from __future__ import annotations

import asyncio
from pathlib import Path
import json
from time import monotonic

from citationclaw.skills.base import SkillContext, SkillResult
from citationclaw.core.citation_identity import index_work_id
from citationclaw.core.openalex_client import OpenAlexClient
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
        if config.citation_source in ("semantic_scholar", "openalex"):
            return await self._run_index(ctx, **kwargs)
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

    async def _run_index(self, ctx: SkillContext, **kwargs) -> SkillResult:
        source = ctx.config.citation_source
        openalex = source == "openalex"
        label = "OpenAlex" if openalex else "S2"
        identifier = kwargs.get("paper_id") or kwargs.get("title") or kwargs.get("url")
        if not identifier:
            raise ValueError(f"{label} citation collection requires a target work.")
        client = (OpenAlexClient(api_key=ctx.config.openalex_api_key) if openalex
                  else S2Client(api_key=ctx.config.s2_api_key or None))
        try:
            target = kwargs.get("target_metadata")
            if target and kwargs.get("planning") and "abstract" not in target:
                # Older selection files predate the planning metadata.
                try:
                    detail = await (client.get_work(identifier) if openalex else client.get_paper(identifier))
                    if index_work_id(detail) == index_work_id(target):
                        target = {**detail, **target, "authors": detail.get("authors") or target.get("authors", [])}
                except Exception as error:
                    ctx.log(f"Phase 1.5 · 旧清单元数据补全失败 {type(error).__name__}，使用已有字段")
            if not target:
                target = await (client.get_work(identifier) if openalex else client.resolve_paper(identifier))
            if openalex:
                target = {**target, "citation_index": source}
            target_id = index_work_id(target)
            if not target_id:
                raise ValueError(f"{label} target work is missing its index ID.")
            count = target.get("cited_by_count", 0) or 0
            ctx.log(f"[Phase1 {label}] {target['title']}: {count} indexed citations")
            if kwargs.get("probe_only"):
                return SkillResult(name=self.name, data={
                    "citation_count": count, "estimated_pages": (count + 99) // 100,
                    "source": source, "target_metadata": target,
                })

            out = Path(kwargs["output_file"])
            out.parent.mkdir(parents=True, exist_ok=True)
            limit = kwargs.get("max_papers", ctx.config.max_citing_papers)
            year = kwargs.get("publication_year")
            position = (kwargs.get("start_cursor") or "*") if openalex else int(kwargs.get("start_offset", 0))
            next_position = position
            pagination_key = "next_cursor" if openalex else "next_offset"
            pages, seen, visited = [], set(kwargs.get("exclude_ids", ())), set()
            collected, complete, collection_error = 0, False, None
            deadline = kwargs.get("collection_deadline")
            retry = bool(kwargs.get("retry_page"))
            collection_stop = None

            async def fetch_page(position, size):
                if openalex:
                    page = await client.get_citing_works_page(
                        target_id, cursor=position, limit=size, publication_year=year)
                    return page, page.get("results"), (page.get("meta") or {}).get("next_cursor")
                page = await client.get_citations_page(
                    target_id, offset=position, limit=size, publication_year=year)
                return page, page.get("data"), page.get("next")

            with out.open("w", encoding="utf-8") as stream:
                while not limit or collected < limit:
                    if ctx.cancel_check and ctx.cancel_check():
                        break
                    batch_size = min(100, limit - collected) if limit else 100
                    visited.add(position)
                    try:
                        while True:
                            try:
                                if deadline is None:
                                    page, items, next_position = await fetch_page(position, batch_size)
                                else:
                                    async with asyncio.timeout(max(0, deadline - monotonic())):
                                        page, items, next_position = await fetch_page(position, batch_size)
                                break
                            except Exception as exc:
                                transient = any(s in str(exc).lower() for s in (
                                    "429", "502", "503", "504", "timeout", "connect", "request to"))
                                if (not retry or not transient or "daily quota" in str(exc).lower()
                                        or (deadline is not None and monotonic() >= deadline)):
                                    raise
                                retry = False
                                ctx.log(f"[Phase1 {label}] retrying current citation page")
                        if not isinstance(items, list):
                            raise RuntimeError(f"{label} citations response has no results list.")
                    except Exception as error:
                        if not kwargs.get("allow_partial", False):
                            raise
                        next_position = position
                        collection_stop = (
                            "timeout" if deadline is not None and monotonic() >= deadline else
                            "request_budget" if "调用预算" in str(error) else "request_failed"
                        )
                        collection_error = str(error) or type(error).__name__
                        ctx.log(f"[Phase1 {label}] partial collection: {collection_error}")
                        break
                    pages.append(page)
                    paper_dict = {}
                    for item in items:
                        raw = item if openalex else item.get("citingPaper") or {}
                        if not raw.get("title"):
                            continue
                        metadata = client._parse_work(raw) if openalex else client._parse_paper(raw)
                        paper_id = index_work_id(metadata)
                        if not paper_id or paper_id in seen:
                            continue
                        seen.add(paper_id)
                        paper_dict[f"paper_{collected}"] = {
                            "paper_title": metadata["title"],
                            "paper_link": metadata["url"] or metadata["pdf_url"],
                            "paper_year": metadata["year"],
                            "citation": str(metadata["cited_by_count"] or 0),
                            "authors": {f"author_{i}_{a['name']}": "" for i, a in enumerate(metadata["authors"])},
                            "gs_pdf_link": "", "gs_all_versions": "",
                            "metadata": metadata, "source": source, "target_metadata": target,
                            "citation_contexts": [] if openalex else item.get("contexts") or [],
                            "citation_intents": [] if openalex else item.get("intents") or [],
                            "is_influential": None if openalex else bool(item.get("isInfluential")),
                        }
                        collected += 1
                        if limit and collected >= limit:
                            break
                    complete = next_position is None or (openalex and not items)
                    page_id = f"openalex_page_{len(pages)}" if openalex else f"s2_offset_{position}"
                    stream.write(json.dumps({page_id: {
                        "paper_dict": paper_dict, "source": source, "target_metadata": target,
                        pagination_key: next_position,
                    }}, ensure_ascii=False) + "\n")
                    stream.flush()
                    ctx.log(f"[Phase1 {label}] collected {collected} citing papers")
                    if ctx.progress:
                        ctx.progress(collected, limit or max(count, collected, 1))
                    if complete:
                        break
                    valid_next = (isinstance(next_position, str) and bool(next_position)) if openalex else (
                        isinstance(next_position, int) and next_position > position
                    )
                    if not valid_next or next_position in visited:
                        message = f"{label} returned a non-advancing pagination {'cursor' if openalex else 'offset'}."
                        if not kwargs.get("allow_partial", False):
                            raise RuntimeError(message)
                        collection_error = message
                        next_position = position
                        break
                    position = next_position
            if collection_stop is None:
                collection_stop = (
                    "index_end" if complete else "request_failed" if collection_error else
                    "user_limit" if limit and collected >= limit else "interrupted"
                )
            summary = {
                "source": source, "target_metadata": target, "target_id": target_id,
                "indexed_citation_count": count, "collected": collected,
                "max_papers": limit, "publication_year": year,
                "complete": complete, pagination_key: next_position,
                "collection_stop": collection_stop,
                "cancelled": bool(ctx.cancel_check and ctx.cancel_check()), "error": collection_error,
            }
            out.with_suffix(".openalex.json" if openalex else ".s2.json").write_text(
                json.dumps({**summary, "raw_pages": pages}, ensure_ascii=False, indent=2), encoding="utf-8",
            )
            return SkillResult(name=self.name, data={"output_file": str(out), **summary})
        finally:
            await client.close()
