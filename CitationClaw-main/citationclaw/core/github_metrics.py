"""Read-only GitHub lookups. Send only repository names, IDs and optional public paper identifiers."""
import re
import time

from citationclaw.core.community_links import repository
from citationclaw.core.community_verification import (
    add_candidates, candidates, name_matches, paper_keys, readme_data, search_url, title_match, title_search_url, acronym_matches,
)

import requests

from citationclaw.core.document_schema import now, stable_id
from citationclaw.core.http_utils import _detect_ca_bundle, _detect_http_proxy

SCHEMA = "public_github_repository_v1"
FIELDS = {"stars": "stargazers_count", "forks": "forks_count",
          "watchers": "subscribers_count", "open_issues_and_prs": "open_issues_count"}


def canonical_name(name):
    if not isinstance(name, str) or repository("https://github.com/" + name) != name:
        return None
    return name


def public_snapshot(repo, data, observed_at):
    if (not isinstance(data, dict) or data.get("private") is not False
            or not canonical_name(data.get("full_name")) or data["full_name"].lower() != repo.lower()):
        return {"status": "repository_mismatch"}
    metrics = {key: data.get(field) for key, field in FIELDS.items()}
    if any(type(value) is not int or value < 0 for value in metrics.values()):
        return {"status": "invalid_response"}
    if data.get("id") is not None and (type(data["id"]) is not int or data["id"] <= 0):
        return {"status": "invalid_response"}
    license_info = data.get("license")
    return dict(status="ok", observed_at=observed_at, **metrics,
                description=str(data.get("description") or "")[:1000],
                canonical_repository=data["full_name"], github_id=data.get("id"), language=data.get("language"),
                license=license_info.get("spdx_id") if isinstance(license_info, dict) else None,
                archived=data.get("archived"), fork=data.get("fork"), pushed_at=data.get("pushed_at"))


