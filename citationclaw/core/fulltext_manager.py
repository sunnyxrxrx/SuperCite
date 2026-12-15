"""Deterministic bounded acquisition and version/identity checks (Stage 2)."""
from dataclasses import dataclass
import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit
from difflib import SequenceMatcher
from citationclaw.core.document_schema import normalize_title, normalize_doi, parse_arxiv_id, now, sanitize_metadata
from citationclaw.core.unified_document import UnifiedDocument
from citationclaw.core.html_fulltext import HTMLFullTextParser
from citationclaw.core.tei_fulltext import TEIFullTextParser
from citationclaw.core.pdf_document_adapter import PDFDocumentAdapter
from citationclaw.core.fulltext_fetcher import FullTextFetcher, FetchError
from citationclaw.core.evidence_audit import error_record
from citationclaw.core.unified_citations import citation_contexts


@dataclass
class AcquisitionResult:
    status: str
    document: UnifiedDocument | None
    attempts: list


def validate_document(doc, identity, candidate, version=None, final_url=None):
    observed_doi = normalize_doi(doc.observed_ids.get("doi"))
    expected_dois = {normalize_doi(v) for v in identity.external_ids.get("doi", [])} | {normalize_doi(identity.doi)}
    expected_dois.discard(None)
    observed_arxiv, observed_revision = parse_arxiv_id(doc.observed_ids.get("arxiv"))
    expected_arxiv = parse_arxiv_id(identity.arxiv_id)[0]
    requested_arxiv, requested_revision = parse_arxiv_id(candidate.url)
    final_arxiv, final_revision = parse_arxiv_id(final_url)
    if observed_doi and expected_dois and observed_doi not in expected_dois:
        return "identity_mismatch", "document_doi_conflicts"
    if observed_arxiv and expected_arxiv and observed_arxiv != expected_arxiv:
        return "identity_mismatch", "document_arxiv_conflicts"
    if requested_arxiv and final_arxiv and requested_arxiv != final_arxiv:
        return "identity_mismatch", "redirect_changed_arxiv_work"
    expected_revision = ((version.external_ids.get("arxiv_version") if version else None) or requested_revision)
    if expected_revision and (observed_revision or final_revision) and expected_revision != (observed_revision or final_revision):
        return "version_mismatch", "document_arxiv_revision_conflicts"
    if expected_revision and not (observed_revision or final_revision):
        return "version_uncertain", "requested_revision_not_confirmed"
    left, right = normalize_title(identity.title), normalize_title(doc.title)
    title_match = bool(left and right and (left == right or len(left) >= 30 and SequenceMatcher(None, left, right).ratio() >= .97))
    # PDF text layers often omit metadata. Verify first-page text against supplied
    # metadata without inventing a PDF byline or assigning the expected title.
    first_page = " ".join(p["text"] for p in doc.paragraphs if (p.get("source_locator") or {}).get("page_number") == 1) if doc.source_type == "pdf" else ""
    if not right and left and left in normalize_title(first_page):
        title_match = True
    if left and right and not title_match:
        return "identity_mismatch", "document_title_conflicts"
    expected_names = {normalize_title(a.get("name") if isinstance(a, dict) else a) for a in identity.authors} - {""}
    actual_names = {normalize_title(a.get("name")) for a in doc.authors} - {""}
    author_match = bool(expected_names & actual_names) or bool(first_page and any(n in normalize_title(first_page) for n in expected_names))
    if expected_names and actual_names and not author_match:
        return "identity_mismatch", "document_authors_conflict"
    strong = bool(observed_doi and observed_doi in expected_dois or observed_arxiv and observed_arxiv == expected_arxiv or final_arxiv and final_arxiv == expected_arxiv)
    if title_match and (author_match or strong):
        doc.identity_status = "matched"
        doc.identity_evidence.append({"title_match": True, "author_match": author_match, "explicit_id_match": strong,
            "requested_revision": expected_revision, "observed_revision": observed_revision or final_revision,
            "version_status": "fixed_revision" if expected_revision else "revision_not_pinned"})
        return "matched", "title_and_author_or_identifier"
    doc.identity_status = "uncertain"
    return "identity_uncertain", "insufficient_document_metadata"


