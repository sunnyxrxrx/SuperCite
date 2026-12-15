"""OpenAlex API client for structured academic metadata.

API docs: https://docs.openalex.org/
Use the configured OpenAlex key or the OPENALEX_API_KEY environment variable.
"""
import asyncio
import os
import re
from typing import Optional, List
from urllib.parse import quote

from citationclaw.core.http_utils import make_async_client
from citationclaw.core.citation_identity import openalex_work_id

BASE_URL = "https://api.openalex.org"
WORK_FIELDS = "id,title,doi,publication_year,cited_by_count,authorships,best_oa_location,primary_location,type"
DISCOVERY_FIELDS = WORK_FIELDS + ",ids,locations,has_content,content_urls"


class OpenAlexRequestError(RuntimeError):
    def __init__(self, message, status_code=None, reason=None):
        super().__init__(message)
        self.status_code, self.reason = status_code, reason


def parse_openalex_author_id(value: str) -> str:
    value = re.sub(r"^https://openalex\.org/(?:authors/)?", "", value.strip(), flags=re.I)
    if not re.fullmatch(r"A[0-9]+", value, re.I):
        raise ValueError("Provide an OpenAlex author ID such as A5043098653.")
    return value.upper()


class OpenAlexClient:
    def __init__(self, email: Optional[str] = None, api_key: Optional[str] = None):
        self._params = {"mailto": email} if email else {}
        api_key = api_key or os.environ.get("OPENALEX_API_KEY", "").strip()
        if api_key:
            self._params["api_key"] = api_key
        self._client = make_async_client(timeout=30.0)

    async def _catalog_json(self, path: str, **params) -> dict:
        query = {**self._params, **params}
        for attempt in range(3):
            try:
                response = await self._client.get(BASE_URL + path, params=query)
            except Exception as error:
                raise RuntimeError(f"OpenAlex request to {path} failed ({type(error).__name__}).") from None
            if response.status_code == 200:
                return response.json()
            if response.status_code != 429:
                hint = " Check the OpenAlex ID." if response.status_code == 404 else ""
                raise OpenAlexRequestError(f"OpenAlex returned HTTP {response.status_code} for {path}.{hint}", response.status_code)

            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, dict) and body.get("reason") == "daily_budget":
                hint = " Configure OPENALEX_API_KEY in the api file and run setup_deepseek.py --configure." if "api_key" not in query else ""
                raise OpenAlexRequestError(f"OpenAlex HTTP 429 for {path}: daily quota exhausted. Retry after the quota resets.{hint}", 429, "daily_budget")

            retry_after = response.headers.get("Retry-After", "")
            wait = max(int(retry_after), 2**attempt) if retry_after.isdecimal() else 2**attempt
            if attempt < 2 and wait <= 15:
                await asyncio.sleep(wait)
                continue
            hint = f"Retry after {retry_after} seconds." if retry_after.isdecimal() else "Retry later."
            if "api_key" not in query:
                hint += " This request was anonymous; configure OPENALEX_API_KEY in the api file."
            raise OpenAlexRequestError(f"OpenAlex HTTP 429 for {path}: rate limited. {hint}", 429, "rate_limited")

    async def get_discovery_work(self, identifier: str) -> dict:
        from citationclaw.core.document_schema import normalize_doi
        work_id, doi = openalex_work_id(identifier), normalize_doi(identifier)
        if not work_id and not doi:
            raise ValueError("Discovery requires an OpenAlex ID or DOI")
        path = work_id or "https://doi.org/" + doi
        return await self._catalog_json("/works/" + quote(path, safe=":/"), select=DISCOVERY_FIELDS)

    async def search_discovery_works(self, title: str, limit: int = 5) -> list:
        if not 1 <= limit <= 10:
            raise ValueError("Discovery limit must be 1..10")
        data = await self._catalog_json("/works", search=title, per_page=limit, select=DISCOVERY_FIELDS)
        if not isinstance(data.get("results"), list):
            raise ValueError("OpenAlex discovery response has no results list")
        return data["results"]

    async def get_author_work_candidates(self, author_id: str, limit: int) -> tuple[dict, list]:
        author_id = parse_openalex_author_id(author_id)
        if not 1 <= limit <= 100:
            raise ValueError("Request between 1 and 100 OpenAlex candidates.")
        author = await self._catalog_json(f"/authors/{author_id}", select="id,display_name,orcid,works_count")
        if author.get("id") != f"https://openalex.org/{author_id}":
            raise RuntimeError("OpenAlex returned a different author ID.")
        page = await self._catalog_json(
            "/works", filter=f"author.id:{author_id}", sort="cited_by_count:desc", per_page=limit,
            select=WORK_FIELDS,
        )
        if not isinstance(page.get("results"), list):
            raise RuntimeError("OpenAlex works response has no results list.")
        return author, page["results"]

    async def get_work(self, work_id: str) -> dict:
        work_id = openalex_work_id(work_id)
        if not work_id:
            raise ValueError("Provide an OpenAlex work ID such as W4226132755.")
        return self._parse_work(await self._catalog_json(f"/works/{work_id}", select=WORK_FIELDS))

    async def get_citing_works_page(self, work_id: str, *, cursor: str, limit: int,
                                    publication_year: Optional[int] = None) -> dict:
        work_id = openalex_work_id(work_id)
        if not work_id:
            raise ValueError("OpenAlex citation search requires a work ID.")
        filters = f"cites:{work_id}"
        if publication_year is not None:
            filters += f",publication_year:{publication_year}"
        return await self._catalog_json(
            "/works", filter=filters, cursor=cursor, per_page=limit,
            sort="cited_by_count:desc", select=WORK_FIELDS,
        )

    async def search_work(self, title: str) -> Optional[dict]:
        url = self._build_search_url(title)
        resp = await self._client.get(url, params=self._params)
        if resp.status_code != 200:
            return None
        data = resp.json()
        results = data.get("results", [])
        if not results:
            return None
        # Validate title match to avoid returning wrong paper's metadata
        result_title = results[0].get("title", "")
        if result_title and title and not self._titles_match(title, result_title):
            return None
        return self._parse_work(results[0])

    @staticmethod
    def _titles_match(query: str, result: str, threshold: float = 0.45) -> bool:
        """Check if result title is similar enough to query (word overlap)."""
        import re as _re
        _stop = {'a', 'an', 'the', 'of', 'in', 'on', 'for', 'and', 'or', 'to',
                 'with', 'by', 'is', 'are', 'from', 'at', 'as', 'its', 'via', 'using'}
        q_words = set(_re.sub(r'[^\w\s]', ' ', query.lower()).split()) - _stop
        r_words = set(_re.sub(r'[^\w\s]', ' ', result.lower()).split()) - _stop
        if not q_words:
            return True
        if len(q_words) <= 3:
            return len(q_words & r_words) >= 1
        return len(q_words & r_words) / len(q_words) >= threshold

    async def get_author(self, author_id: str) -> Optional[dict]:
        url = f"{BASE_URL}/authors/{author_id}"
        resp = await self._client.get(url, params=self._params)
        if resp.status_code != 200:
            return None
        return self._parse_author(resp.json())

    async def batch_search_works(self, titles: List[str], concurrency: int = 10) -> List[Optional[dict]]:
        sem = asyncio.Semaphore(concurrency)
        async def _search(t):
            async with sem:
                return await self.search_work(t)
        return await asyncio.gather(*[_search(t) for t in titles])

    def _build_search_url(self, title: str) -> str:
        # Use title.search filter for precise title matching
        # (the generic search= endpoint often returns unrelated high-citation papers)
        # Strip colons/special chars that break OpenAlex filter syntax
        import re as _re
        clean = _re.sub(r'[:\-,;\'\"()（）\[\]]', ' ', title)
        clean = ' '.join(clean.split())  # collapse whitespace
        return f"{BASE_URL}/works?filter=title.search:{quote(clean)}&per_page=1"

    def _parse_work(self, work: dict) -> dict:
        authors = []
        for authorship in work.get("authorships", []):
            author = authorship.get("author", {})
            institutions = authorship.get("institutions", [])
            inst = institutions[0] if institutions else {}
            authors.append({
                "name": author.get("display_name", ""),
                "openalex_id": author.get("id", ""),
                "affiliation": inst.get("display_name", ""),
                # OpenAlex may include the key with a JSON null value.
                "country": inst.get("country_code") or "",
            })
        oa_loc = work.get("best_oa_location") or {}
        venue = ((work.get("primary_location") or {}).get("source") or {}).get("display_name", "")
        return {
            "title": work.get("title", ""),
            "year": work.get("publication_year"),
            "doi": re.sub(r"^https?://(?:dx\.)?doi\.org/", "", work.get("doi") or "", flags=re.I),
            "cited_by_count": work.get("cited_by_count", 0),
            "openalex_id": work.get("id", ""),
            "authors": authors,
            "oa_pdf_url": oa_loc.get("pdf_url", ""),
            "pdf_url": oa_loc.get("pdf_url") or "",
            "url": work.get("id") or "",
            "publication_types": [work["type"]] if work.get("type") else [],
            "venue": venue,
            "source": "openalex",
            "sources": ["openalex"],
        }

    def _parse_author(self, author: dict) -> dict:
        stats = author.get("summary_stats", {})
        affiliations = author.get("affiliations", [])
        current = affiliations[0] if affiliations else {}
        return {
            "name": author.get("display_name", ""),
            "openalex_id": author.get("id", ""),
            "h_index": stats.get("h_index", 0),
            "citation_count": author.get("cited_by_count", 0),
            "affiliation": current.get("institution", {}).get("display_name", ""),
            "source": "openalex",
        }

    async def search_author_by_name(self, name: str) -> Optional[dict]:
        """Search for an author by display name via OpenAlex Authors API.

        Returns parsed author dict with h_index, affiliation, etc., or None.
        """
        import re as _re
        clean = _re.sub(r'[:\-,;\'\"()（）\[\]]', ' ', name)
        clean = ' '.join(clean.split())
        if not clean or len(clean) < 2:
            return None
        url = f"{BASE_URL}/authors?filter=display_name.search:{quote(clean)}&per_page=1"
        try:
            resp = await self._client.get(url, params=self._params)
            if resp.status_code != 200:
                return None
            data = resp.json()
            results = data.get("results", [])
            if not results:
                return None
            return self._parse_author(results[0])
        except Exception:
            return None

    async def close(self):
        await self._client.aclose()
