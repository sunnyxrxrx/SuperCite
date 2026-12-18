"""Read-only, budgeted project activity and downstream evidence. Never execute remote code."""

from collections import Counter
from datetime import date, timedelta
import json
import re
import time
from urllib.parse import urlencode, urlsplit

import requests

from citationclaw.core.document_schema import now, stable_id
from citationclaw.core.github_metrics import canonical_name
from citationclaw.core.space_usage import inspect_code, python_paths

BASE = "SWivid/F5-TTS"
GITHUB = "https://api.github.com"
HUB = "https://huggingface.co"
RELATIONS = {"adapter", "finetune", "quantized", "merge"}


def count(value):
    return value if type(value) is int and value >= 0 else None


def valid_repo(value):
    return isinstance(value, str) and re.fullmatch(r"[\w-][\w.-]{0,95}/[\w-][\w.-]{0,95}", value, re.ASCII)


class Reader:
    def __init__(self, session, budget):
        if not 0 <= budget <= 100:
            raise ValueError("activity budget must be 0..100")
        self.session, self.budget = session, budget
        self.calls = 0
        self.log = []
        self.blocked = set()

    def get(self, url, *, code=False):
        host = urlsplit(url).netloc
        if host not in {"api.github.com", "huggingface.co"} or not url.startswith("https://"):
            raise ValueError("Unexpected endpoint")
        bucket = host
        if host == "api.github.com":
            bucket = "search" if urlsplit(url).path.startswith("/search/") else "core"
        item = dict(url=url, observed_at=now(), bucket=bucket)
        self.log.append(item)
        if self.calls >= self.budget or host in self.blocked or bucket in self.blocked:
            item["status"] = "blocked" if host in self.blocked or bucket in self.blocked else "budget_exhausted"
            return None
        self.calls += 1
        try:
            with self.session.get(
                url,
                timeout=(4, 10),
                allow_redirects=False,
                stream=True,
                headers={"User-Agent": "CitationClaw-research"},
            ) as response:
                http = response.status_code
                item["http_status"] = http
                for key in ("X-RateLimit-Resource", "X-RateLimit-Remaining", "X-RateLimit-Reset", "Retry-After"):
                    if key in response.headers:
                        item[key.lower()] = response.headers[key]
                if response.headers.get("X-RateLimit-Remaining")=="0":
                    self.blocked.add(bucket)
                    if http in (403,429):
                        item["status"]="rate_limited"
                        return None
                elif http==429 or (http==403 and "Retry-After" in response.headers):
                    self.blocked.add(host)
                if http != 200:
                    item["status"] = {202: "pending", 204: "no_data", 429: "rate_limited"}.get(
                        http, f"http_{http}"
                    )
                    return None
                buf = bytearray()
                for chunk in response.iter_content(65536):
                    buf.extend(chunk)
                    if len(buf) > (512 * 1024 if code else 4 * 1024 * 1024):
                        item["status"] = "oversized"
                        return None
                value = buf.decode("utf-8-sig") if code else json.loads(buf)
                item["status"] = "ok"
                return value
        except (requests.RequestException, ValueError, RecursionError) as exc:
            item["status"] = type(exc).__name__
            if isinstance(exc, requests.ConnectionError):
                self.blocked.add(host)
            return None


def check_weeks(reader, data):
    url = GITHUB + "/repos/" + data["repository"]
    weeks = reader.get(url + "/stats/commit_activity")
    if (
        isinstance(weeks, list)
        and len(weeks) == 52
        and all(
            isinstance(w, dict) and count(w.get("total")) is not None and count(w.get("week")) is not None
            for w in weeks
        )
        and len({w["week"] for w in weeks}) == 52
    ):
        data["weeks"] = [dict(week=w["week"], total=w["total"]) for w in weeks]
        data["commits_52w"] = sum(w["total"] for w in weeks)
    elif reader.log[-1]["status"] == "ok":
        reader.log[-1]["status"] = "incomplete_weeks"


