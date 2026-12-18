"""Try structured sources before the PDF pipeline, using its existing evidence format."""

import asyncio
from types import SimpleNamespace
from urllib.parse import urlsplit

from .citation_identity import document_key
from .document_schema import normalize_doi, normalize_title, parse_arxiv_id, safe_url, stable_id
from .fulltext_fetcher import FullTextFetcher
from .html_fulltext import HTMLFullTextParser
from .pdf_parser import sentence_spans

HTML_HOSTS = frozenset({
    "arxiv.org", "www.arxiv.org", "export.arxiv.org", "pmc.ncbi.nlm.nih.gov",
    "elifesciences.org", "journals.plos.org", "www.nature.com", "aclanthology.org",
    "openreview.net",
})
CONTENT_HOST = "content.openalex.org"
MAX_SOURCES = 4


def arxiv_identity(metadata):
    locations = [metadata.get("best_oa_location"), metadata.get("primary_location"),
                 *(metadata.get("locations") or [])]
    doi = normalize_doi(metadata.get("doi")) or ""
    values = [metadata.get("arxiv_id"), doi.removeprefix("10.48550/arxiv."),
              metadata.get("pdf_url"), metadata.get("oa_pdf_url"), metadata.get("url")]
    for loc in locations:
        if isinstance(loc, dict):
            values.extend((loc.get("landing_page_url"), loc.get("pdf_url")))
    for value in values:
        found = parse_arxiv_id(value)
        if found[0]:
            return found
    return None, None


def candidates(metadata, allow_tei=False):
    aid, version = arxiv_identity(metadata)
    urls = []
    if aid:
        urls.append(("html", f"https://arxiv.org/html/{aid}" + (f"v{version}" if version else "")))
    for location in [metadata.get("best_oa_location"), metadata.get("primary_location"),
                     *(metadata.get("locations") or [])]:
        if not isinstance(location, dict):
            continue
        url = safe_url(location.get("landing_page_url"))
        if url:
            parsed = urlsplit(url)
            if parsed.scheme == "https" and parsed.hostname in HTML_HOSTS and parsed.hostname not in (
                "arxiv.org", "www.arxiv.org", "export.arxiv.org"
            ):
                urls.append(("html", url))
    tei = safe_url((metadata.get("content_urls") or {}).get("grobid_xml"))
    if (allow_tei and (metadata.get("has_content") or {}).get("grobid_xml") is True and tei
            and urlsplit(tei).hostname == CONTENT_HOST and urlsplit(tei).scheme == "https"):
        urls = [*dict.fromkeys(urls)][:MAX_SOURCES - 1] + [("tei_xml", tei)]
    return list(dict.fromkeys(urls))[:MAX_SOURCES]


def matches_document(document, metadata, requested_url):
    if document.parse_status not in {"ok", "partial"}:
        return False
    title = normalize_title(metadata.get("title"))
    page_title = normalize_title(document.title)
    expected_arxiv, _ = arxiv_identity(metadata)
    requested_id, requested_version = parse_arxiv_id(requested_url)
    observed_id, observed_version = parse_arxiv_id(document.observed_ids.get("arxiv"))
    final_id, final_version = parse_arxiv_id(document.source_url)
    arxiv_html = (document.source_type == "html" and requested_id and final_id
                  and urlsplit(requested_url).path.startswith("/html/")
                  and urlsplit(document.source_url).path.startswith("/html/"))
    if expected_arxiv and any(i and i != expected_arxiv for i in (observed_id, final_id)):
        return False
    if requested_version and (requested_version != (observed_version or final_version)
                              or (final_version and final_version != requested_version)):
        return False
    if arxiv_html:
        # arXiv HTML conversions can add title notes and omit parts of the byline.
        return bool(title and requested_id == final_id and observed_id in (None, final_id)
                    and f" {title} " in f" {page_title} ")
    if not title or page_title != title:
        return False
    expected_doi = normalize_doi(metadata.get("doi"))
    actual_doi = normalize_doi(document.observed_ids.get("doi"))
    if expected_doi and actual_doi and expected_doi != actual_doi:
        if not expected_arxiv or actual_doi != "10.48550/arxiv." + expected_arxiv:
            return False
    expected_names = {normalize_title(a.get("name")) for a in metadata.get("authors") or []} - {""}
    actual_names = {normalize_title(a.get("name")) for a in document.authors} - {""}
    if expected_names and actual_names and not expected_names.intersection(actual_names):
        # Published indexes can invert name order.
        if not ({tuple(sorted(n.split())) for n in expected_names}
                & {tuple(sorted(n.split())) for n in actual_names}):
            return False
    return bool((expected_doi and expected_doi == actual_doi)
                or (expected_arxiv and expected_arxiv in (observed_id, final_id)
                    and (not requested_id or requested_id == final_id))
                or (expected_names and actual_names))


