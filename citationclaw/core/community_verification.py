"""Conservative, inspectable project attribution. No star-based ranking or ownership inference."""
from __future__ import annotations

import base64
import re
from urllib.parse import urlencode

from citationclaw.core.document_schema import normalize_title, normalize_doi, parse_arxiv_id
from citationclaw.core.community_links import repository

LABELS = {
    "official_claim": "仓库自称官方 · 标题及编号吻合",
    "cross_linked": "论文与仓库互链",
    "review": "待人工复核",
    "mentioned": "仅正文提及",
    "unavailable": "缺少核验材料",
}
NEGATIVE = re.compile(r"\b(?:unofficial|non[- ]official|not (?:an? |the )?official|third[- ]party|re[- ]?implementation)\b|非官方", re.I)
OFFICIAL = re.compile(r"\bofficial (?:github )?(?:code|implementation|repo(?:sitory)?|release)\b|官方(?:实现|代码|仓库)", re.I)
DERIVED = re.compile(
    r"\b(?:based\s+on|derived\s+from|adapted\s+from|built\s+(?:on|upon)|fork\s+of)\s+"
    r"(?:the\s+)?(?:original\s+)?official\s+(?:github\s+)?(?:code|implementation|repo(?:sitory)?|release)\b", re.I)
BIB_ENTRY = re.compile(r"(?im)^\s*@[a-z]+\s*[{(]")
ARXIV = re.compile(r"(?i)\b(?:arxiv(?:\.org/(?:abs|pdf|html)/|[:. ]+)|eprint\s*=\s*[{\"]?)"
                   r"\s*(\d{4}\.\d{4,5}|[a-z][a-z.-]+/\d{7})(?:v\d+)?(?!\w)")
DOI = re.compile(r"(?i)10\.\d{4,9}/[-._;()/:a-z0-9]+")
MAX_README = 512 * 1024


def paper_keys(paper):
    raw = paper.get("canonical_paper_id") or paper.get("paper_id") or ""
    dois = {normalize_doi(raw), normalize_doi(paper.get("doi"))} - {None}
    aids = {parse_arxiv_id(paper.get("arxiv_id"))[0], parse_arxiv_id(raw)[0]}
    for doi in dois:
        if doi.startswith("10.48550/arxiv."):
            aids.add(parse_arxiv_id(doi.split("arxiv.", 1)[1])[0])
    aids.discard(None)
    if len(dois) > 1 or len(aids) > 1 or paper.get("identity_status") in {"ambiguous", "unresolved"}:
        return {"arxiv": None, "doi": None, "ambiguous": True}
    return {"arxiv": next(iter(aids), None), "doi": next(iter(dois), None)}


def name_matches(title, repo):
    # Keep the version number when present, but allow family names such as CosyVoice.
    name = normalize_title(repo.split("/")[-1]).replace(" ", "")
    stem = normalize_title(re.split(r"[:：]|\btechnical report\b", title, flags=re.I)[0]).replace(" ", "")
    return len(name) >= 4 and (name == stem or stem.startswith(name) and stem[len(name):].isdigit())


def id_match(text, ids):
    if ids.get("arxiv") and ids["arxiv"].lower() in {s.lower() for s in ARXIV.findall(text)}:
        return "arXiv:" + ids["arxiv"]
    if ids.get("doi") and ids["doi"] in {s.lower().rstrip(".,;)") for s in DOI.findall(text)}:
        return "doi:" + ids["doi"]
    return None


def title_match(text, title):
    wanted = normalize_title(title)
    return len(wanted) >= 12 and " " + wanted + " " in " " + normalize_title(text) + " "


def search_url(paper):
    ids = paper_keys(paper)
    key = ids["arxiv"] or ids["doi"]
    if not key or len(key) > 150 or not re.fullmatch(r"[\w./():;-]+", key):
        return None
    return "https://api.github.com/search/repositories?" + urlencode(
        {"q": f'"{key}" in:readme,description fork:false', "per_page": 10})


def title_search_url(paper):
    if paper_keys(paper).get("ambiguous"):
        return None
    # Search for a specific phrase only. Never interpolate user-provided search qualifiers.
    title=" ".join(re.findall(r"[A-Za-z0-9]+",paper["title"]))
    if len(title)<18 or len(title)>180 or len(title.split())<4:
        return None
    return "https://api.github.com/search/repositories?" + urlencode(
        {"q":f'"{title}" in:readme,description fork:false',"per_page":10})


def acronym_matches(title,repo):
    parts=re.split(r"[:：]",title,maxsplit=1)
    short=re.sub(r"[^A-Za-z0-9]","",parts[0]) if len(parts)>1 else ""
    tokens = re.split(r"[-_.]", repo.split("/")[-1].lower())
    variants = [short]
    skip = {"the", "of", "and", "a", "an", "for", "in", "to", "with"}
    for part in parts:
        words = re.findall(r"[A-Za-z]+", part)
        variants.append("".join(w[0] for w in words if w.lower() not in skip))
    return any(3 <= len(v) <= 14 and v.lower() in tokens for v in variants)


