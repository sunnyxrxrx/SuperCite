"""Semantic Scholar API client for academic metadata.

API docs: https://api.semanticscholar.org/
Public requests share a throttled pool; introductory API keys have a 1 RPS limit.
See docs/API_CONTRACTS_STAGE_1.md; response limits remain authoritative.
Unique fields: h_index, influentialCitationCount.
"""
import asyncio
import re
from typing import Callable, Optional, List
from urllib.parse import quote

from citationclaw.core.http_utils import make_async_client

BASE_URL = "https://api.semanticscholar.org/graph/v1"
PAPER_FIELDS = (
    "title,year,authors,citationCount,influentialCitationCount,externalIds,"
    "openAccessPdf,venue,url"
)

_s2_global_sem: Optional[asyncio.Semaphore] = None  # Initialized per-client


class S2RequestError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class S2Client:
    def __init__(self, api_key: Optional[str] = None, *,
                 batch_rate_limit_cooldowns: int = 0, log: Optional[Callable[[str], None]] = None):
        global _s2_global_sem
        self._client = make_async_client(timeout=30.0)
        self._has_key = bool(api_key)
        self._batch_rate_limit_cooldowns = batch_rate_limit_cooldowns
        self._log = log
        self._rate_delay = 1.05 if api_key else 1.1
        if _s2_global_sem is None:
            _s2_global_sem = asyncio.Semaphore(1)
        if api_key:
            self._client.headers["x-api-key"] = api_key

    def _check_forbidden(self, status_code: int, path: str) -> None:
        if status_code != 403:
            return
        if self._has_key:
            hint = "The request included the key from s2_api_key. Verify or replace it in config.json."
        else:
            hint = "The request was anonymous. Configure a Semantic Scholar key in config.json."
        raise S2RequestError(403, f"Semantic Scholar HTTP 403 for {path}. {hint}")

    async def _request_json(self, path: str, params: dict) -> dict:
        for attempt in range(3):
            async with _s2_global_sem:
                await asyncio.sleep(self._rate_delay)
                response = await self._client.get(BASE_URL + path, params=params)
            self._check_forbidden(response.status_code, path)
            if response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                try:
                    wait = float(response.headers.get("Retry-After", 3 * (attempt + 1)))
                except ValueError:
                    wait = 3 * (attempt + 1)
                await asyncio.sleep(min(max(wait, 0), 20))
                continue
            if response.status_code != 200:
                raise S2RequestError(
                    response.status_code, f"Semantic Scholar HTTP {response.status_code}; "
                    "check the paper ID or retry after the API rate limit."
                )
            return response.json()
        raise RuntimeError("Semantic Scholar request exhausted its retries.")

    async def _post_json(self, path: str, fields: str, ids: list[str]) -> list:
        async with _s2_global_sem:
            attempt = 0
            cooldowns = 0
            while True:
                await asyncio.sleep(self._rate_delay)
                response = await self._client.post(
                    BASE_URL + path, params={"fields": fields}, json={"ids": ids},
                )
                self._check_forbidden(response.status_code, path)
                if response.status_code not in (429, 500, 502, 503, 504):
                    break
                try:
                    retry_after = float(response.headers.get("Retry-After", "0"))
                except ValueError:
                    retry_after = 0
                if attempt < 2 and (response.status_code != 429 or retry_after <= 20):
                    await asyncio.sleep(min(max(retry_after, 3 * (2 ** attempt)), 20))
                    attempt += 1
                    continue
                if (response.status_code != 429 or retry_after > 30
                        or cooldowns >= self._batch_rate_limit_cooldowns):
                    break
                wait = max(retry_after, 15)
                cooldowns += 1
                if self._log:
                    self._log(f"[S2] HTTP 429 for {path}; waiting {wait:.0f}s before retrying the same batch "
                              f"(cooldown {cooldowns}/{self._batch_rate_limit_cooldowns}).")
                await asyncio.sleep(wait)
                attempt = 0
            if response.status_code == 429:
                hint = "Retry later." if self._has_key else "Configure a valid s2_api_key or retry later."
                raise S2RequestError(429, f"Semantic Scholar HTTP 429 for {path} remained after {cooldowns} cooldown(s). {hint}")
            if response.status_code != 200:
                raise S2RequestError(response.status_code, f"Semantic Scholar batch HTTP {response.status_code} for {path}.")
            data = response.json()
            if not isinstance(data, list) or len(data) != len(ids):
                raise RuntimeError("S2 batch response does not match the requested IDs.")
            return data

    async def get_papers_batch(self, paper_ids: list[str], fields: str) -> list:
        if not 1 <= len(paper_ids) <= 500:
            raise ValueError("S2 paper batch requires 1..500 IDs.")
        return await self._post_json("/paper/batch", fields, paper_ids)

    async def get_author_batch(self, author_ids: list[str], fields: str) -> list:
        if not 1 <= len(author_ids) <= 1000:
            raise ValueError("S2 author batch requires 1..1000 IDs.")
        return await self._post_json("/author/batch", fields, author_ids)

    @staticmethod
    def normalize_paper_id(value: str) -> Optional[str]:
        value = value.strip()
        if re.match(r"^(DOI|ARXIV|ACL|CorpusId|PMID|PMCID|MAG|URL):", value, re.I):
            return value
        if re.fullmatch(r"[0-9a-fA-F]{40}", value):
            return value
        if value.startswith(("https://doi.org/", "http://doi.org/")):
            return "DOI:" + value.split("doi.org/", 1)[1]
        if re.match(r"^10\.\d{4,9}/\S+$", value):
            return "DOI:" + value
        if value.startswith(("https://", "http://")):
            return "URL:" + value
        return None

    async def get_paper(self, paper_id: str) -> dict:
        body = await self._request_json(
            "/paper/" + quote(paper_id, safe=":/"), {"fields": PAPER_FIELDS + ",publicationTypes"}
        )
        return self._parse_paper(body)

    async def get_discovery_paper(self, identifier: str) -> dict:
        paper_id = self.normalize_paper_id(identifier)
        if not paper_id:
            raise ValueError("S2 discovery requires an explicit DOI/arXiv/S2 identifier")
        return await self._request_json("/paper/" + quote(paper_id, safe=":/"),
                                        {"fields": PAPER_FIELDS + ",publicationTypes"})

    async def get_author_profile(self, author_id: str) -> dict:
        return await self._request_json(
            "/author/" + quote(author_id, safe=""),
            {"fields": "authorId,name,url,paperCount"},
        )

    async def get_author_papers_page(
        self, author_id: str, offset: int = 0, limit: int = 100,
    ) -> dict:
        if offset < 0 or not 1 <= limit <= 1000:
            raise ValueError("S2 author offset must be >= 0 and limit must be 1..1000.")
        return await self._request_json(
            "/author/" + quote(author_id, safe="") + "/papers",
            {"fields": PAPER_FIELDS + ",publicationTypes", "offset": offset, "limit": limit},
        )

    async def resolve_paper(self, title_or_id: str) -> dict:
        paper_id = self.normalize_paper_id(title_or_id)
        if paper_id:
            return await self.get_paper(paper_id)
        body = await self._request_json(
            "/paper/search/match", {"query": title_or_id, "fields": PAPER_FIELDS + ",publicationTypes"}
        )
        candidates = body.get("data", [])
        if not candidates or not self._titles_match(title_or_id, candidates[0].get("title", "")):
            raise ValueError("No matching S2 paper; use a DOI, ACL ID, arXiv ID or S2 ID.")
        return self._parse_paper(candidates[0])

    async def get_citations_page(
        self, paper_id: str, offset: int = 0, limit: int = 100,
        publication_year: Optional[int] = None,
    ) -> dict:
        if offset < 0 or not 1 <= limit <= 1000:
            raise ValueError("S2 citation offset must be >= 0 and limit must be 1..1000.")
        params = {
            "fields": PAPER_FIELDS + ",contexts,intents,isInfluential",
            "offset": offset, "limit": limit,
        }
        if publication_year is not None:
            params["publicationDateOrYear"] = str(publication_year)
        return await self._request_json(
            "/paper/" + quote(paper_id, safe=":/") + "/citations", params
        )

    async def search_paper(self, title: str) -> Optional[dict]:
        url = self._build_search_url(title)
        for attempt in range(3):
            async with _s2_global_sem:
                await asyncio.sleep(self._rate_delay)
                try:
                    resp = await self._client.get(url)
                except Exception:
                    return None
            if resp.status_code == 429:
                # Rate limited — back off and retry
                await asyncio.sleep(3 * (attempt + 1))
                continue
            if resp.status_code != 200:
                return None
            data = resp.json()
            results = data.get("data", [])
            if not results:
                return None
            return self._parse_paper(results[0])
        return None  # All retries exhausted

    @staticmethod
    def _titles_match(query: str, result: str, threshold: float = 0.45) -> bool:
        """Check title similarity by word overlap.

        Threshold lowered from 0.7 to 0.45 (PaperRadar uses no validation at all).
        Handles: Chinese titles, abbreviations, minor variations.
        """
        import re as _re
        _stop = {'a', 'an', 'the', 'of', 'in', 'on', 'for', 'and', 'or', 'to',
                 'with', 'by', 'is', 'are', 'from', 'at', 'as', 'its', 'via', 'using'}

        # If query contains Chinese chars, S2 may return English translation
        # → accept if any significant word matches (very lenient for cross-language)
        has_cjk = any('\u4e00' <= c <= '\u9fff' for c in query)
        if has_cjk:
            # Extract any English/pinyin words from both
            q_eng = set(_re.findall(r'[a-zA-Z]{3,}', query.lower()))
            r_eng = set(_re.findall(r'[a-zA-Z]{3,}', result.lower()))
            if q_eng and r_eng:
                return len(q_eng & r_eng) >= 1  # Any shared English word
            return True  # Can't compare → accept (let user verify)

        q_words = set(_re.sub(r'[^\w\s]', ' ', query.lower()).split()) - _stop
        r_words = set(_re.sub(r'[^\w\s]', ' ', result.lower()).split()) - _stop
        if not q_words:
            return True
        if len(q_words) <= 3:
            return len(q_words & r_words) >= 1
        return len(q_words & r_words) / len(q_words) >= threshold

    async def search_by_url(self, paper_url: str) -> Optional[dict]:
        """Search S2 by external URL (paper_link from GS).

        S2 supports: /paper/URL:{encoded_url}?fields=...
        This works for IEEE, arXiv, ACM, Springer etc. URLs.
        """
        if not paper_url:
            return None
        fields = "title,year,authors,citationCount,influentialCitationCount,externalIds,openAccessPdf,venue,publicationVenue,journal"
        encoded = quote(paper_url, safe='')
        url = f"{BASE_URL}/paper/URL:{encoded}?fields={fields}"
        async with _s2_global_sem:
            await asyncio.sleep(self._rate_delay)
            try:
                resp = await self._client.get(url)
            except Exception:
                return None
        if resp.status_code != 200:
            return None
        try:
            return self._parse_paper(resp.json())
        except Exception:
            return None

    async def get_author(self, author_id: str) -> Optional[dict]:
        url = f"{BASE_URL}/author/{author_id}?fields=name,hIndex,citationCount,affiliations"
        async with _s2_global_sem:
            await asyncio.sleep(self._rate_delay)
            resp = await self._client.get(url)
        if resp.status_code != 200:
            return None
        return self._parse_author(resp.json())

    def _build_search_url(self, title: str) -> str:
        # NOTE: Do NOT include authors.affiliations — it causes S2 to return empty author names!
        # Affiliations are supplemented later from OpenAlex or PDF extraction.
        fields = "title,year,authors,citationCount,influentialCitationCount,externalIds,isOpenAccess,openAccessPdf,venue,publicationVenue,journal"
        return f"{BASE_URL}/paper/search?query={quote(title)}&limit=1&fields={fields}"

    def _parse_paper(self, paper: dict) -> dict:
        authors = []
        for author in paper.get("authors", []):
            # Don't request authors.affiliations — it breaks author name!
            # Affiliations supplemented from OpenAlex or PDF later.
            authors.append({
                "name": author.get("name", ""),
                "s2_id": author.get("authorId", ""),
                "affiliation": "",
            })
        ext_ids = paper.get("externalIds", {}) or {}
        pdf_info = paper.get("openAccessPdf") or {}
        venue = (paper.get("venue", "")
                 or (paper.get("publicationVenue") or {}).get("name", "")
                 or (paper.get("journal") or {}).get("name", ""))

        # PDF URL fallback chain (PaperRadar-style: construct at metadata stage)
        arxiv_id = ext_ids.get("ArXiv", "")
        doi = ext_ids.get("DOI", "")
        pdf_url = pdf_info.get("url", "")
        if not pdf_url and arxiv_id:
            pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"
        if not pdf_url and doi:
            pdf_url = f"https://doi.org/{doi}"

        return {
            "title": paper.get("title", ""),
            "year": paper.get("year"),
            "doi": doi,
            "arxiv_id": arxiv_id,
            "cited_by_count": paper.get("citationCount", 0),
            "influential_citation_count": paper.get("influentialCitationCount", 0),
            "s2_id": paper.get("paperId", ""),
            "authors": authors,
            "pdf_url": pdf_url,
            "venue": venue,
            "url": paper.get("url", ""),
            "oa_pdf_url": "",
            "sources": ["s2"],
            "_external_ids": ext_ids,
            "open_access_pdf": pdf_info,
            "source": "s2",
            "publication_types": paper.get("publicationTypes") or [],
        }

    def _parse_author(self, author: dict) -> dict:
        affiliations = author.get("affiliations", [])
        return {
            "name": author.get("name", ""),
            "s2_id": author.get("authorId", ""),
            "h_index": author.get("hIndex", 0),
            "citation_count": author.get("citationCount", 0),
            "affiliation": affiliations[0] if affiliations else "",
            "source": "s2",
        }

    async def close(self):
        await self._client.aclose()