def citation_contexts(document, target):
    title = normalize_title(target.get("title"))
    target_doi = normalize_doi(target.get("doi"))
    target_arxiv, _ = arxiv_identity(target)
    matches = []
    for ref in document.references:
        doi = normalize_doi(ref.get("doi"))
        arxiv = ref.get("arxiv_id")
        if target_doi and doi and target_doi != doi and not (target_arxiv and arxiv == target_arxiv):
            continue
        if target_arxiv and arxiv and arxiv != target_arxiv:
            continue
        raw = " " + normalize_title(ref["raw_reference"]) + " "
        if ((target_doi and doi == target_doi) or (target_arxiv and arxiv == target_arxiv)
                or (title and title == normalize_title(ref.get("title")))
                or (len(title) >= 16 and f" {title} " in raw)):
            matches.append(ref)
    if len(matches) != 1:
        return []
    ref = matches[0]
    refs_by_unit = {}
    for mention in document.citation_mentions:
        unit = mention.get("paragraph_id") or mention.get("table_id")
        refs_by_unit.setdefault((unit, mention["context_text"]), []).append(mention)
    contexts = []
    seen = set()
    headings = {p["paragraph_id"]: p.get("section_title") for p in document.paragraphs}
    for (unit, text), mentions in refs_by_unit.items():
        # Prose only for this first integration. Let the unchanged PDF path
        # handle cases that only have table evidence or cannot be localized.
        section = headings.get(unit) or "Body"
        if (not text or mentions[0].get("table_id")
                or normalize_title(section) in ("references", "bibliography", "reference list")):
            continue
        for mention in mentions:
            marker = mention["citation_marker"]
            if mention["reference_id"] != ref["reference_id"] or not marker or text.count(marker) != 1:
                continue
            start = text.index(marker)
            lo, hi = next(((a, b) for a, b in sentence_spans(text) if a <= start and start + len(marker) <= b),
                          (0, len(text)))
            quote = text[lo:hi].strip()
            if (unit, quote) in seen:
                continue
            seen.add((unit, quote))
            joint = any(other["reference_id"] != ref["reference_id"]
                        and other["citation_marker"] and other["citation_marker"] in quote for other in mentions)
            contexts.append(dict(
                section=section, source=document.source_type, match_type="direct",
                evidence_id=f"E{len(contexts) + 1:03}", paragraph_id=unit, sentence=quote,
                raw_sentence=quote, citation_key=marker, ref_entry=ref["raw_reference"],
                reference_match="confirmed", match_method="structured_reference",
                joint_citation=joint, page=None, evidence_type="sentence", context_expanded=False,
                marker_offset=start, text=text[max(0, lo-300):hi+300],
                expanded_text=text[max(0, lo-900):hi+900],
                source_url=document.source_url, source_locator=mention["source_locator"],
                document_id=document.document_id, content_hash=document.content_hash,
            ))
    if not contexts:
        return []
    return [dict(section="References", match_type="matched_reference", source=document.source_type,
                 reference_match="confirmed", text=ref["raw_reference"]), *contexts]


async def prepare_structured_evidence(records, config, *, cancel=None):
    # Content requests may incur charges; do not enable them with the metadata key alone.
    allow_tei = bool(getattr(config, "fulltext_allow_openalex_content", False) and config.openalex_api_key)
    eligible = [r for r in records if not r["self_citation"].get("is_self_citation")
                and candidates(r["metadata"], allow_tei)]
    if not eligible:
        return
    fetcher = FullTextFetcher(allowed_hosts=HTML_HOSTS | {CONTENT_HOST},
                              timeout=8, max_requests=len(eligible) * MAX_SOURCES * 4)
    sem = asyncio.Semaphore(10)
    documents = {}
    html = HTMLFullTextParser()

    async def load(source, metadata):
        if source.source_type == "tei_xml":
            from .tei_fulltext import TEIFullTextParser

            parser = TEIFullTextParser()
        else:
            parser = html
        fetched = await fetcher.fetch(source, api_key=config.openalex_api_key)
        document = await asyncio.to_thread(parser.parse, fetched.data, source, encoding=fetched.encoding,
                                           retrieved_at=fetched.retrieved_at)
        document.source_url = fetched.final_url
        return document if matches_document(document, metadata, source.url) else None

    async def one(record):
        async with sem:
            metadata = record["metadata"]
            key = document_key(record["paper"], metadata)
            target = dict(record["paper"].get("target_metadata") or {})
            target.setdefault("title", record["canonical_title"])
            attempts = record.setdefault("structured_attempts", [])
            for kind, url in candidates(metadata, allow_tei):
                if cancel and cancel():
                    return
                source = SimpleNamespace(canonical_paper_id=key, version_id=stable_id("version", url),
                                         provider=urlsplit(url).hostname, url=url, source_type=kind,
                                         requires_api_key=kind == "tei_xml")
                lookup = (key, kind, url)
                if lookup not in documents:
                    documents[lookup] = asyncio.create_task(load(source, metadata))
                try:
                    document = await documents[lookup]
                    contexts = citation_contexts(document, target) if document else []
                    attempts.append(dict(source=kind, url=url, status=(
                        "located" if contexts else "citation_not_located" if document else "not_verified")))
                    if contexts:
                        record["structured_contexts"] = contexts
                        return
                except Exception as exc:
                    attempt = dict(source=kind, url=url, status=getattr(exc, "status", type(exc).__name__))
                    if getattr(exc, "status_code", None):
                        attempt["http_status"] = exc.status_code
                    attempts.append(attempt)

    try:
        await asyncio.gather(*(one(record) for record in eligible))
    finally:
        await fetcher.close()
