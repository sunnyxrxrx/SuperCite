"""外部数据源适配器：OpenAlex / ORCID / 个人主页 / arXiv / Semantic Scholar。

每个适配器只做"取数 + 解析成中性结构"，不做任何合并或打分判断。
任何一次失败都会抛 :class:`citationclaw.enhance.net.FetchError`，由调用方记录并降级。
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from typing import Iterable

from citationclaw.enhance.net import FetchError, HttpCache, http_get

OPENALEX_BASE = "https://api.openalex.org"
ORCID_BASE = "https://pub.orcid.org/v3.0"
ARXIV_API = "http://export.arxiv.org/api/query"
S2_BASE = "https://api.semanticscholar.org/graph/v1"

AUTHOR_FIELDS = (
    "id,display_name,display_name_alternatives,orcid,works_count,cited_by_count,"
    "last_known_institutions,affiliations,summary_stats,topics,x_concepts"
)
WORK_FIELDS = (
    "id,doi,title,publication_year,cited_by_count,citation_normalized_percentile,counts_by_year,"
    "type,authorships,primary_location,best_oa_location,primary_topic,topics,"
    "abstract_inverted_index,referenced_works_count,is_retracted,language"
)


def _strip_orcid(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"^https?://orcid\.org/", "", value.strip(), flags=re.I).upper()


def _strip_openalex_id(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"^https?://openalex\.org/", "", value.strip(), flags=re.I)


def reconstruct_abstract(inverted_index: dict | None) -> str:
    """OpenAlex 的 abstract_inverted_index → 正常文本。"""

    if not inverted_index:
        return ""
    positions: list[tuple[int, str]] = []
    for word, indexes in inverted_index.items():
        for index in indexes or []:
            positions.append((int(index), word))
    positions.sort(key=lambda item: item[0])
    return " ".join(word for _, word in positions)


def _parse_author(raw: dict) -> dict:
    affiliations = []
    for item in raw.get("affiliations") or []:
        institution = (item.get("institution") or {}).get("display_name") or ""
        years = [int(y) for y in (item.get("years") or []) if isinstance(y, (int, str)) and str(y).isdigit()]
        if institution:
            affiliations.append({"institution": institution, "years": sorted(set(years))})
    topics = []
    for topic in (raw.get("topics") or [])[:10]:
        topics.append({
            "name": topic.get("display_name") or "",
            "field": ((topic.get("field") or {}).get("display_name")) or "",
            "subfield": ((topic.get("subfield") or {}).get("display_name")) or "",
            "score": topic.get("score"),
        })
    stats = raw.get("summary_stats") or {}
    return {
        "openalex_id": _strip_openalex_id(raw.get("id")),
        "display_name": raw.get("display_name") or "",
        "aliases": [a for a in (raw.get("display_name_alternatives") or []) if a],
        "orcid": _strip_orcid(raw.get("orcid")),
        "works_count": raw.get("works_count") or 0,
        "cited_by_count": raw.get("cited_by_count") or 0,
        "h_index": stats.get("h_index"),
        "i10_index": stats.get("i10_index"),
        "last_known_institutions": [
            (i or {}).get("display_name") for i in (raw.get("last_known_institutions") or []) if i
        ],
        "affiliations": affiliations,
        "topics": topics,
    }


class OpenAlexSource:
    def __init__(self, api_key: str = "", mailto: str = "", cache: HttpCache | None = None):
        self.api_key = api_key
        self.mailto = mailto
        self.cache = cache

    def _params(self, **extra) -> dict:
        params = {"api_key": self.api_key or None, "mailto": self.mailto or None}
        params.update(extra)
        return params

    def get_author(self, author_id: str) -> dict:
        author_id = _strip_openalex_id(author_id).upper()
        result = http_get(
            f"{OPENALEX_BASE}/authors/{author_id}", params=self._params(select=AUTHOR_FIELDS),
            cache=self.cache, headers={"Accept": "application/json"},
        )
        payload = result.json()
        if _strip_openalex_id(payload.get("id")) != author_id:
            raise FetchError(result.url, result.status, "OpenAlex 返回了不同的作者 ID")
        return _parse_author(payload)

    def search_authors(self, name: str, per_page: int = 50, pages: int = 1) -> list[dict]:
        authors: list[dict] = []
        cursor = "*"
        for _ in range(max(1, pages)):
            result = http_get(
                f"{OPENALEX_BASE}/authors",
                params=self._params(
                    filter=f'display_name.search:"{name}"', per_page=per_page, cursor=cursor,
                    select=AUTHOR_FIELDS, sort="cited_by_count:desc",
                ),
                cache=self.cache,
            )
            payload = result.json()
            for item in payload.get("results") or []:
                authors.append(_parse_author(item))
            cursor = ((payload.get("meta") or {}).get("next_cursor")) or ""
            if not cursor:
                break
        return authors

    def iter_author_works(self, author_id: str, per_page: int = 200, max_works: int = 2000) -> list[dict]:
        author_id = _strip_openalex_id(author_id).upper()
        works: list[dict] = []
        cursor = "*"
        while cursor and len(works) < max_works:
            result = http_get(
                f"{OPENALEX_BASE}/works",
                params=self._params(
                    filter=f"author.id:{author_id}", per_page=per_page, cursor=cursor,
                    select=WORK_FIELDS, sort="publication_year:desc",
                ),
                cache=self.cache,
            )
            payload = result.json()
            results = payload.get("results") or []
            if not results:
                break
            works.extend(_parse_work(item) for item in results)
            cursor = ((payload.get("meta") or {}).get("next_cursor")) or ""
        return works


def _parse_work(raw: dict) -> dict:
    authors = []
    for authorship in raw.get("authorships") or []:
        author = authorship.get("author") or {}
        institutions = authorship.get("institutions") or []
        authors.append({
            "name": author.get("display_name") or "",
            "raw_name": authorship.get("raw_author_name") or "",
            "openalex_id": _strip_openalex_id(author.get("id")),
            "position": authorship.get("author_position") or "",
            "is_corresponding": bool(authorship.get("is_corresponding")),
            "institutions": [i.get("display_name") for i in institutions if i],
            "country": ((institutions[0] or {}).get("country_code") if institutions else "") or "",
        })
    primary = raw.get("primary_location") or {}
    best_oa = raw.get("best_oa_location") or {}
    source = (primary.get("source") or {})
    topic = raw.get("primary_topic") or {}
    percentile = raw.get("citation_normalized_percentile") or {}
    return {
        "openalex_id": _strip_openalex_id(raw.get("id")),
        "doi": re.sub(r"^https?://(?:dx\.)?doi\.org/", "", (raw.get("doi") or ""), flags=re.I).lower(),
        "title": (raw.get("title") or "").strip(),
        "year": raw.get("publication_year"),
        "cites": raw.get("cited_by_count") or 0,
        "counts_by_year": raw.get("counts_by_year") or [],
        "percentile": percentile.get("value"),
        "in_top_1pct": bool(percentile.get("is_in_top_1_percent")),
        "in_top_10pct": bool(percentile.get("is_in_top_10_percent")),
        "type": raw.get("type") or "",
        "venue": (source.get("display_name") or "").strip(),
        "venue_id": source.get("id") or "",
        "venue_type": source.get("type") or "",
        "authors": authors,
        "abstract": reconstruct_abstract(raw.get("abstract_inverted_index")),
        "topic": {
            "name": topic.get("display_name") or "",
            "field": ((topic.get("field") or {}).get("display_name")) or "",
            "subfield": ((topic.get("subfield") or {}).get("display_name")) or "",
            "domain": ((topic.get("domain") or {}).get("display_name")) or "",
        },
        "topics": [
            {
                "name": (t or {}).get("display_name") or "",
                "subfield": (((t or {}).get("subfield") or {}).get("display_name")) or "",
                "score": (t or {}).get("score"),
            }
            for t in (raw.get("topics") or [])[:6]
        ],
        "pdf_url": best_oa.get("pdf_url") or primary.get("pdf_url") or "",
        "landing_url": best_oa.get("landing_page_url") or primary.get("landing_page_url") or "",
        "referenced_works_count": raw.get("referenced_works_count") or 0,
        "is_retracted": bool(raw.get("is_retracted")),
        "language": raw.get("language") or "",
        "source": "openalex",
    }


@dataclass
class OrcidEmployment:
    role: str
    organization: str
    department: str = ""
    start_year: int | None = None
    end_year: int | None = None
    url: str = ""
    source_url: str = ""


class OrcidSource:
    def __init__(self, cache: HttpCache | None = None):
        self.cache = cache

    def _get(self, orcid: str, section: str) -> dict:
        orcid = _strip_orcid(orcid)
        result = http_get(
            f"{ORCID_BASE}/{orcid}/{section}", headers={"Accept": "application/json"},
            cache=self.cache, allow_404=True,
        )
        if result.status == 404:
            return {}
        try:
            return result.json()
        except json.JSONDecodeError as error:  # pragma: no cover
            raise FetchError(result.url, result.status, f"ORCID 返回非 JSON：{error}") from None

    def employments(self, orcid: str) -> list[OrcidEmployment]:
        payload = self._get(orcid, "employments")
        records: list[OrcidEmployment] = []
        for group in payload.get("affiliation-group") or []:
            for summary in group.get("summaries") or []:
                item = summary.get("employment-summary") or {}
                organization = (item.get("organization") or {}).get("name") or ""
                records.append(OrcidEmployment(
                    role=item.get("role-title") or "",
                    organization=organization,
                    department=item.get("department-name") or "",
                    start_year=_orcid_year(item.get("start-date")),
                    end_year=_orcid_year(item.get("end-date")),
                    url=((item.get("url") or {}) or {}).get("value") or "",
                    source_url=f"https://orcid.org/{_strip_orcid(orcid)}",
                ))
        return records

    def person(self, orcid: str) -> dict:
        payload = self._get(orcid, "person")
        name = (payload.get("name") or {})
        given = ((name.get("given-names") or {}) or {}).get("value")
        family = ((name.get("family-name") or {}) or {}).get("value")
        other = []
        for item in (payload.get("other-names") or {}).get("other-name") or []:
            if (item or {}).get("content"):
                other.append(item["content"])
        return {"given": given, "family": family, "other_names": other}


def _orcid_year(value) -> int | None:
    if not isinstance(value, dict):
        return None
    year = value.get("year")
    if isinstance(year, dict):
        year = year.get("value")
    try:
        return int(year) if year else None
    except (TypeError, ValueError):
        return None


@dataclass
class PageSnapshot:
    url: str
    status: int
    html: str = ""
    text: str = ""
    links: list[str] = field(default_factory=list)
    error: str = ""


def _html_to_text(html: str) -> str:
    text = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(p|div|li|tr|h[1-6]|td|table|section)>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    import html as html_module
    text = html_module.unescape(text)
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


class HomepageSource:
    def __init__(self, cache: HttpCache | None = None):
        self.cache = cache

    def fetch(self, url: str) -> PageSnapshot:
        try:
            result = http_get(url, cache=self.cache, headers={
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en,zh-CN;q=0.9",
            })
        except FetchError as error:
            return PageSnapshot(url=url, status=error.status or 0, error=str(error))
        html = result.body.decode("utf-8", errors="replace")
        links = []
        for match in re.finditer(r"""href=["']([^"'#]+)["']""", html, flags=re.I):
            link = match.group(1).strip()
            if link.startswith(("http://", "https://", "/", "./")) and link not in links:
                links.append(link)
        return PageSnapshot(url=url, status=result.status, html=html, text=_html_to_text(html), links=links)


class ArxivSource:
    def __init__(self, cache: HttpCache | None = None):
        self.cache = cache

    def find_pdf(self, title: str, author_names: list[str] | None = None) -> str:
        """按标题找 arXiv 预印本 PDF；找不到或不能确认是同一篇时返回空串。

        宁可返回空串，也不能把别的论文的 PDF 当成目标论文的证据来源。
        """

        query = _arxiv_query(title)
        if not query:
            return ""
        try:
            result = http_get(
                ARXIV_API, params={"search_query": f'ti:"{query}"', "max_results": 5},
                cache=self.cache, retries=1, timeout=15,
            )
        except FetchError:
            return ""
        xml = result.body.decode("utf-8", errors="replace")
        entries = re.findall(r"<entry>(.*?)</entry>", xml, flags=re.S)
        target = _normalize_title(title)
        target_surnames = {_surname(name) for name in (author_names or [])} - {""}
        for entry in entries:
            entry_title = re.search(r"<title>(.*?)</title>", entry, flags=re.S)
            entry_id = re.search(r"<id>(.*?)</id>", entry, flags=re.S)
            if not entry_title or not entry_id:
                continue
            candidate = _normalize_title(re.sub(r"\s+", " ", entry_title.group(1)))
            if _title_overlap(target, candidate) < 0.95:
                continue
            if target_surnames:
                entry_surnames = {_surname(name) for name in re.findall(r"<name>(.*?)</name>", entry, flags=re.S)}
                if not (target_surnames & entry_surnames):
                    continue
            arxiv_id = entry_id.group(1).rstrip("/").split("/abs/")[-1]
            return f"https://arxiv.org/pdf/{arxiv_id}"
        return ""


def _surname(name: str) -> str:
    parts = [part for part in re.split(r"\s+", (name or "").strip()) if part]
    if not parts:
        return ""
    if "," in name:
        return parts[0].strip(",").casefold()
    return parts[-1].casefold()


def _arxiv_query(title: str) -> str:
    clean = re.sub(r"[^0-9A-Za-z\s\-]", " ", unicodedata.normalize("NFKC", title))
    words = [w for w in clean.split() if len(w) > 2][:12]
    return " ".join(words)


STOPWORDS = {
    "a", "an", "the", "of", "in", "on", "for", "and", "or", "to", "with", "by", "is", "are",
    "from", "at", "as", "its", "via", "using", "towards", "toward", "into", "we", "our",
}


def _normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKC", title or "").lower()
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", text)
    return " ".join(text.split())


def _title_overlap(a: str, b: str) -> float:
    words_a = {w for w in a.split() if w not in STOPWORDS}
    words_b = {w for w in b.split() if w not in STOPWORDS}
    if not words_a or not words_b:
        return 0.0
    return len(words_a & words_b) / len(words_a | words_b)


class SemanticScholarSource:
    """可选数据源。Semantic Scholar 经常限流，失败即降级，不影响主流程。"""

    def __init__(self, api_key: str = "", cache: HttpCache | None = None):
        self.api_key = api_key
        self.cache = cache

    def search_authors(self, name: str, limit: int = 10) -> list[dict]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        result = http_get(
            f"{S2_BASE}/author/search",
            params={"query": name, "fields": "name,affiliations,paperCount,citationCount,hIndex,externalIds,homepage", "limit": limit},
            headers=headers, cache=self.cache, retries=2,
        )
        payload = result.json()
        authors = []
        for item in payload.get("data") or []:
            authors.append({
                "s2_id": item.get("authorId") or "",
                "display_name": item.get("name") or "",
                "affiliations": item.get("affiliations") or [],
                "works_count": item.get("paperCount") or 0,
                "cited_by_count": item.get("citationCount") or 0,
                "h_index": item.get("hIndex"),
                "homepage": item.get("homepage") or "",
                "orcid": _strip_orcid(((item.get("externalIds") or {}).get("ORCID"))),
            })
        return authors


def ascii_slug(text: str, limit: int = 60) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = re.sub(r"[^0-9A-Za-z]+", "-", text).strip("-").lower()
    return text[:limit] or "unknown"


def iter_pairs(items: Iterable) -> list[tuple]:
    items = list(items)
    return [(items[i], items[j]) for i in range(len(items)) for j in range(i + 1, len(items))]


def url_quote(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")