class FullTextManager:
    def __init__(self, *, fetcher=None, format_order=("html", "tei_xml", "pdf"), max_attempts=4,
                 content_budget_usd=0., content_unit_cost_usd=.01, api_key=None, output_dir=None,
                 save_raw=False, pdf_downloader=None, shared_cache=None, metrics=None,
                 refresh_documents=False, parser_versions=None, local_materials=None):
        if set(format_order) != {"html", "tei_xml", "pdf"} or len(format_order) != 3:
            raise ValueError("format_order must contain html, tei_xml and pdf exactly once")
        if not 1 <= max_attempts <= 20 or content_budget_usd < 0 or content_unit_cost_usd <= 0:
            raise ValueError("Invalid acquisition budget")
        self.fetcher = fetcher or FullTextFetcher()
        self.format_order, self.max_attempts = tuple(format_order), max_attempts
        self.content_budget, self.content_unit_cost, self.content_reserved = content_budget_usd, content_unit_cost_usd, 0.
        self.api_key = api_key or os.environ.get("OPENALEX_API_KEY")
        self.output_dir = Path(output_dir) if output_dir else None
        self.save_raw, self.pdf_downloader = save_raw, pdf_downloader
        self.parsers = {"html": HTMLFullTextParser(), "tei_xml": TEIFullTextParser(), "pdf": PDFDocumentAdapter()}
        self.logs = []
        self.shared_cache = shared_cache
        self.metrics = metrics
        if shared_cache is not None:
            from citationclaw.core.fulltext_cache import CachedFetcher, CachedParser
            self.fetcher = CachedFetcher(self.fetcher,shared_cache,metrics,refresh=refresh_documents,materials=local_materials)
            self.fetcher.content_authorizer = self._reserve_content
            self.parsers = {kind:CachedParser(parser,shared_cache,self.fetcher,metrics,(parser_versions or {}).get(kind,"")) for kind,parser in self.parsers.items()}
        else:
            self.fetcher.metrics = metrics

    def rank(self, candidates, required_version_id=None):
        def key(c):
            verified = c.source_type == "html" and c.access_status == "available" and c.fulltext_verified
            return (0 if required_version_id and c.version_id == required_version_id else 1,
                    0 if verified else 1, self.format_order.index(c.source_type) if c.source_type in self.format_order else 99,
                    c.priority, 0 if parse_arxiv_id(c.url)[1] else 1, c.source_id)
        return sorted(candidates, key=key)

    def _reserve_content(self,candidate):
        if not candidate.requires_api_key or not self.api_key:
            raise FetchError('not_configured','OpenAlex Content requires an API key')
        if self.content_reserved+self.content_unit_cost>self.content_budget+1e-9:
            raise FetchError('cost_budget_exhausted','OpenAlex Content local cost budget not sufficient')
        self.content_reserved+=self.content_unit_cost

    async def acquire(self, identity, candidates, *, versions=(), required_version_id=None,
                      target=None, require_target_citations=False):
        attempts, best = [], None
        versions = {v.version_id: v for v in versions}
        def has_direct_target(doc):
            return bool(target and any(c.get("match_type") == "direct" and c.get("section") != "References"
                                       for c in citation_contexts(doc, target)))
        for candidate in self.rank(candidates, required_version_id):
            if len(attempts) >= self.max_attempts:
                break
            event = {"event": "acquisition_attempt", "source_id": candidate.source_id, "source_type": candidate.source_type,
                     "source_url": candidate.url, "version_id": candidate.version_id, "timestamp": now()}
            attempts.append(event)
            try:
                if identity.identity_status in {"ambiguous", "unresolved"} or candidate.identity_status in {"ambiguous", "unresolved"}:
                    raise FetchError("identity_unresolved", "Identity must be resolved before document acquisition")
                if candidate.canonical_paper_id != identity.canonical_paper_id:
                    raise FetchError("identity_mismatch", "Source belongs to another work")
                if required_version_id and candidate.version_id != required_version_id:
                    raise FetchError("version_mismatch", "Source is not the requested document version")
                if identity.versions and candidate.version_id not in identity.versions:
                    raise FetchError("version_mismatch", "Version is not registered for this work")
                if candidate.access_status in {"restricted", "unavailable"}:
                    raise FetchError(candidate.access_status, "Source was previously marked inaccessible")
                if candidate.source_type not in self.parsers:
                    raise FetchError("unsupported_source", "Landing pages are not full text")
                is_content = urlsplit(candidate.url).hostname == "content.openalex.org"
                if is_content and self.shared_cache is None:
                    if not candidate.requires_api_key or not self.api_key:
                        raise FetchError("not_configured", "OpenAlex Content requires an API key")
                    if self.content_reserved + self.content_unit_cost > self.content_budget + 1e-9:
                        raise FetchError("cost_budget_exhausted", "OpenAlex Content local cost budget not sufficient")
                    self.content_reserved += self.content_unit_cost
                    event.update(cost_reserved_usd=self.content_unit_cost, account_remaining_budget="unknown")
                if candidate.source_type == "pdf":
                    if self.pdf_downloader is None:
                        from citationclaw.core.pdf_downloader import PDFDownloader
                        self.pdf_downloader = PDFDownloader(cache_dir=self.output_dir / "pdf_cache" if self.output_dir else None)
                    fetched = await self.pdf_downloader.download_candidate(candidate, self.fetcher, api_key=self.api_key)
                else:
                    fetched = await self.fetcher.fetch(candidate, api_key=self.api_key)
                doc = self.parsers[candidate.source_type].parse(fetched.data, candidate, encoding=fetched.encoding, retrieved_at=fetched.retrieved_at)
                doc.source_url = fetched.final_url
                event.update(document_id=doc.document_id, parse_status=doc.parse_status, completeness_status=doc.completeness_status)
                if doc.parse_status not in {"ok", "partial"}:
                    raise FetchError(doc.parse_status, "Document parser did not produce usable full text")
                status, reason = validate_document(doc, identity, candidate, versions.get(candidate.version_id), fetched.final_url)
                event.update(identity_check=status, identity_reason=reason)
                if status in {"identity_mismatch", "version_mismatch", "version_uncertain"}:
                    raise FetchError(status, reason)
                if self.save_raw and self.output_dir and candidate.license and candidate.license.casefold().startswith(("cc-", "cc0", "public-domain")):
                    folder = self.output_dir / "raw_documents"
                    folder.mkdir(parents=True, exist_ok=True)
                    path = folder / (doc.document_id.split(":")[-1] + {"html": ".html", "tei_xml": ".xml", "pdf": ".pdf"}[candidate.source_type])
                    if not path.exists():
                        path.write_bytes(fetched.data)
                    doc.raw_document_path = str(path.resolve())
                elif self.save_raw:
                    doc.warnings.append("raw_not_saved_license_unknown_or_no_output_directory")
                has_target = has_direct_target(doc)
                candidate.access_status = "available"
                candidate.fulltext_verified = doc.identity_status == "matched" and doc.completeness_status == "structurally_complete"
                event.update(status="usable", target_citation_found=has_target, bytes=len(fetched.data))
                score = (doc.identity_status == "matched", has_target if require_target_citations else True,
                         doc.completeness_status == "structurally_complete")
                if best is None or score > best[0]:
                    best = (score, doc)
                if doc.identity_status == "matched" and (not require_target_citations or has_target) and doc.completeness_status == "structurally_complete":
                    break
                # Partial text, missing target or unknown identity requires another
                # deterministic candidate; a PDF can outrank incomplete HTML.
            except asyncio.CancelledError:
                event.update(status="cancelled")
                raise
            except Exception as error:
                event.update(status=getattr(error, "status", "failed"), error=error_record(error, self.api_key))
                candidate.last_error = event["error"]
                if event["status"] in {"restricted", "unavailable", "temporarily_failed"}:
                    candidate.access_status = event["status"]
            finally:
                self.logs.append(event)
                if self.shared_cache:
                    from citationclaw.core.fulltext_cache import save_source
                    save_source(self.shared_cache,candidate)
        doc = best[1] if best else None
        sufficient = bool(doc and doc.identity_status == "matched" and (not require_target_citations or has_direct_target(doc)))
        return AcquisitionResult("ok" if sufficient and doc.completeness_status == "structurally_complete" else "partial" if doc else "failed", doc, attempts)

    async def close(self):
        await self.fetcher.close()
        if self.pdf_downloader:
            await self.pdf_downloader.close()
