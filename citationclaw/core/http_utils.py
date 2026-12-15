"""Shared HTTP client factory with proxy auto-detection.

Detects system HTTP proxy and configures httpx accordingly.
SOCKS5 proxies (common in China) are skipped since httpx doesn't
support them natively; only HTTP/HTTPS proxies are used.
"""
import os
import httpx
from typing import Optional
from urllib.parse import urlsplit


def deepseek_request_options(
    base_url: str, model: str, *, web_search: bool = False
) -> dict:
    """Apply DeepSeek transport options without changing other providers."""
    endpoint = urlsplit(base_url or "")
    if endpoint.scheme != "https" or endpoint.hostname != "api.deepseek.com":
        return {}
    if not (model or "").startswith("deepseek"):
        return {}

    body = {"thinking": {"type": "disabled"}}
    if web_search and model == "deepseek-flash":
        body["tools"] = [{"type": "deepseek_web_search"}]
    return {"extra_body": body}


def _detect_http_proxy() -> Optional[str]:
    """Detect HTTP proxy from environment, skip SOCKS proxies."""
    for var in ["HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"]:
        proxy = os.environ.get(var, "")
        if proxy and proxy.startswith("http"):
            return proxy
    return None


def _detect_ca_bundle() -> Optional[str]:
    """Return custom CA bundle path if set via any of the common env vars."""
    for var in ["CA_BUNDLE_PATH", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"]:
        val = os.environ.get(var, "").strip().strip('"').strip("'")
        if val and os.path.exists(val):
            return val
    return None


def make_async_client(timeout: float = 30.0, use_proxy: bool = True) -> httpx.AsyncClient:
    """Create an httpx AsyncClient with auto-detected proxy and CA bundle.

    Uses HTTP proxy if available, otherwise direct connection.
    Set use_proxy=False to force direct connection (e.g., for APIs
    that are directly reachable but fail through proxy).
    Respects CA_BUNDLE_PATH / SSL_CERT_FILE for corporate TLS interception.
    """
    proxy = _detect_http_proxy() if use_proxy else None
    ca_bundle = _detect_ca_bundle()
    client = httpx.AsyncClient(
        trust_env=False,  # Proxy and CA configuration were explicitly resolved above.
        proxy=proxy,
        timeout=timeout,
        verify=ca_bundle if ca_bundle else True,
        headers={"User-Agent": "CitationClaw/2.0 (academic research tool)"},
    )
    from citationclaw.core.resource_metrics import ACTIVE_METRICS
    metrics=ACTIVE_METRICS.get()
    client._citationclaw_metadata_metrics = metrics
    if metrics:
        async def observe(request):
            if request.url.host in {'api.openalex.org','api.semanticscholar.org','export.arxiv.org','api.crossref.org','api.unpaywall.org'}:
                metrics.add('metadata_api_requests')
        client.event_hooks.setdefault('request',[]).append(observe)
    return client
