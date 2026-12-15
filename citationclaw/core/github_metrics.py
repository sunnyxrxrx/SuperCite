"""Bounded read-only GitHub REST lookup. Never send a paper, credential or model prompt."""
import time

import requests

from citationclaw.core.document_schema import now, stable_id
from citationclaw.core.http_utils import _detect_ca_bundle, _detect_http_proxy

SCHEMA = "public_github_repository_v1"
FIELDS = {"stars": "stargazers_count", "forks": "forks_count",
          "watchers": "subscribers_count", "open_issues_and_prs": "open_issues_count"}


def public_snapshot(repo, data, observed_at):
    if (not isinstance(data, dict) or data.get("private") is not False
            or str(data.get("full_name")).lower() != repo.lower()):
        return {"status": "repository_mismatch"}
    metrics = {key: data.get(field) for key, field in FIELDS.items()}
    if any(type(value) is not int or value < 0 for value in metrics.values()):
        return {"status": "invalid_response"}
    license_info = data.get("license")
    return dict(status="ok", observed_at=observed_at, **metrics,
                github_id=data.get("id"), language=data.get("language"),
                license=license_info.get("spdx_id") if isinstance(license_info, dict) else None,
                archived=data.get("archived"), fork=data.get("fork"), pushed_at=data.get("pushed_at"))


def lookup(rows, cache, *, live=False, budget=10, refresh=False, snapshot=None, session=None):
    if not 0 <= budget <= 100 or (live and snapshot is not None):
        raise ValueError("Use a budget between 0 and 100 and only one data source")
    saved = {}
    if snapshot is not None:
        for entry in snapshot:
            name = entry["repository"]["full_name"].lower()
            saved[name] = public_snapshot(name, entry["repository"], entry["observed_at"])
    results = {}
    calls = hits = 0
    blocked = False
    own = session is None
    if own:
        session = requests.Session()
        session.trust_env = False
        session.verify = _detect_ca_bundle() or True
        proxy = _detect_http_proxy()
        if proxy:
            session.proxies["https"] = proxy

    def request(repo, url):
        nonlocal calls, hits, blocked
        if snapshot is not None:
            return dict(saved.get(repo, {"status": "no_snapshot"}), origin="snapshot")
        key = stable_id("github", repo)
        cached = cache.get("L1", key, schema=SCHEMA, refresh=refresh)
        if cached:
            hits += 1
            return dict(cached, origin="cache")
        if not live:
            return dict(status="offline", origin="none")
        if blocked or cache.get("failure", "github_rate_limit", schema=SCHEMA):
            return dict(status="rate_limited", origin="none")
        if calls >= budget:
            return dict(status="budget_exhausted", origin="none")
        calls += 1
        try:
            response = session.get(url, headers={"Accept": "application/vnd.github+json",
                                   "User-Agent": "CitationClaw-research"}, timeout=(5, 12), allow_redirects=False)
            code, headers = response.status_code, response.headers
            exhausted = headers.get("X-RateLimit-Remaining") == "0"
            if exhausted or code == 429 or (code == 403 and "Retry-After" in headers):
                blocked = True
                retry = headers.get("Retry-After", "")
                reset = headers.get("X-RateLimit-Reset", "")
                delay = max(int(retry) if retry.isdecimal() else 60,
                            int(reset) - int(time.time()) if reset.isdecimal() else 0)
                cache.put("failure", "github_rate_limit", {"blocked": True}, schema=SCHEMA, ttl=delay)
            if code != 200:
                status = {403: "forbidden", 404: "not_found_or_private", 301: "moved"}.get(code, "http_error")
                if blocked and code in (403, 429):
                    status = "rate_limited"
                return dict(status=status, origin="live", http_status=code)
            data = public_snapshot(repo, response.json(), now())
            if data["status"] == "ok":
                cache.put("L1", key, data, schema=SCHEMA, ttl=86400)
            return dict(data, origin="live", http_status=code)
        except requests.Timeout:
            return dict(status="timeout", origin="live")
        except ValueError:
            return dict(status="invalid_response", origin="live")
        except requests.RequestException:
            return dict(status="network_error", origin="live")

    try:
        for row in rows:
            repo = row["repository"].lower()
            url = "https://api.github.com/repos/" + repo
            if repo not in results:
                results[repo] = request(repo, url)
            row["github"] = {"api_url": url, **results[repo]}
    finally:
        if own:
            session.close()
    return dict(repositories=len(results), http_requests=calls, cache_hits=hits,
                measured=sum(x["status"] == "ok" for x in results.values()))
