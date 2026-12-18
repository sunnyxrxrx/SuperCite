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
WORK_FIELDS = "id,title,doi,publication_year,cited_by_count,authorships,best_oa_location,primary_location,type,abstract_inverted_index"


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
                raise RuntimeError(f"OpenAlex returned HTTP {response.status_code} for {path}.{hint}")

            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, dict) and body.get("reason") == "daily_budget":
                hint = " Configure OPENALEX_API_KEY in the api file and run setup_deepseek.py --configure." if "api_key" not in query else ""
                raise RuntimeError(f"OpenAlex HTTP 429 for {path}: daily quota exhausted. Retry after the quota resets.{hint}")

            retry_after = response.headers.get("Retry-After", "")
            wait = max(int(retry_after), 2**attempt) if retry_after.isdecimal() else 2**attempt
            if attempt < 2 and wait <= 15:
                await asyncio.sleep(wait)
                continue
            hint = f"Retry after {retry_after} seconds." if retry_after.isdecimal() else "Retry later."
            if "api_key" not in query:
                hint += " This request was anonymous; configure OPENALEX_API_KEY in the api file."
            raise RuntimeError(f"OpenAlex HTTP 429 for {path}: rate limited. {hint}")

    async def get_author_work_candidates(self, author_id: str, limit: int) -> tuple[dict, list]:
        author_id = parse_openalex_author_id(author_id)
        if limit is not None and not 1 <= limit <= 100:
            raise ValueError("Request between 1 and 100 OpenAlex candidates.")
        author = await self._catalog_json(f"/authors/{author_id}", select="id,display_name,orcid,works_count")
        if author.get("id") != f"https://openalex.org/{author_id}":
            raise RuntimeError("OpenAlex returned a different author ID.")
        if limit is None:
            cursor, seen, works = "*", set(), []
            while cursor:
                if cursor in seen:
                    raise RuntimeError("Repeated works cursor")
                seen.add(cursor)
                page = await self._catalog_json("/works", filter=f"author.id:{author_id}",
                    sort="cited_by_count:desc", per_page=100, cursor=cursor, select=WORK_FIELDS)
                works.extend(page["results"])
                cursor = (page.get("meta") or {}).get("next_cursor") if page["results"] else None
            return author, works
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

    async def get_public_pdf_urls(self, work_id: str) -> list[str]:
        key = openalex_work_id(work_id)
        if not key:
            raise ValueError("Invalid OpenAlex work ID")
        work = await self._catalog_json(f"/works/{key}", select="id,locations")
        if openalex_work_id(work.get("id")) != key:
            return []
        return [loc["pdf_url"] for loc in work.get("locations") or []
                if loc.get("is_oa") and loc.get("pdf_url")]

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

    def _parse_author_affiliations(self, author: dict) -> dict:
        """作者元数据（含最新单位），用于施引作品作者的批量 h-index 查询。"""
        stats = author.get("summary_stats") or {}
        affiliations = author.get("affiliations") or []
        latest, latest_year = {}, -1
        names = []
        for item in affiliations:
            institution = item.get("institution") or {}
            display = institution.get("display_name") or ""
            if display and display not in names:
                names.append(display)
            years = [y for y in item.get("years") or [] if isinstance(y, int)]
            year = max(years) if years else -1
            if display and year > latest_year:
                latest, latest_year = institution, year
        return {
            "name": author.get("display_name", ""),
            "openalex_id": author.get("id", ""),
            "orcid": author.get("orcid"),
            "h_index": stats.get("h_index", 0),
            "citation_count": author.get("cited_by_count", 0),
            "affiliation": latest.get("display_name", ""),
            "country": (latest.get("country_code") or "").upper(),
            "affiliations": names,
        }

    async def get_authors_by_ids(self, author_ids, chunk_size: int = 50) -> list[dict]:
        """按 OpenAlex 作者 ID 批量取元数据（h-index / 最新单位）；单次最多 50 个。"""
        ids = []
        for value in author_ids:
            try:
                value = parse_openalex_author_id(str(value))
            except ValueError:
                continue
            if value not in ids:
                ids.append(value)
        results = []
        for i in range(0, len(ids), chunk_size):
            chunk = ids[i:i + chunk_size]
            data = await self._catalog_json(
                "/authors", filter="openalex_id:" + "|".join(chunk), per_page=len(chunk),
                select="id,display_name,orcid,summary_stats,affiliations,cited_by_count,works_count")
            results.extend(self._parse_author_affiliations(a) for a in data.get("results") or [])
        return results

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
            author = authorship.get("author") or {}
            institutions = authorship.get("institutions") or []
            inst = institutions[0] if institutions else {}
            authors.append({
                "name": author.get("display_name") or authorship.get("raw_author_name") or "",
                "openalex_id": author.get("id", ""),
                "author_position": authorship.get("author_position"),
                "is_corresponding": authorship.get("is_corresponding"),
                "orcid": author.get("orcid") or authorship.get("raw_orcid"),
                "institutions": institutions,
                "affiliation": inst.get("display_name", ""),
                # OpenAlex may include the key with a JSON null value.
                "country": inst.get("country_code") or "",
            })
        oa_loc = work.get("best_oa_location") or {}
        primary = work.get("primary_location") or {}
        venue = (primary.get("source") or {}).get("display_name", "")
        return {
            "title": work.get("title", ""),
            "abstract": " ".join(word for _, word in sorted(
                (i, word) for word, positions in (work.get("abstract_inverted_index") or {}).items()
                for i in positions)),
            "primary_location": primary,
            "year": work.get("publication_year"),
            "doi": re.sub(r"^https?://(?:dx\.)?doi\.org/", "", work.get("doi") or "", flags=re.I),
            "cited_by_count": work.get("cited_by_count", 0),
            "openalex_id": work.get("id", ""),
            "authors": authors,
            "oa_pdf_url": oa_loc.get("pdf_url", ""),
            "pdf_url": oa_loc.get("pdf_url") or primary.get("pdf_url") or "",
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