def lookup(rows, cache, *, live=False, budget=10, refresh=False, snapshot=None, session=None, paper=None, papers=(), verify_projects=False):
    if not 0 <= budget <= 100 or (live and snapshot is not None):
        raise ValueError("Use a budget between 0 and 100 and only one data source")
    expand = bool(papers)
    targets = {p["canonical_paper_id"]: p for p in ([paper] if paper else papers)}
    searches = []
    verify_projects = verify_projects or bool(targets)
    saved = {}
    readmes = {}
    search = None
    by_kind = {"metadata": 0, "readme": 0, "search": 0}
    if snapshot is not None:
        for entry in snapshot:
            name = entry["repository"]["full_name"].lower()
            if name in saved:
                raise ValueError("Duplicate repository or alias in snapshot")
            saved[name] = public_snapshot(name, entry["repository"], entry["observed_at"])
            if isinstance(entry.get("readme_excerpt"), str) and entry["readme_excerpt"].strip():
                readmes[name] = dict(status="ok", origin="snapshot", text=entry["readme_excerpt"][:524288],
                                     observed_at=entry.get("readme_observed_at", entry["observed_at"]))
            for alias in entry.get("previous_names", []):
                old = canonical_name(alias["name"])
                ident = entry["repository"].get("id")
                if (not old or type(ident) is not int or ident <= 0 or saved[name]["status"] != "ok"
                        or alias["source"] not in ("https://github.com/" + old, "https://api.github.com/repos/" + old)
                        or old.lower() in saved):
                    raise ValueError("Invalid or ambiguous repository alias in snapshot")
                saved[old.lower()] = dict(saved[name], moved_from=old, migration_source=alias["source"])
    results = {}
    calls = hits = 0
    blocked = set()
    own = session is None
    if own:
        session = requests.Session()
        session.trust_env = False
        session.verify = _detect_ca_bundle() or True
        proxy = _detect_http_proxy()
        if proxy:
            session.proxies["https"] = proxy

    def request(repo, url, expected_id=None, kind="metadata"):
        nonlocal calls, hits
        if snapshot is not None:
            if kind == "readme":
                return dict(status="no_snapshot", origin="snapshot")
            return dict(saved.get(repo, {"status": "no_snapshot"}), origin="snapshot")
        key = stable_id("github", repo) if kind == "metadata" else stable_id("github", kind, url)
        cached = None if expected_id is not None else cache.get("L1", key, schema=SCHEMA, refresh=refresh)
        if cached and not (verify_projects and kind == "metadata" and "description" not in cached and live):
            hits += 1
            return dict(cached, origin="cache")
        if not live:
            return dict(status="offline", origin="none")
        limit = "github_search_limit" if kind == "search" else "github_rate_limit"
        if limit in blocked or cache.get("failure", limit, schema=SCHEMA):
            return dict(status="rate_limited", origin="none")
        if calls >= budget:
            return dict(status="budget_exhausted", origin="none")
        calls += 1
        by_kind[kind] += 1
        try:
            response = session.get(url, headers={"Accept": "application/vnd.github+json",
                                   "User-Agent": "CitationClaw-research"}, timeout=(5, 12), allow_redirects=False)
            code, headers = response.status_code, response.headers
            exhausted = headers.get("X-RateLimit-Remaining") == "0"
            if exhausted or code == 429 or (code == 403 and "Retry-After" in headers):
                blocked.add(limit)
                retry = headers.get("Retry-After", "")
                reset = headers.get("X-RateLimit-Reset", "")
                delay = max(int(retry) if retry.isdecimal() else 60,
                            int(reset) - int(time.time()) if reset.isdecimal() else 0)
                cache.put("failure", limit, {"blocked": True}, schema=SCHEMA, ttl=delay)
            if code == 301 and expected_id is None and kind == "metadata":
                # Never follow arbitrary URLs. GitHub transfers point to a stable numeric ID.
                match = re.fullmatch(r"https://api[.]github[.]com/repositories/([1-9][0-9]{0,19})",
                                     headers.get("Location", ""))
                if match:
                    ident = int(match[1])
                    target = f"https://api.github.com/repositories/{ident}"
                    resolved = request(repo, target, expected_id=ident)
                    if resolved["status"] == "ok":
                        resolved = dict(resolved, moved_from=repo, migration_source=url,
                                        resolved_api_url=target)
                        cache.put("L1", key, resolved, schema=SCHEMA, ttl=86400)
                    return resolved
            if code != 200:
                status = {403: "forbidden", 404: "not_found_or_private", 301: "moved"}.get(code, "http_error")
                if limit in blocked and code in (403, 429):
                    status = "rate_limited"
                return dict(status=status, origin="live", http_status=code)
            body = response.json()
            if kind != "metadata":
                if kind == "search":
                    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
                        raise ValueError("Invalid search response")
                    values = {"items": [{k: item.get(k) for k in ("full_name", "description", "fork", "private")}
                                        for item in body["items"][:10] if isinstance(item, dict)]}
                else:
                    values = readme_data(body)
                result = dict(status="ok", observed_at=now(), **values)
                cache.put("L1", key, result, schema=SCHEMA, ttl=86400)
                return dict(result, origin="live")
            if expected_id is not None:
                if (not isinstance(body, dict) or type(body.get("id")) is not int
                        or body["id"] != expected_id or not canonical_name(body.get("full_name"))):
                    return dict(status="repository_mismatch", origin="live", http_status=code)
                repo = body["full_name"].lower()
                key = stable_id("github", repo)
            data = public_snapshot(repo, body, now())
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
        for paper in targets.values():
            url = search_url(paper)
            if paper_keys(paper).get("ambiguous"):
                pool, search = [], dict(status="identity_unresolved", origin="none")
            elif not url:
                pool, search = [], dict(status="missing_identifier", origin="none")
            elif snapshot is not None:
                pool = [entry["repository"] for entry in snapshot]
                search = dict(status="ok", origin="snapshot")
            else:
                search = request("", url, kind="search")
                pool = search.pop("items", [])
            names = list(candidates(paper, pool))
            search["strategy"]="identifier" if snapshot is None else "snapshot"
            search["candidates"] = names
            search["paper_id"] = paper["canonical_paper_id"]
            searches.append(search)
            add_candidates(rows, paper, names, search["origin"], url if search["origin"] != "snapshot" else None)
        if expand and live and snapshot is None:
            # First try all identifiers. Leave room to read the shortlisted repositories.
            for current in searches:
                if current["candidates"] or current["status"] not in ("ok","missing_identifier"):
                    continue
                target=targets[current["paper_id"]]
                url=title_search_url(target)
                if not url or calls+2*len({r["repository"].lower() for r in rows if r["relation"]!="mentioned"})+3>budget:
                    continue
                extra=request("",url,kind="search")
                names=list(candidates(target,extra.pop("items",[])))
                current["title_search"]=dict(extra,url=url)
                if names or current["status"]=="missing_identifier":
                    current.update(strategy="title",origin=extra["origin"],status=extra["status"],candidates=names)
                    add_candidates(rows,target,names,extra["origin"],url)
        if verify_projects:
            rows.sort(key=lambda r: (r["paper_id"] not in targets,
                                    r["relation"] == "mentioned" and not name_matches(r["title"], r["repository"])))
        for row in rows:
            repo = row["repository"].lower()
            url = "https://api.github.com/repos/" + repo
            if repo not in results:
                results[repo] = request(repo, url)
            g = row["github"] = {"api_url": url, **results[repo]}
            if verify_projects:
                name = g.get("canonical_repository", repo).lower()
                row["_keys"] = paper_keys(targets.get(row["paper_id"], row))
                selected = (row["relation"] != "mentioned" or name_matches(row["title"], name)
                            or acronym_matches(row["title"],name) or title_match(g.get("description") or "", row["title"]))
                if row["_keys"].get("ambiguous"):
                    row["_readme"] = {"status": "identity_unresolved"}
                elif not selected:
                    row["_readme"] = {"status": "not_selected"}
                elif g["status"] != "ok":
                    row["_readme"] = {"status": g["status"]}
                else:
                    if name not in readmes:
                        readmes[name] = request(name, f"https://api.github.com/repos/{name}/readme", kind="readme")
                    row["_readme"] = readmes[name]
    finally:
        if own:
            session.close()
    distinct = {v.get("github_id") or name: v["status"] for name, v in results.items()}
    return dict(requests_by_kind=by_kind, project_search=search if len(searches) == 1 else None, project_searches=searches, requested_names=len(results), http_requests=calls, cache_hits=hits,
                resolved_moves=sum(bool(x.get("moved_from")) for x in results.values()),
                repositories=len(distinct), measured=sum(s == "ok" for s in distinct.values()))
