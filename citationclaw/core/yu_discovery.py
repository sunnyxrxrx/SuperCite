"""Build a bounded project search queue from works attributed to the SJTU Kai Yu."""

import asyncio
import json
import re
from pathlib import Path

from citationclaw.core.community_verification import paper_keys
from citationclaw.core.document_schema import normalize_doi, normalize_title

AUTHOR = "A5043098653"


async def from_author(limit):
    from citationclaw.app.config_manager import ConfigManager
    from citationclaw.core.openalex_client import OpenAlexClient

    client = OpenAlexClient(api_key=ConfigManager().get().openalex_api_key)
    try:
        author, works = await client.get_author_work_candidates(AUTHOR, limit)
        if str(author.get("id")).rstrip("/").split("/")[-1] != AUTHOR:
            raise ValueError("OpenAlex author mismatch")
        result = []
        for raw in works:
            item = client._parse_work(raw)
            inverted = raw.get("abstract_inverted_index") or {}
            tokens = sorted((i, word) for word, indices in inverted.items() for i in indices)
            item["abstract"] = " ".join(word for _, word in tokens)
            result.append(item)
        return result
    finally:
        await client.close()


def local_works(source):
    from citationclaw.core.ecosystem_io import read_jsonl

    if not source:
        return
    source = Path(source)
    path = source if source.is_file() else source / "selected_publications.json"
    if path.is_file() and path.suffix == ".json":
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        yield from obj.get("selected_publications", [obj])
    for file in [source / "input_records.jsonl", *sorted(source.glob("*/result/input_records.jsonl"))]:
        if file.is_file():
            for record in read_jsonl(file):
                yield record.get("Target_Metadata") or {}
                yield record.get("PaperIdentity") or {}


def prepare(projects, source, limit=10, author_id=None):
    if not 1 <= limit <= 50 or author_id not in (None, AUTHOR):
        raise ValueError("Expected Kai Yu's OpenAlex ID and 1..50 works")
    queue, abstracts = {}, []
    status = dict(author=AUTHOR, openalex="not_requested", skipped=0, limit=limit)
    remote = []
    if author_id:
        try:
            remote = asyncio.run(from_author(limit))
            status["openalex"] = "ok"
        except Exception as exc:
            status["openalex"] = "failed"
            status["error_type"] = type(exc).__name__
    mappings = {p["paper_id"]: p for p in projects}
    known = {normalize_doi(key): key for key in mappings if normalize_doi(key)}
    for origin, works in (("input", local_works(source)), ("openalex", remote)):
        for work in works:
            if len(queue) >= limit:
                break
            ids = {
                str(a.get("openalex_id") or a.get("authorId") or "").rstrip("/").split("/")[-1]
                for a in work.get("authors") or []
                if isinstance(a, dict)
            }
            title = work.get("title")
            doi = normalize_doi(work.get("doi"))
            key = work.get("canonical_paper_id") or ("doi:" + doi if doi else "")
            oa = str(work.get("openalex_id") or "").split("/")[-1]
            if not key and re.fullmatch(r"W\d+", oa):
                key = "openalex:" + oa
            if not key and paper_keys(work)["arxiv"]:
                key = "arxiv:" + paper_keys(work)["arxiv"]
            if AUTHOR not in ids or not title or not key or paper_keys(work).get("ambiguous"):
                status["skipped"] += 1
                continue
            key = known.get(normalize_doi(key), key)
            if key in queue:
                continue
            ref = mappings.get(key)
            if ref and (
                normalize_title(title) != normalize_title(ref["title"])
                or (ref.get("arxiv_id") and paper_keys(work).get("arxiv") not in (None, ref["arxiv_id"]))
            ):
                status["skipped"] += 1
                continue
            queue[key] = dict(
                title=title,
                canonical_paper_id=key,
                doi=doi,
                origin=origin,
                arxiv_id=work.get("arxiv_id") or (ref or {}).get("arxiv_id"),
            )
            if work.get("abstract"):
                abstracts.append(
                    dict(
                        canonical_paper_id=key,
                        title=title,
                        abstract=work["abstract"],
                        identity_status="matched",
                        parse_status="ok",
                        source_url="https://openalex.org/" + oa if re.fullmatch(r"W\d+", oa) else None,
                    )
                )
    status["selected"] = len(queue)
    for key, item in mappings.items():
        queue.setdefault(
            key,
            dict(
                canonical_paper_id=key,
                title=item["title"],
                arxiv_id=item.get("arxiv_id"),
                origin="reviewed_list",
            ),
        )
    return list(queue.values()), abstracts, status