def candidates(paper, items):
    seen = set()
    for item in items:
        name = item.get("full_name") if isinstance(item, dict) else None
        if not isinstance(name, str) or repository("https://github.com/" + name) != name:
            continue
        if item.get("private") is not False or item.get("fork") is not False or name.lower() in seen:
            continue
        if name_matches(paper["title"], name) or acronym_matches(paper["title"],name) or title_match(item.get("description") or "", paper["title"]):
            seen.add(name.lower())
            yield name
            if len(seen) >= 3:
                return


def add_candidates(rows, paper, names, origin, query):
    for name in names:
        evidence = dict(kind="search", source_url=query, basis="候选来源 · " + origin)
        existing = next((r for r in rows if r["paper_id"] == paper["canonical_paper_id"]
                         and r["repository"].lower() == name.lower()), None)
        if existing:
            existing["evidence"].append(evidence)
        else:
            rows.append(dict(paper_id=paper["canonical_paper_id"], title=paper["title"],
                             repository=name, repository_url="https://github.com/" + name,
                             relation="candidate", evidence=[evidence]))


def readme_data(payload):
    if (not isinstance(payload, dict) or payload.get("encoding") != "base64"
            or not isinstance(payload.get("content"), str) or len(payload["content"]) > MAX_README * 2):
        raise ValueError("Invalid or oversized README")
    data = base64.b64decode("".join(payload["content"].split()), validate=True)
    if not data or len(data) > MAX_README:
        raise ValueError("Invalid README length")
    return {"text": data.decode("utf-8-sig", errors="replace"), "sha": payload.get("sha")}


def assess(row, ids, material):
    """The identifier and title must co-occur in one short passage or one BibTeX record."""
    g = row["github"]
    doc_link = any(e["kind"] in {"text", "hyperlink"} for e in row["evidence"])
    report = dict(paper_link=doc_link, expected_ids=ids, readme_status=material["status"],
                  source_url=row["repository_url"] + "#readme", origin=material.get("origin"),
                  observed_at=material.get("observed_at"), sha=material.get("sha"),
                  title_match=False, identifier_match=None, official_claim=False)
    def finish(status, reason):
        return dict(report, status=status, reason=reason)

    if ids.get("ambiguous"):
        return finish("review", "论文身份未确定或提供的编号互相冲突。")
    if material["status"] == "not_selected":
        return finish("mentioned", "仓库名称与论文项目名不符，保留原始链接。")
    if g["status"] != "ok" or material["status"] != "ok":
        return finish("unavailable", "缺少公开仓库信息或 README，无法完成反向核对。")
    text = material["text"]
    about = g.get("description") or ""
    title = row["title"]
    head = text[:1600]
    derivative = next((line for line in [about, *head.splitlines()]
                       if DERIVED.search(line) and title_match(line, title)), "")
    if derivative:
        report["derivative_excerpt"] = derivative[:300]
    claim = "" if derivative else next((source for source in [about, *head.splitlines()] if OFFICIAL.search(source)
                  and title_match(source, title) and not NEGATIVE.search(source)), "")
    report["official_claim"] = bool(claim)
    if claim:
        report["claim_excerpt"] = claim[:300]
    # Do not match a title in one bibliography entry to an identifier in the next.
    blocks = BIB_ENTRY.split(text)
    intro = blocks[0]
    passages = [(p[:800], "paragraph") for p in re.split(r"\n\s*\n", intro) if p.strip()]
    for block in blocks[1:]:
        entry = re.split(r"(?m)^\s*[})]\s*$|\n\s*\n", block, maxsplit=1)[0][:8000]
        field = re.search(r'(?im)^\s*title\s*=\s*[{"](.+?)[}"]\s*,?\s*$', entry)
        if field and normalize_title(field[1]) == normalize_title(title):
            passages.append((entry, "bibtex"))
    for passage, kind in passages:
        if not title_match(passage, title):
            continue
        report["title_match"] = True
        matched = id_match(passage, ids)
        if matched:
            report["identifier_match"] = matched
            report["matched_title"] = title
            report["match_kind"] = kind
            if kind == "bibtex":
                report["citation_key"] = passage.split(",", 1)[0].strip()[:100]
            break
    if derivative:
        return finish("review", "仓库说明基于该论文的官方代码开发，属于下游候选，不计作官方实现。")
    if NEGATIVE.search(about) or NEGATIVE.search(head) or g.get("fork") is not False:
        return finish("review", "存在非官方或复现说明，或无法排除 Fork。")
    if not report["identifier_match"]:
        return finish("review", "未在同一段落或同一条引用中同时找到标题和对应论文编号。")
    if claim:
        return finish("official_claim", "仓库针对该论文声明官方实现，README 的标题和编号一致。仍需区分自述与作者认证。")
    if doc_link and (name_matches(title, row["repository"]) or acronym_matches(title,row["repository"])):
        return finish("cross_linked", "论文链接到该项目，README 同时列出匹配的标题与编号。未确认维护者身份。")
    return finish("review", "README 引用了该论文，但尚缺论文反向链接或对应的官方声明。")
