"""Known-author publication collection and reproducible citation-count selection."""
from __future__ import annotations

import re
from urllib.parse import urlparse, unquote

from citationclaw.core.citation_identity import openalex_work_id
from citationclaw.core.openalex_client import parse_openalex_author_id
from citationclaw.core.s2_client import S2Client

# 【第二步：获取目标学者的作品列表】接受数字 ID，或从 S2 作者主页路径提取 ID
def parse_author_id(value: str) -> str:
    value = value.strip()
    if value.isdigit():
        return value
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in (
        "semanticscholar.org", "www.semanticscholar.org",
    ):
        raise ValueError("Provide a numeric S2 author ID or Semantic Scholar author profile.")
    match = re.fullmatch(r"/author/(?:[^/]+/)?(\d+)/?", unquote(parsed.path))
    if not match:
        raise ValueError("The S2 profile URL must end in a numeric author ID.")
    return match.group(1)

# 【第二步：获取目标学者的作品列表】根据ID获取作者名字和作品
async def collect_publications(client: S2Client, author_id: str, log=lambda _: None) -> tuple:
    author = await client.get_author_profile(author_id)
    if str(author.get("authorId", "")) != author_id:
        raise ValueError("S2 returned a different author ID.")
    publications = {}
    offset = 0
    while True:
        page = await client.get_author_papers_page(author_id, offset=offset)
        if not isinstance(page.get("data"), list):
            raise ValueError("S2 author publications response has no data list.")
        for raw in page["data"]:
            if raw.get("paperId") and raw.get("title"):
                publications[raw["paperId"]] = client._parse_paper(raw)
        log(f"[Author publications] collected {len(publications)} works")
        next_offset = page.get("next")
        if next_offset is None:
            break
        if not isinstance(next_offset, int) or next_offset <= offset:
            raise ValueError("S2 author pagination did not advance.")
        offset = next_offset
    return author, list(publications.values())

# 【第三步：选择代表作候选】根据引用量和年份筛选作品
def select_publications(publications, top_n=5, year_from=None, year_to=None, types=()):
    if top_n < 1:
        raise ValueError("top_n must be positive.")
    if year_from is not None and year_to is not None and year_from > year_to:
        raise ValueError("year_from must not exceed year_to.")
    allowed = {str(t).strip().lower() for t in types}
    aliases = {"journal": "journalarticle", "conference": "conference", "preprint": "preprint"}
    allowed = {aliases.get(t, t) for t in allowed}
    filtered = {}
    for paper in publications:
        year = paper.get("year")
        if year_from is not None and (year is None or year < year_from):
            continue
        if year_to is not None and (year is None or year > year_to):
            continue
        actual = {str(t).lower() for t in paper.get("publication_types", [])}
        if allowed and not allowed.intersection(actual):
            continue
        if paper.get("s2_id") and paper.get("title"):
            filtered[paper["s2_id"]] = paper
    ordered = sorted(filtered.values(), key=lambda p: (
        -(p.get("cited_by_count") or 0), -(p.get("year") or 0), p["s2_id"],
    ))
    return [
        {
            **paper,
            "selection_rank": rank,
            "selection_reason": (
                f"Rank {rank} by S2 citation count ({paper.get('cited_by_count') or 0}) "
                "within the configured publication filters."
            ),
        }
        for rank, paper in enumerate(ordered[:top_n], 1)
    ]


def selection_citation_source(data: dict) -> str:
    return "openalex" if data["author"].get("source") == "openalex" else "semantic_scholar"


def validate_selection(data: dict) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("author"), dict):
        raise ValueError("Selection file must contain author and selected_publications.")
    author = data["author"]
    byline = author.get("source") == "openalex" and author.get("identity_status") == "byline_candidates"
    if byline:
        if (author.get("authorId") or not str(author.get("name") or "").strip()
                or not re.fullmatch(r"I[0-9]+", str(author.get("institution_id")))):
            raise ValueError("Byline selections require a name and an OpenAlex institution ID.")
    elif author.get("source") == "openalex":
        parse_openalex_author_id(str(author.get("authorId", "")))
    else:
        parse_author_id(str(author.get("authorId", "")))
    citation_source = selection_citation_source(data)
    if data.get("citation_source", "semantic_scholar") != citation_source:
        raise ValueError("Author and citation sources must agree. Regenerate the selection using the matching author route.")
    papers = data.get("selected_publications")
    if not isinstance(papers, list) or not papers:
        raise ValueError("Selection contains no publications.")
    seen = set()
    for paper in papers:
        if not isinstance(paper, dict) or any(
            field not in paper for field in ("title", "authors", "year")
        ):
            raise ValueError("Each selection needs title, authors, year and an ID from the citation source.")
        if citation_source == "openalex":
            paper_id = openalex_work_id(paper.get("openalex_id"))
            if not paper_id:
                raise ValueError("Selected publications must use OpenAlex work IDs.")
        else:
            paper_id = str(paper.get("s2_id", "")).lower()
            if not re.fullmatch(r"[0-9a-f]{40}", paper_id):
                raise ValueError("Selected publications must use S2 paper IDs.")
        if not str(paper["title"]).strip() or not isinstance(paper["authors"], list):
            raise ValueError("Selected title and author list are invalid.")
        if paper["year"] is not None and (
            not isinstance(paper["year"], int) or isinstance(paper["year"], bool)
        ):
            raise ValueError("Selected year must be an integer or null.")
        if paper_id in seen:
            raise ValueError("Selection contains duplicate paper IDs.")
        seen.add(paper_id)
        if byline:
            index = paper.get("target_author_index")
            if type(index) is not int or not 0 <= index < len(paper["authors"]):
                raise ValueError("Missing or invalid target_author_index for byline selection.")
        for author in paper["authors"]:
            if not isinstance(author, dict) or not isinstance(author.get("name"), str):
                raise ValueError("Selected authors must contain name strings.")
    return data
