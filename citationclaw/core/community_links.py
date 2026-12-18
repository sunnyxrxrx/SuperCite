"""Map paper evidence to public GitHub repositories without inferring ownership."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from citationclaw.core.document_schema import safe_url

# Only repository paths can reach the API. Drop query strings and fragments.
_LINK = re.compile(r"(?:https?://|(?<![\w./@:-])//|(?<![\w./@:-]))(?:www\.)?github\.com/[a-z0-9-]+/[a-z0-9_.-]+(?![a-z0-9_.%+-])", re.I | re.ASCII)
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
_RESERVED = {"orgs", "users", "settings", "topics", "search", "marketplace", "features",
             "collections", "sponsors", "login", "apps", "about", "explore", "site", "issues",
             "organizations", "notifications", "pulls", "enterprise", "security", "events"}


def repository(url):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"https", "http"} or parsed.netloc.lower() not in {"github.com", "www.github.com"}:
        return None
    parts = parsed.path.split("/")
    if len(parts) < 3:
        return None
    owner, name = parts[1:3]
    name = re.sub(r"\.git$", "", name.rstrip("."), flags=re.I)
    if (not _OWNER.fullmatch(owner) or owner.lower() in _RESERVED or "--" in owner
            or not _NAME.fullmatch(name) or not name.strip(".")):
        return None
    return f"{owner}/{name}"


def text_repositories(text):
    for match in _LINK.finditer(text or ""):
        url = match.group()
        repo = repository(url if "://" in url else "https://" + url.lstrip("/"))
        if repo:
            yield repo


def paper_links(doc):
    """Use the paper that contains the link, never the paper it cites."""
    for link in doc.get("parser_metadata", {}).get("github_links", []):
        repo = repository(link.get("url"))
        if repo:
            yield repo, link.get("source_locator"), "hyperlink"
    for repo in text_repositories(doc.get("abstract")):
        yield repo, {"field": "abstract"}, "text"
    for field in ("paragraphs", "tables"):
        for unit in doc.get(field, []):
            for repo in text_repositories(unit.get("text")):
                yield repo, {"field": field, "unit_id": unit.get("paragraph_id") or unit.get("table_id"),
                             "locator": unit.get("source_locator")}, "text"


def discover(documents, projects=()):
    rows = {}
    skipped = 0

    def add(paper_id, title, repo, relation, proof):
        key = (paper_id, repo.lower())
        row = rows.setdefault(key, dict(paper_id=paper_id, title=title, repository=repo,
                              repository_url="https://github.com/" + repo, relation=relation, evidence=[]))
        if proof not in row["evidence"]:
            row["evidence"].append(proof)

    for item in projects:
        repo = repository(item.get("repository_url"))
        proof = safe_url(item.get("evidence_url"))
        if not all([repo, proof, item.get("paper_id"), item.get("title"), item.get("basis")]):
            raise ValueError("Project mapping requires paper_id, title, GitHub repository_url, evidence_url and basis")
        add(item["paper_id"], item["title"], repo, "curated_project",
            dict(kind="curated", source_url=proof, basis=item["basis"]))
    for doc in documents:
        if (doc.get("identity_status") != "matched" or doc.get("parse_status") not in {"ok", "partial"}
                or not doc.get("canonical_paper_id")):
            skipped += 1
            continue
        for repo, locator, kind in paper_links(doc):
            add(doc["canonical_paper_id"], doc.get("title") or doc["canonical_paper_id"], repo,
                "mentioned", dict(kind=kind, document_id=doc.get("document_id"), version_id=doc.get("version_id"),
                                  content_hash=doc.get("content_hash"), source_url=safe_url(doc.get("source_url")),
                                  source_locator=locator))
    return list(rows.values()), skipped
