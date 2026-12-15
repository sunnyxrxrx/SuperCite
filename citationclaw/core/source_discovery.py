"""Metadata-only source discovery. Every URL is a candidate, never verified full text."""
from __future__ import annotations

from urllib.parse import urlsplit

from citationclaw.core.document_schema import PaperVersion, SourceCandidate, now, parse_arxiv_id, safe_url, stable_id

_VERSIONS = {"submittedVersion": "preprint", "acceptedVersion": "accepted_manuscript", "publishedVersion": "published",
             "vor": "published", "am": "accepted_manuscript", "sm": "preprint"}


class SourceDiscovery:
    def discover(self, resolution):
        identities = {p.canonical_paper_id: p for p in resolution.identities}
        versions, sources, logs = {}, {}, []

        def version(paper_id, provider, key, kind="unknown", label=None, evidence=None, external=None):
            vid = stable_id("version", paper_id, key, kind, label)
            value = versions.setdefault(vid, PaperVersion(vid, paper_id, kind, provider, label, external or {}))
            if evidence and evidence not in value.version_evidence:
                value.version_evidence.append(evidence)
            return vid

        def add(paper_id, provider, url, source_type, vid, method, proof, license=None, priority=50, requires_key=False):
            clean = safe_url(url)
            if not clean:
                return
            sid = stable_id("source", paper_id, vid, provider, clean, source_type)
            candidate = sources.setdefault(sid, SourceCandidate(sid, paper_id, vid, provider, clean, source_type,
                license=license, identity_status=identities[paper_id].identity_status, discovery_method=method,
                priority=priority, requires_api_key=requires_key))
            if proof not in candidate.discovery_evidence:
                candidate.discovery_evidence.append(proof)

        def arxiv(paper_id, value, record):
            base, revision = parse_arxiv_id(value)
            if not base:
                return
            exact = base + (f"v{revision}" if revision else "")
            proof = {"record_id": record.record_id, "field": "arxiv_identifier_or_official_location", "value": exact}
            vid = version(paper_id, "arxiv", "arxiv:" + exact, "revised" if revision and revision > 1 else "preprint",
                          f"v{revision}" if revision else None, proof, {"arxiv": base, "arxiv_version": revision})
            for path, kind, rank in (("abs", "landing_page", 35), ("pdf", "pdf", 20), ("html", "html", 15)):
                add(paper_id, "arxiv", f"https://arxiv.org/{path}/{exact}", kind, vid,
                    "constructed_official_pattern_unverified", proof, priority=rank)

        for record in resolution.records:
            paper_id = resolution.record_to_paper[record.record_id]
            raw, provider = record.raw, record.provider
            start = len(sources)
            proof = lambda field: {"record_id": record.record_id, "field": field}
            generic = None
            def unknown_version():
                return version(paper_id, provider, f"record:{record.record_id}", evidence=proof("record_version_unspecified"))
            if provider == "openalex":
                locations = [(f"locations[{i}]", loc) for i, loc in enumerate(raw.get("locations") or [])]
                locations += [(key, raw.get(key)) for key in ("best_oa_location", "primary_location")]
                for field, location in locations:
                    if not isinstance(location, dict):
                        continue
                    landing, pdf = location.get("landing_page_url"), location.get("pdf_url")
                    loc_key = location.get("id") or safe_url(landing) or safe_url(pdf)
                    if not loc_key:
                        continue
                    label = location.get("version")
                    vid = version(paper_id, provider, "oa-location:" + loc_key, _VERSIONS.get(label, "unknown"), label,
                                  {**proof(field), "version": label, "advertised_is_oa": location.get("is_oa")})
                    add(paper_id, provider, landing, "landing_page", vid, field + ".landing_page_url", proof(field), location.get("license"), 40)
                    add(paper_id, provider, pdf, "pdf", vid, field + ".pdf_url", proof(field), location.get("license"), 20)
                    arxiv(paper_id, landing, record)
                    arxiv(paper_id, pdf, record)
                content, flags = raw.get("content_urls") or {}, raw.get("has_content") or {}
                for key, kind in (("pdf", "pdf"), ("grobid_xml", "tei_xml")):
                    url = content.get(key)
                    if flags.get(key) is True and safe_url(url) and urlsplit(url).hostname == "content.openalex.org":
                        vid = version(paper_id, provider, "oa-content:" + str(raw.get("id") or record.record_id) + ":" + key, evidence=proof("content_version_unspecified"))
                        add(paper_id, provider, url, kind, vid, "content_urls." + key,
                            {**proof("content_urls." + key), "has_content": True}, priority=10, requires_key=True)
                    elif url:
                        logs.append({"record_id": record.record_id, "provider": provider, "event": "content_candidate_rejected",
                                     "field": key, "reason": "has_content_not_true_or_invalid_content_host", "timestamp": now()})
            elif provider == "semantic_scholar":
                pdf = raw.get("openAccessPdf") or raw.get("open_access_pdf") or {}
                if pdf.get("url"):
                    vid = unknown_version()
                    add(paper_id, provider, pdf["url"], "pdf", vid, "openAccessPdf.url", proof("openAccessPdf"), pdf.get("license"), 25)
            elif provider == "crossref":
                kind = "preprint" if raw.get("type") == "posted-content" else "published" if raw.get("type") in {"journal-article", "proceedings-article"} else "unknown"
                for i, link in enumerate(raw.get("link") or []):
                    label = link.get("content-version")
                    vid = version(paper_id, provider, "crossref:" + str(raw.get("DOI")) + ":" + str(label),
                                  _VERSIONS.get(label, kind), label, proof(f"link[{i}].content-version"))
                    mime = link.get("content-type")
                    source_type = {"application/pdf": "pdf", "text/html": "html", "application/tei+xml": "tei_xml"}.get(mime, "unknown")
                    add(paper_id, provider, link.get("URL"), source_type, vid, f"link[{i}].URL",
                        {**proof(f"link[{i}]"), "intended_application": link.get("intended-application"), "access_not_granted_by_metadata": True}, priority=45)
                url = (raw.get("resource") or {}).get("primary", {}).get("URL") or raw.get("URL")
                vid = version(paper_id, provider, "crossref-metadata:" + str(raw.get("DOI")), kind, evidence=proof("type"))
                add(paper_id, provider, url, "landing_page", vid, "resource.primary.URL_or_URL", proof("resource_or_URL"), priority=50)
            elif provider == "unpaywall":
                locations = [(f"oa_locations[{i}]", loc) for i, loc in enumerate(raw.get("oa_locations") or [])]
                locations.append(("best_oa_location", raw.get("best_oa_location")))
                for field, loc in locations:
                    if not isinstance(loc, dict):
                        continue
                    label = loc.get("version")
                    key = safe_url(loc.get("url_for_landing_page")) or safe_url(loc.get("url_for_pdf"))
                    if key:
                        vid = version(paper_id, provider, "unpaywall:" + key, _VERSIONS.get(label, "unknown"), label, proof(field))
                        add(paper_id, provider, loc.get("url_for_pdf"), "pdf", vid, field + ".url_for_pdf", proof(field), loc.get("license"), 25)
                        add(paper_id, provider, loc.get("url_for_landing_page"), "landing_page", vid, field + ".url_for_landing_page", proof(field), loc.get("license"), 45)
            # Explicit arXiv IDs remain useful even without OA full-text URLs.
            ext = raw.get("externalIds") or raw.get("_external_ids") or raw.get("external_ids") or {}
            value = raw.get("arxiv_version_id") or raw.get("arxiv_id") or ext.get("ArXiv") or (raw.get("ids") or {}).get("arxiv") or (raw.get("id") if provider == "arxiv" else None)
            arxiv(paper_id, value, record)
            # Existing downloader inputs are candidates only. A DOI fallback URL
            # in the legacy S2 parser is a landing page, not a verified PDF.
            for field in ("pdf_url", "oa_pdf_url", "gs_pdf_link", "paper_link"):
                url = safe_url(raw.get(field))
                if url:
                    vid = unknown_version()
                    path = urlsplit(url).path.casefold()
                    kind = "landing_page" if urlsplit(url).hostname in {"doi.org", "dx.doi.org"} or field == "paper_link" else "pdf" if field != "paper_link" else "unknown"
                    add(paper_id, provider, url, kind, vid, "legacy_downloader_field:" + field, proof(field), priority=55)
            logs.append({"record_id": record.record_id, "canonical_paper_id": paper_id, "provider": provider,
                         "event": "metadata_discovery", "new_candidates": len(sources) - start,
                         "availability_verified": False, "timestamp": now()})
        for value in versions.values():
            identities[value.canonical_paper_id].versions.append(value.version_id)
        for identity in identities.values():
            identity.versions = sorted(set(identity.versions))
        return sorted(versions.values(), key=lambda v: v.version_id), sorted(sources.values(), key=lambda s: (s.priority, s.source_id)), logs