def activity(reader, repo, today, *, previous=None):
    if not canonical_name(repo):
        raise ValueError("Invalid GitHub name")
    url = GITHUB + "/repos/" + repo
    data = dict(repository=repo, commits_52w=None, contributors=None, weeks=[])
    if previous is not None:
        if previous["repository"] != repo or previous["issue_end"] != today.isoformat():
            raise ValueError("Activity must be retried for the same repository and date")
        data.update(previous)
    if data["commits_52w"] is None:
        check_weeks(reader, data)
    members = set()
    for page in range(1, 4) if data["contributors"] is None or data.get("lower_bound") else ():
        people = reader.get(f"{url}/contributors?per_page=100&page={page}")
        if not isinstance(people, list) or not all(
            isinstance(p, dict) and count(p.get("id")) for p in people
        ):
            if reader.log[-1]["status"] == "ok":
                reader.log[-1]["status"] = "invalid_contributors"
            break
        members.update(p["id"] for p in people)
        data.update(contributors=len(members), lower_bound=len(people) == 100)
        if len(people) < 100:
            break
    start = today - timedelta(days=29)
    data["issue_start"], data["issue_end"] = start.isoformat(), today.isoformat()
    for field in ("created", "closed"):
        if data.get(field+"_30d") is not None:
            continue
        query = f"repo:{repo} is:issue {field}:{start}..{today}"
        issues = reader.get(GITHUB + "/search/issues?" + urlencode(dict(q=query, per_page=1)))
        data[field + "_30d"] = (
            count(issues.get("total_count"))
            if isinstance(issues, dict) and issues.get("incomplete_results") is False
            else None
        )
        if data[field + "_30d"] is None and reader.log[-1]["status"] == "ok":
            reader.log[-1]["status"] = "incomplete_search"
    return data


def derivatives(items):
    """Require explicit Hub ancestry. A title match alone cannot establish a derivative."""
    seen = set()
    for item in items:
        if not isinstance(item, dict) or item.get("private"):
            continue
        name = item.get("id")
        if not valid_repo(name) or name.lower() in seen or name.lower() == BASE.lower():
            continue
        card = item.get("cardData") or {}
        if not isinstance(card, dict):
            continue
        parent = card.get("base_model")
        parents = parent if isinstance(parent, list) else [parent] if parent else []
        tags = item.get("tags") or []
        if not isinstance(tags, list):
            continue
        kinds = {
            tag.split(":")[1]
            for tag in tags
            if isinstance(tag, str)
            and tag.startswith("base_model:")
            and tag.count(":") == 2
            and tag.split(":")[-1].lower() == BASE.lower()
        }
        if parents and BASE.lower() not in {str(v).lower() for v in parents}:
            continue
        relation = str(card.get("base_model_relation") or "")
        if not parents and not kinds & RELATIONS and "base_model:" + BASE not in tags:
            continue
        if relation not in RELATIONS:
            relation = next(iter(kinds & RELATIONS)) if len(kinds & RELATIONS) == 1 else "unspecified"
        languages = card.get("language") or []
        languages = [languages] if isinstance(languages, str) else languages
        seen.add(name.lower())
        yield dict(
            model=name,
            url=HUB + "/" + name,
            relation=relation,
            base=BASE,
            languages=sorted({v for v in languages if isinstance(v, str) and v})
            if isinstance(languages, list)
            else [],
            downloads_30d=count(item.get("downloads")),
            license=card.get("license"),
        )


def inference_lines(code):
    return inspect_code(code).get("lines")


def space_entry(info):
    return next(iter(python_paths(info)), None)


