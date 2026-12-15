"""Bounded metadata enrichment using the existing OA/S2/arXiv clients.

No candidate full-text URL is fetched here. Crossref/Unpaywall are optional
DOI-only supplements, with conservative request pacing and no invented email.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import json
import os
import re
from urllib.parse import quote

from citationclaw.core.document_schema import now, normalize_doi, normalize_openalex, parse_arxiv_id, sanitize_metadata, stable_id
from citationclaw.core.evidence_audit import error_record
from citationclaw.core.http_utils import make_async_client
from citationclaw.core.openalex_client import OpenAlexClient
from citationclaw.core.s2_client import S2Client
from citationclaw.core.arxiv_client import ArxivClient
from citationclaw.core.paper_resolver import normalize_record, match_records


class MetadataAPIError(RuntimeError):
    def __init__(self, provider, status_code, message):
        super().__init__(message)
        self.provider, self.status_code = provider, status_code


class DOIMetadataClient:
    def __init__(self, provider, email=None):
        if provider not in {"crossref", "unpaywall"}:
            raise ValueError("Unsupported DOI metadata provider")
        self.provider, self.email = provider, email
        self._client = make_async_client(timeout=15)
        self._lock = asyncio.Lock()
        self._last_request = 0.

    async def get(self, doi):
        doi = normalize_doi(doi)
        if not doi:
            raise ValueError("A valid DOI is required")
        if self.provider == "unpaywall" and not self.email:
            raise ValueError("Unpaywall requires a real contact email; configure UNPAYWALL_EMAIL")
        params = {}
        if self.provider == "crossref":
            url = "https://api.crossref.org/works/" + quote(doi, safe="/")
            if self.email:
                params["mailto"] = self.email
        else:
            url = "https://api.unpaywall.org/v2/" + quote(doi, safe="/")
            params["email"] = self.email
        async with self._lock:
            clock = asyncio.get_running_loop().time
            delay = self._last_request + 1.0 - clock()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request = clock()
            response = await self._client.get(url, params=params)
        if response.status_code != 200:
            raise MetadataAPIError(self.provider, response.status_code, f"{self.provider} metadata HTTP {response.status_code}")
        body = response.json()
        record = body.get("message") if self.provider == "crossref" else body
        if not isinstance(record, dict) or normalize_doi(record.get("DOI") or record.get("doi")) != doi:
            raise ValueError(f"{self.provider} returned a different DOI or invalid record")
        return record

    async def close(self):
        await self._client.aclose()


class MetadataGateway:
    def __init__(self, *, config=None, output_dir=None, timeout=15., request_budget=16, metrics=None):
        self.config = config
        self.output_dir = Path(output_dir) if output_dir else None
        self.timeout, self.request_budget = timeout, request_budget
        self.requests = 0
        self.metrics = metrics
        self.http_requests = 0
        self.clients, self.logs = {}, []
        self.secrets = [v for v in (
            getattr(config, "openalex_api_key", ""), getattr(config, "s2_api_key", ""),
            os.environ.get("OPENALEX_API_KEY"), os.environ.get("S2_API_KEY"),
            os.environ.get("UNPAYWALL_EMAIL"), os.environ.get("CROSSREF_MAILTO"),
        ) if v]

    def _redact(self, text):
        for secret in self.secrets:
            text = text.replace(secret, "[REDACTED]")
        return text

    def client(self, provider):
        if provider not in self.clients:
            if provider == "openalex":
                client = OpenAlexClient(api_key=getattr(self.config, "openalex_api_key", None))
            elif provider == "semantic_scholar":
                client = S2Client(api_key=getattr(self.config, "s2_api_key", None) or os.environ.get("S2_API_KEY"))
            elif provider == "arxiv":
                client = ArxivClient()
            else:
                email = os.environ.get("UNPAYWALL_EMAIL" if provider == "unpaywall" else "CROSSREF_MAILTO")
                client = DOIMetadataClient(provider, email)
            # Actual HTTP attempt logs include client retries, not only wrapper calls.
            client._client.event_hooks.setdefault("response", []).append(self._response_hook(provider))
            # Enforce the budget before the shared factory observer counts a request.
            observed = getattr(client._client, '_citationclaw_metadata_metrics', None)
            client._client.event_hooks.setdefault("request", []).insert(0, self._request_hook(provider, observed))
            self.clients[provider] = client
        return self.clients[provider]

    def _request_hook(self, provider, observed=None):
        async def before_request(request):
            if self.http_requests >= self.request_budget:
                self.logs.append({"event": "budget_exhausted", "provider": provider, "timestamp": now()})
                raise RuntimeError("HTTP metadata request budget exhausted")
            self.http_requests += 1
            if self.metrics:
                if observed is not self.metrics:
                    self.metrics.add("metadata_api_requests")
                self.metrics.add("source_discovery_requests")
            self.logs.append({"event": "http_metadata_request", "provider": provider,
                              "request_url": sanitize_metadata(str(request.url)), "timestamp": now()})
        return before_request

    def _response_hook(self, provider):
        async def record_response(response):
            await response.aread()
            try:
                payload = sanitize_metadata(response.json())
            except ValueError:
                payload = response.text  # arXiv Atom metadata; never a paper body.
            event = {"event": "http_metadata_response", "provider": provider, "timestamp": now(),
                     "request_url": sanitize_metadata(str(response.request.url)),
                     "http_status": response.status_code,
                     "retry_after": response.headers.get("retry-after"), "redacted": True, "body": payload}
            raw_ref = self._save_raw(event)
            self.logs.append({k: v for k, v in event.items() if k != "body"} | {"raw_metadata_ref": raw_ref})
        return record_response

    def _save_raw(self, event):
        if not self.output_dir:
            return None
        folder = self.output_dir / "raw_metadata"
        folder.mkdir(exist_ok=True)
        path = folder / f"{len(list(folder.glob('*.json'))) + 1:04d}.json"
        with path.open("x", encoding="utf-8") as stream:
            stream.write(self._redact(json.dumps(sanitize_metadata(event), ensure_ascii=False, indent=2)))
        return path.relative_to(self.output_dir).as_posix()

    async def call(self, provider, operation, **params):
        if self.requests >= self.request_budget:
            self.logs.append({"event": "budget_exhausted", "provider": provider, "timestamp": now()})
            return []
        self.requests += 1
        try:
            client = self.client(provider)
            result = await asyncio.wait_for(getattr(client, operation)(**params), timeout=self.timeout)
            self.logs.append({"event": "metadata_call", "provider": provider, "operation": operation,
                              "params": sanitize_metadata(params), "status": "ok", "timestamp": now()})
            return result if isinstance(result, list) else [result]
        except Exception as error:
            details = error_record(error, *self.secrets)
            if isinstance(error, TimeoutError):
                details["timeout_seconds"] = self.timeout
            self.logs.append({"event": "metadata_call", "provider": provider, "operation": operation,
                "params": sanitize_metadata(params), "status": "failed", "error": details,
                "failure_status": "restricted" if details.get("http_status") in {401, 403} else
                                  "unavailable" if details.get("http_status") in {404, 410} else "temporarily_failed",
                "reason": getattr(error, "reason", None), "timestamp": now()})
            return []

    async def collect(self, seeds, supplements=()):
        records = []
        for seed in seeds:
            if "query" not in seed:
                records.append(seed)
                continue
            query = str(seed["query"])
            if normalize_openalex(query) or normalize_doi(query):
                candidates = await self.call("openalex", "get_discovery_work", identifier=query)
            else:
                candidates = await self.call("openalex", "search_discovery_works", title=query, limit=5)
            # A title query is not enough to select one work. Retain candidates and
            # record query-to-candidate ties; no first-result auto acceptance.
            query_id = seed.get("record_id") or stable_id("query", seed)
            for raw in candidates:
                records.append({"provider": "openalex", "record": raw, "query_id": query_id})
            title = seed.get("title") or (query if not normalize_openalex(query) and not normalize_doi(query) else "")
            expected = {"provider": "query", "record_id": query_id,
                        "record": {"title": title, "authors": seed.get("authors", []), "year": seed.get("year"), "doi": normalize_doi(query), "openalex_id": normalize_openalex(query)}}
            records.append(expected)
            self.logs.append({"event": "query_candidates", "query_id": query_id, "candidate_count": len(candidates),
                              "decision": "needs_identity_evidence" if title else "explicit_identifier", "timestamp": now()})
        # Metadata already supplied by OpenAlex is the baseline; supplements are
        # opt-in so complete location lists do not cause redundant API calls.
        attempted = set()
        for seed in list(records):
            record = normalize_record(seed)
            for provider in supplements:
                doi = next(iter(record.ids.get("doi", ())), None)
                aid = next(iter(record.ids.get("arxiv", ())), None)
                sid = next(iter(record.ids.get("semantic_scholar", ())), None)
                key = (provider, doi or aid or sid or record.record_id)
                if key in attempted:
                    continue
                attempted.add(key)
                if provider in {"crossref", "unpaywall"}:
                    if not doi or provider == "unpaywall" and not os.environ.get("UNPAYWALL_EMAIL"):
                        self.logs.append({"event": "supplement_skipped", "provider": provider, "reason": "doi_or_required_email_missing", "timestamp": now()})
                        continue
                    found = await self.call(provider, "get", doi=doi)
                elif provider == "semantic_scholar":
                    identifier = sid or ("DOI:" + doi if doi else "ARXIV:" + aid if aid else None)
                    if not identifier:
                        self.logs.append({"event": "supplement_skipped", "provider": provider, "reason": "explicit_identifier_missing", "timestamp": now()})
                        continue
                    found = await self.call(provider, "get_discovery_paper", identifier=identifier)
                elif provider == "arxiv":
                    if aid:
                        raw = record.raw
                        full_id = raw.get("arxiv_version_id") or aid
                        found = await self.call(provider, "discovery_records", arxiv_id=full_id)
                    elif record.title and len(record.authors) >= 2:
                        found = await self.call(provider, "discovery_records", title=record.title)
                    else:
                        self.logs.append({"event": "supplement_skipped", "provider": provider, "reason": "no_arxiv_id_or_sufficient_authors", "timestamp": now()})
                        continue
                else:
                    raise ValueError("Unknown supplement provider")
                for raw in found:
                    wrapper = {"provider": provider, "record": raw, "supplement_for_record_id": record.record_id}
                    proof = match_records(record, normalize_record(wrapper))
                    # Keep rejected candidates as audit records, not as aliases of
                    # the seed. The resolver independently decides any association.
                    wrapper["candidate_match_evidence"] = proof
                    records.append(wrapper)
        return records

    async def close(self):
        for client in self.clients.values():
            await client.close()
