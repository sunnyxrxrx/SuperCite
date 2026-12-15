"""Bounded HTTP document fetching. No JS, cookies, browser or access-control bypass."""
from dataclasses import dataclass
import ipaddress
from urllib.parse import urlsplit, urljoin
import httpx
import zlib
import asyncio
from citationclaw.core.http_utils import make_async_client
from citationclaw.core.document_schema import now, safe_url


class FetchError(RuntimeError):
    def __init__(self, status, message, http_status=None):
        super().__init__(message)
        self.status, self.status_code = status, http_status


@dataclass
class FetchResult:
    data: bytes
    final_url: str
    retrieved_at: str
    encoding: str | None
    content_type: str


def check_url(url):
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise FetchError("invalid_url", "Only public HTTP(S) document URLs are supported")
    host = parts.hostname.casefold()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise FetchError("restricted", "Local/internal document hosts are not allowed")
    try:
        if not ipaddress.ip_address(host).is_global:
            raise FetchError("restricted", "Nonpublic IP document hosts are not allowed")
    except ValueError:
        pass


class FullTextFetcher:
    def __init__(self, *, timeout=20., max_bytes=20_000_000, max_redirects=3, max_requests=8, client=None, metrics=None):
        self.client = client or make_async_client(timeout=timeout)
        self.timeout, self.max_bytes, self.max_redirects, self.max_requests = timeout, max_bytes, max_redirects, max_requests
        self.requests = 0
        self.logs = []
        self.metrics = metrics

    async def fetch(self, candidate, *, api_key=None):
        try:
            return await asyncio.wait_for(self._fetch(candidate, api_key=api_key), timeout=self.timeout)
        except TimeoutError as error:
            raise FetchError("temporarily_failed", f"Document total timeout after {self.timeout} seconds") from error

    async def _fetch(self, candidate, *, api_key=None):
        url = candidate.url
        for hop in range(self.max_redirects+1):
            check_url(url)
            if self.requests >= self.max_requests:
                raise FetchError("budget_exhausted", "Document HTTP request budget exhausted")
            self.requests += 1
            authenticated = candidate.requires_api_key
            if authenticated and (urlsplit(url).hostname != "content.openalex.org" or urlsplit(url).scheme != "https"):
                raise FetchError("restricted", "Content key cannot be sent to a different host")
            if authenticated and not api_key:
                raise FetchError("not_configured", "OpenAlex Content requires a configured API key")
            params = {"api_key": api_key} if authenticated else None
            self.logs.append({"event": "document_request", "url": safe_url(url), "source_type": candidate.source_type,
                              "timestamp": now(), "authenticated": authenticated})
            if self.metrics:
                self.metrics.add({"html":"html_fetch_count","tei_xml":"xml_fetch_count","pdf":"pdf_download_count"}[candidate.source_type],url=safe_url(url))
            try:
                # Bound inactivity separately from the total deadline for large documents.
                limits = httpx.Timeout(self.timeout, read=min(60.0, self.timeout))
                async with self.client.stream("GET", url, params=params, follow_redirects=False, timeout=limits,
                    headers={"Accept": {"html": "text/html,application/xhtml+xml", "tei_xml": "application/xml,text/xml", "pdf": "application/pdf"}.get(candidate.source_type, "*/*")}) as response:
                    status = response.status_code
                    self.logs.append({"event": "document_response", "url": safe_url(url), "http_status": status,
                                      "content_type": response.headers.get("content-type"), "timestamp": now()})
                    if status in {301, 302, 303, 307, 308}:
                        if hop >= self.max_redirects or not response.headers.get("location"):
                            raise FetchError("redirect_failed", "Redirect limit reached or Location absent", status)
                        url = urljoin(url, response.headers["location"])
                        continue
                    if status != 200:
                        raise FetchError("restricted" if status in {401, 402, 403, 451} else "temporarily_failed" if status in {408, 425, 429} or status >= 500 else "unavailable", f"Document HTTP {status}", status)
                    mime = response.headers.get("content-type", "").split(";", 1)[0].strip().casefold()
                    allowed = {"html": {"text/html", "application/xhtml+xml"}, "tei_xml": {"application/xml", "text/xml", "application/tei+xml"}, "pdf": {"application/pdf", "application/octet-stream"}}
                    if mime not in allowed.get(candidate.source_type, set()):
                        raise FetchError("content_type_mismatch", "Unexpected document Content-Type: " + mime)
                    length = response.headers.get("content-length", "")
                    if length.isdecimal() and int(length) > self.max_bytes:
                        raise FetchError("too_large", "Document exceeds configured byte limit")
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if self.metrics:self.metrics.add("transferred_bytes",len(chunk),url=safe_url(url))
                        if len(data) > self.max_bytes:
                            raise FetchError("too_large", "Decoded document exceeds configured byte limit")
                    if data.startswith(b"\x1f\x8b"):
                        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
                        data = decoder.decompress(bytes(data), self.max_bytes+1)
                        if len(data) > self.max_bytes or decoder.unconsumed_tail:
                            raise FetchError("too_large", "Gzip document exceeds decoded byte limit")
                        if not decoder.eof:
                            raise FetchError("truncated_compression", "Incomplete gzip document")
                    return FetchResult(bytes(data), safe_url(url), now(), response.charset_encoding, mime)
            except httpx.RequestError as error:
                raise FetchError("temporarily_failed", type(error).__name__ + ": " + str(error)) from error
        raise FetchError("redirect_failed", "No final document response")

    async def close(self):
        await self.client.aclose()