def hub(reader, space_limit=5, reserve=0):
    if not 0 <= space_limit <= 30:
        raise ValueError("space_limit must be 0..30")
    card = reader.get(HUB + "/api/models/" + BASE)
    result = dict(downloads_30d=None, derivatives=[], usage=[], spaces_checked=0, files_read=0, unlocated=[])
    if not isinstance(card, dict) or card.get("id") != BASE:
        if reader.log[-1]["status"] == "ok":
            reader.log[-1]["status"] = "model_mismatch"
        return result
    result["downloads_30d"] = count(card.get("downloads"))
    if result["downloads_30d"] is None:
        reader.log[-1]["status"] = "missing_downloads"
    items = []
    for relation in sorted(RELATIONS):
        query = urlencode(
            dict(filter=f"base_model:{relation}:{BASE}", cardData="true", full="true", limit=50)
        )
        page = reader.get(HUB + "/api/models?" + query)
        if isinstance(page, list):
            items.extend(page[:50])
        elif reader.log[-1]["status"] == "ok":
            reader.log[-1]["status"] = "invalid_models"
    result["derivatives"] = list(derivatives(items))
    result["languages"] = sorted({lang for d in result["derivatives"] for lang in d["languages"]})
    spaces = card.get("spaces")
    if not isinstance(spaces, list):
        spaces = []
    result.update(scans=[], space_limit=space_limit)
    # Prioritize plausible application names without using those names as proof of reuse.
    spaces = list(dict.fromkeys(v for v in spaces if valid_repo(v)))
    spaces.sort(key=lambda v: "f5" not in v.split("/")[-1].lower())
    followups = []

    def read_file(space, sha, path):
        prefix = HUB + "/spaces/" + space
        source = reader.get(f"{prefix}/raw/{sha}/{path}", code=True)
        url = f"{prefix}/blob/{sha}/{path}"
        if source is None:
            finding = dict(status=reader.log[-1]["status"])
        else:
            result["files_read"] += 1
            finding = inspect_code(source)
        result["scans"].append(dict(space=space, revision=sha, file=path, url=url, **finding))
        if finding.get("lines"):
            lines = finding["lines"]
            result["usage"].append(dict(space=space, lines=lines, url=f"{url}#L{lines[-1]}"))
            return True
        return False

    for space in spaces:
        if (
            result["spaces_checked"] >= space_limit
            or reader.budget - reader.calls < reserve + 2
            or "huggingface.co" in reader.blocked
        ):
            break
        result["spaces_checked"] += 1
        info = reader.get(HUB + "/api/spaces/" + space)
        if (
            not isinstance(info, dict)
            or info.get("id") != space
            or not re.fullmatch("[0-9a-f]{40}", str(info.get("sha")))
        ):
            if reader.log[-1]["status"] == "ok":
                reader.log[-1]["status"] = "invalid_space"
            result["scans"].append(dict(space=space, status=reader.log[-1]["status"]))
            continue
        paths = python_paths(info)
        if not paths:
            result["unlocated"].append(space)
            result["scans"].append(dict(space=space, revision=info["sha"], status="no_entry"))
            continue
        if not read_file(space, info["sha"], paths[0]):
            followups.append((space, info["sha"], paths[1:]))
    for space, sha, paths in followups:
        for path in paths:
            if (
                reader.calls + reserve >= reader.budget
                or "huggingface.co" in reader.blocked
                or read_file(space, sha, path)
            ):
                break
    result["limited"] = result["spaces_checked"] < min(len(spaces), space_limit)
    return result


def reviewed(data):
    log = data["commits"]
    start, end = date.fromisoformat(log["start"]), date.fromisoformat(log["end"])
    dates = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    months = Counter({str(d)[:7]: 0 for d in dates})
    seen = set()
    for entry in log["entries"]:
        if entry["sha"] in seen or not start <= date.fromisoformat(entry["date"]) <= end:
            raise ValueError("Invalid commit sample")
        seen.add(entry["sha"])
        months[entry["date"][:7]] += 1
    log.update(months=dict(months), total=len(seen), peak=max(months.values(), default=0))
    for item in data["usage"]:
        if not valid_repo(item["space"]) or not re.fullmatch("[0-9a-f]{40}", item["revision"]):
            raise ValueError("Invalid Space or SHA")
        item["url"] = f"{HUB}/spaces/{item['space']}/blob/{item['revision']}/app.py"
    return data


def history(project, cache):
    g = project["github"]
    if g.get("status") != "ok" or not g.get("github_id"):
        return []
    key = stable_id("yu_stars", g["github_id"])
    observations = cache.get("L1", key, schema="stars_v1") or {}
    day = g["observed_at"][:10]
    if day not in observations or g["observed_at"] >= observations[day]["observed_at"]:
        observations[day] = {k: g[k] for k in ("observed_at", "stars", "forks", "api_url", "origin")}
        cache.put("L1", key, observations, schema="stars_v1", ttl=86400 * 730)
    return [observations[k] for k in sorted(observations)]


def collect_activity(projects, budget, cache, session=None, *, space_limit=5):
    result = dict(history={}, github=[], hub=None, requests=0, log=[])
    for project in projects:
        result["history"][project["repository"]] = history(project, cache)
    if not budget:
        return result
    reader = Reader(session or requests.Session(), budget)
    try:
        today = date.fromisoformat(now()[:10])
        for index, p in enumerate(projects):
            repo = p["repository"]
            result["github"].append(activity(reader, repo, today))
            if repo.lower() == BASE.lower():
                result["hub"] = hub(reader, space_limit, reserve=4 * (len(projects) - index - 1) + 1)
        # Retry once after other work so the statistics endpoint has time to warm up.
        pending = {v["url"]: v for v in reader.log if v["status"] == "pending"}
        for data in result["github"]:
            url = GITHUB + "/repos/" + data["repository"] + "/stats/commit_activity"
            if url not in pending or reader.calls >= reader.budget or "api.github.com" in reader.blocked or "core" in reader.blocked:
                continue
            time.sleep(2)
            check_weeks(reader, data)
            if data["commits_52w"] is not None:
                pending[url]["resolved_by"] = reader.log[-1]["observed_at"]
    finally:
        if session is None:
            reader.session.close()
    result.update(requests=reader.calls, log=reader.log)
    return result
