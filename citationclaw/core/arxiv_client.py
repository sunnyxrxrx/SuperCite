"""arXiv API client for preprint metadata and PDF links.

API docs: https://info.arxiv.org/help/api/
"""
import asyncio
import re
import unicodedata
from typing import Optional, List
from urllib.parse import quote, urlencode
from xml.etree import ElementTree as ET

from citationclaw.core.http_utils import make_async_client

BASE_URL = "https://export.arxiv.org/api"
ATOM_NS = "{http://www.w3.org/2005/Atom}"

class ArxivClient:
    def __init__(self):
        self._client = make_async_client(timeout=30.0)
        self._query_lock = asyncio.Lock()
        self._next_query_at = 0.0

    async def _get(self, url: str, **kwargs):
        # The arXiv API asks for one connection and at least three seconds between requests.
        async with self._query_lock:
            clock = asyncio.get_running_loop().time
            delay = self._next_query_at - clock()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_query_at = clock() + 3.0
            return await self._client.get(url, **kwargs)

    async def search_paper(self, title: str) -> Optional[dict]:
        resp = await self._get(self._build_search_url(title))
        if resp.status_code != 200:
            return None
        entries = self._parse_feed(resp.text)
        if not entries:
            return None
        return entries[0]

    async def discovery_records(self, *, arxiv_id=None, title=None, limit=5) -> list:
        from citationclaw.core.document_schema import parse_arxiv_id
        if not 1 <= limit <= 10:
            raise ValueError("arXiv discovery limit must be 1..10")
        if arxiv_id:
            base, version = parse_arxiv_id(arxiv_id)
            if not base:
                raise ValueError("Invalid arXiv identifier")
            params = {"id_list": base + (f"v{version}" if version else ""), "max_results": limit}
        elif title:
            params = {"search_query": 'ti:"' + str(title).replace('"', ' ') + '"', "max_results": limit}
        else:
            raise ValueError("Provide an arXiv ID or title")
        response = await self._get(BASE_URL + "/query", params=params)
        response.raise_for_status()
        root = ET.fromstring(response.text)
        if any((entry.findtext(ATOM_NS + "title") or "").strip() == "Error" for entry in root.findall(ATOM_NS + "entry")):
            raise ValueError("arXiv returned an error Atom feed")
        return self._parse_feed(response.text)

    async def search_verified_paper(self, title: str, first_author: str) -> Optional[dict]:
        """Find a unique preprint with the same title and first author."""
        title_key = self._title_key(title)
        if not title_key or not first_author:
            return None
        query_title = " ".join(title.replace('"', ' ').split())
        params = urlencode({"search_query": f'ti:"{query_title}"', "max_results": 10})
        response = await self._get(f"{BASE_URL}/query?{params}", timeout=8.0)
        response.raise_for_status()
        matches = {}
        for entry in self._parse_feed(response.text):
            authors = entry["authors"]
            if (
                self._title_key(entry["title"]) == title_key
                and authors
                and self._first_authors_match(first_author, authors[0]["name"])
            ):
                matches[entry["arxiv_id"]] = entry
        return next(iter(matches.values())) if len(matches) == 1 else None

    @staticmethod
    def _title_key(title: str) -> str:
        return "".join(
            c for c in unicodedata.normalize("NFKC", title).casefold()
            if c.isalnum() or c in "+#"
        )

    @staticmethod
    def _first_authors_match(expected: str, actual: str) -> bool:
        def parts(name):
            text = unicodedata.normalize("NFKD", (name or "").casefold())
            text = "".join(c for c in text if not unicodedata.combining(c))
            return re.findall(r"[^\W_]+", text)

        left, right = parts(expected), parts(actual)
        if min(len(left), len(right)) < 2 or left[-1] != right[-1]:
            return False
        given_left, given_right = left[:-1], right[:-1]
        return "".join(given_left) == "".join(given_right) or (
            len(given_left) == len(given_right)
            and all(a == b or (min(len(a), len(b)) == 1 and a[0] == b[0])
                    for a, b in zip(given_left, given_right))
        )

    @staticmethod
    def _titles_match(query: str, result: str, threshold: float = 0.7) -> bool:
        """Check if result title is similar enough to query (word overlap ratio)."""
        q_words = set(re.sub(r'[^\w\s]', ' ', query.lower()).split())
        r_words = set(re.sub(r'[^\w\s]', ' ', result.lower()).split())
        if not q_words:
            return False
        overlap = len(q_words & r_words)
        return overlap / len(q_words) >= threshold

    def _build_search_url(self, title: str) -> str:
        clean_title = re.sub(r'[^\w\s]', ' ', title)
        return f"{BASE_URL}/query?search_query=ti:{quote(clean_title)}&max_results=1"

    def _parse_feed(self, xml_text: str) -> List[dict]:
        root = ET.fromstring(xml_text)
        entries = []
        for entry_el in root.findall(f"{ATOM_NS}entry"):
            entry = self._xml_entry_to_dict(entry_el)
            parsed = self._parse_entry(entry)
            if parsed:
                entries.append(parsed)
        return entries

    def _xml_entry_to_dict(self, entry_el) -> dict:
        """Convert XML entry element to a dict for parsing."""
        entry = {}
        # id
        id_el = entry_el.find(f"{ATOM_NS}id")
        entry["id"] = id_el.text if id_el is not None else ""
        # title
        title_el = entry_el.find(f"{ATOM_NS}title")
        entry["title"] = title_el.text.strip().replace("\n", " ") if title_el is not None else ""
        # summary
        summary_el = entry_el.find(f"{ATOM_NS}summary")
        entry["summary"] = summary_el.text.strip() if summary_el is not None else ""
        # published
        pub_el = entry_el.find(f"{ATOM_NS}published")
        entry["published"] = pub_el.text if pub_el is not None else ""
        entry["updated"] = entry_el.findtext(f"{ATOM_NS}updated")
        entry["doi"] = entry_el.findtext("{http://arxiv.org/schemas/atom}doi")
        entry["journal_ref"] = entry_el.findtext("{http://arxiv.org/schemas/atom}journal_ref")
        # authors
        authors = []
        for author_el in entry_el.findall(f"{ATOM_NS}author"):
            name_el = author_el.find(f"{ATOM_NS}name")
            if name_el is not None:
                authors.append({"name": name_el.text})
        entry["authors"] = authors
        # links
        links = []
        for link_el in entry_el.findall(f"{ATOM_NS}link"):
            links.append({
                "href": link_el.get("href", ""),
                "type": link_el.get("type", ""),
            })
        entry["links"] = links
        return entry

    def _parse_entry(self, entry: dict) -> Optional[dict]:
        from citationclaw.core.document_schema import parse_arxiv_id
        arxiv_id = self._extract_arxiv_id(entry.get("id", ""))
        if not arxiv_id:
            return None
        authors = [{"name": a.get("name", ""), "source": "arxiv"} for a in entry.get("authors", [])]
        pdf_url = ""
        for link in entry.get("links", []):
            if link.get("type") == "application/pdf" or "/pdf/" in link.get("href", ""):
                pdf_url = link["href"]
                break
        year_match = re.search(r'(\d{4})', entry.get("published", ""))
        base, revision = parse_arxiv_id(entry.get("id", ""))
        return {
            "title": entry.get("title", ""),
            "arxiv_id": arxiv_id,
            "arxiv_version_id": base + (f"v{revision}" if revision else "") if base else None,
            "arxiv_version": revision,
            "doi": entry.get("doi"), "journal_ref": entry.get("journal_ref"),
            "published": entry.get("published"), "updated": entry.get("updated"),
            "year": int(year_match.group(1)) if year_match else None,
            "abstract": entry.get("summary", ""),
            "authors": authors,
            "pdf_url": pdf_url,
            "source": "arxiv",
        }

    def _extract_arxiv_id(self, url: str) -> str:
        from citationclaw.core.document_schema import parse_arxiv_id
        base, _ = parse_arxiv_id(url)
        return base or ""

    async def close(self):
        await self._client.aclose()
