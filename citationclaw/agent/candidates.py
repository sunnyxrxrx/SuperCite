"""Candidate inventory. Only explicit queries may combine independent signals."""

import re
from collections import Counter
from datetime import date
from itertools import zip_longest
from math import isfinite

from citationclaw.core.byline_search import discover_scholar, screen
from citationclaw.core.investigation import as_work, work_key
from citationclaw.core.investigation_planner import percentiles
from citationclaw.core.academic_registry import AcademicRegistry


def within(year, bounds):
    return not bounds or bool(year and bounds[0] <= year <= bounds[1])


def matches(name, title):
    parts = re.findall(r"\w+", name.casefold())
    return bool(
        parts
        and re.search(
            r"(?<!\w)" + r"[\W_]*".join(map(re.escape, parts)) + r"(?!\w)", title.casefold()
        )
    )


def named_title(name, title):
    """Match an explicit title or its short name before the subtitle."""

    def normalize(text):
        return re.sub(r"[\W_]", "", text.casefold())

    short = re.split(r"[:：]|\s+[–—-]\s+", title, maxsplit=1)[0]
    key = normalize(name)
    return bool(key and key in (normalize(title), normalize(short)))


def named_works(t):
    result = {}
    for name in t.task.required_works + t.task.preferred_works:
        hits = [
            dict(id=k, title=w["title"], year=w.get("year"))
            for k, w in t.works.items()
            if named_title(name, w["title"])
        ]
        excluded = [x for x in t.filters if named_title(name, x.get("title", ""))]
        result[name] = dict(
            required=name in t.task.required_works,
            status="eligible" if hits else "excluded" if excluded else "not_found",
            hits=hits[:5],
            excluded=excluded[:3],
        )
    return result


def exclusion(paper, reason, **extra):
    return dict(
        id=work_key(paper),
        title=paper.get("title", ""),
        year=paper.get("year"),
        reason=reason,
        **extra,
    )


async def classify_candidates(t, candidates, fields):
    groups, aliases, keys = {}, {}, {}
    for field, topics in (("identity", fields), ("required", t.task.required_topics),
                          ("topic_match", t.task.preferences)):
        key = tuple(sorted({" ".join(x.casefold().split()) for x in topics if x.strip()}))
        if key:
            aliases[field] = keys.setdefault(key, field)
            groups.setdefault(aliases[field], ", ".join(topics))
    if not groups or not candidates:
        return candidates
    direction = groups if len(groups) > 1 else next(iter(groups.values()))
    await screen(candidates, direction, t.config, t.cache / "direction", log=t.log)
    accepted = []
    for paper in candidates:
        result = paper.pop("direction_label")
        labels = {field: result[key] if isinstance(result, dict) else result
                  for field, key in aliases.items()}
        paper.update(labels)
        for field in ("identity", "required"):
            if labels.get(field, 2) != 2:
                t.filters.append(exclusion(
                    paper, field, label=labels[field], labels=labels,
                    review="abstract" if "direction_second" in paper else "title",
                    abstract_available=bool(paper["abstract"].strip()),
                ))
                break
        else:
            accepted.append(paper)
    return accepted


async def discover(t, alias):
    task = t.task
    fields = task.identity_fields
    profile = None
    if t.seed:
        papers = t.seed["selected_publications"]
    else:
        if task.source != "openalex":
            raise ValueError("S2 必须提供已确认的清单")
        author_name = alias or task.published_name or task.name
        institution = task.institution
        if task.homepage:
            from citationclaw.core.author_homepage import homepage_profile, match_homepage

            t.log("读取学者主页，提取研究方向与署名线索。")
            try:
                profile = await homepage_profile(task.homepage, task.name, t.config)
            except Exception as exc:
                t.log(f"个人主页未能提供信息（{type(exc).__name__}），继续使用任务信息。")
            if profile:
                author_name = alias or profile.get("published_name") or author_name
                institution = institution or profile.get("institution")
                fields = [x["field"] for x in profile.get("interests", [])] or fields
            if not institution and not task.author_id:
                raise ValueError("缺少可核对的机构，请补充学者机构或 OpenAlex 作者 ID。")
        identity, papers = await discover_scholar(
            t.config, task.author_id or None, None, author_name, institution, ", ".join(fields),
        )
        if profile:
            matched = match_homepage(papers, profile, task.author_id)
            identity.update(homepage=profile["url"], homepage_evidence={
                **profile, "candidates": len(papers), "matched": len(matched),
            })
            t.log(f"主页论文或 ORCID 辅助命中 {len(matched)} / {len(papers)} 篇。")
        if not t.works or papers:
            t.author = dict(identity, name=task.name)
    source = "homepage" if profile and profile.get("interests") else "user" if fields else "none"
    warning = ""
    if not fields and not task.author_id and not t.seed:
        warning = "缺少学者研究领域，同名同机构候选可能混入其他作者的论文。"
        t.log(warning)
    elif fields:
        t.log(f"归属筛选依据（{'主页' if source == 'homepage' else '用户提供'}）：{', '.join(fields)}")
    t.author.update(direction_source=source, direction_fields=fields, identity_warning=warning)
    seen = {x["id"] for x in t.filters}
    candidates = []
    for paper in papers:
        key = work_key(paper)
        if not key or key in seen or key in t.works:
            continue
        seen.add(key)
        if not within(paper.get("year"), task.target_years):
            t.filters.append(exclusion(paper, "year"))
            continue
        if task.publication_types and not set(task.publication_types).intersection(
            paper.get("publication_types") or []
        ):
            t.filters.append(exclusion(paper, "type"))
            continue
        candidates.append(
            dict(
                paper,
                primary_topic=paper.get("primary_topic") or "",
                abstract=paper.get("abstract") or "",
            )
        )
    candidates = await classify_candidates(t, candidates, fields)
    registry = AcademicRegistry()
    for p in candidates:
        key = work_key(p)
        authors = as_work(p)["authorships"]
        idx = p.get("target_author_index")
        role = (
            authors[idx]
            if idx is not None and idx < len(authors)
            else next(
                (
                    a
                    for a in authors
                    if t.cfg.author_id and str(a["author"]["id"]).split("/")[-1] == t.cfg.author_id
                ),
                {},
            )
        )
        year = p.get("year")
        count = p.get("cited_by_count") or 0
        t.works[key] = p
        t.cards[key] = dict(
            id=key,
            title=p["title"],
            year=year,
            cited_by_count=count,
            annual=round(count / max(1, date.today().year - year + 1), 2) if year else None,
            position=role.get("author_position"),
            corresponding=role.get("is_corresponding"),
            venue=p.get("venue"),
            ccf_rank=(registry.match_venue(p) or {}).get("ccf_rank"),
            topic=p["primary_topic"],
            topic_match=p.get("topic_match"),
            identity=p.get("identity"),
            required=p.get("required"),
            **({"identity_match": p["identity_match"]} if p.get("identity_match") else {}),
            **({"homepage_orcid_conflict": True} if p.get("homepage_orcid_conflict") else {}),
            fetched=None,
        )
    cards = list(t.cards.values())
    for x in cards:
        x["reserve"] = x["topic_match"] in (0, 1) or not within(x["year"], task.preferred_years)
    preferred = [x for x in cards if not x["reserve"]]
    reserve = len(cards) - len(preferred)
    cards = preferred or cards
    groups = [
        sorted(cards, key=lambda x: x.get(k) or 0, reverse=True)
        for k in ("cited_by_count", "annual", "topic_match")
    ]
    groups += [
        [x for x in groups[0] if x["position"] == "first"],
        [x for x in groups[0] if x.get("ccf_rank") == "A"],
    ]
    union = {x["id"]: x for row in zip_longest(*groups) for x in row if x}
    return dict(
        direction_source=source, direction_fields=fields, identity_warning=warning,
        excluded_by_reason=dict(Counter(x["reason"] for x in t.filters)),
        named_works=named_works(t),
        total=len(t.cards),
        reserve=reserve,
        excluded=len(t.filters),
        new=len(candidates),
        years=dict(Counter(str(x["year"]) for x in cards)),
        topics=Counter(x["topic"] for x in cards).most_common(10),
        overview=list(union.values())[:30],
    )


def abstract_excerpt(text, keywords):
    if len(text) <= 600:
        return text
    text_lower = text.lower()
    hits = [text_lower.find(k.lower()) for k in keywords if k.strip()]
    center = min((i for i in hits if i >= 0), default=0)
    start = min(max(0, center - 120), len(text) - 600)
    return text[start:start + 600]


def searchable_candidate(item, abstract, use_abstract):
    fields = [item["title"], str(item.get("topic", ""))]
    if use_abstract:
        fields += [abstract, *(match["name"] for match in item.get("entity_matches", []))]
    return " ".join(fields).casefold()


def query(t, a):
    if not set(a.target_ids) <= t.works.keys():
        raise ValueError("Unknown target")
    if a.kind == "target":
        rows = [x for x in t.cards.values() if a.include_reserve or not x["reserve"]]
    else:
        rows = []
        attempted = set(t.attempts) if a.include_abstract else set()
        for rid, item in t.edges.items():
            if rid not in t.rows and item["id"] not in attempted:
                rows.append(item)
    use_abstract = a.kind == "citing" and a.include_abstract
    abstracts = {}
    if use_abstract:
        for x in rows:
            record = t.pool[3].get((x["target_id"], x["id"]), {})
            abstracts[x["relation_id"]] = record.get("metadata", {}).get("abstract") or ""
    keywords = [k.casefold() for k in a.keywords]
    filtered = []
    for x in rows:
        if a.target_ids and x.get("target_id", x["id"]) not in a.target_ids:
            continue
        if any(x.get(k) != v for k, v in a.filters.items()):
            continue
        if keywords:
            text = searchable_candidate(x, abstracts.get(x.get("relation_id"), ""), use_abstract)
            if not any(k in text for k in keywords):
                continue
        filtered.append(dict(x))
    rows = filtered
    if not rows:
        return dict(total=0, items=[])
    if a.weights:
        if any(w < 0 or not isfinite(w) for w in a.weights.values()) or not sum(a.weights.values()):
            raise ValueError("Weights must be finite, nonnegative and not all zero")
        for key, w in a.weights.items():
            values = {i: x[key] for i, x in enumerate(rows) if isinstance(x.get(key), (float, int))}
            if not values:
                raise ValueError("No numeric values for " + key)
            pct = percentiles(values)
            for i, x in enumerate(rows):
                x["query_score"] = x.get("query_score", 0) + pct.get(i, 0) * w / sum(
                    a.weights.values()
                )
        rows.sort(key=lambda x: -x["query_score"])
    else:
        for key in reversed(a.sort_by or ["cited_by_count"]):
            if key not in rows[0]:
                raise ValueError("Unknown field " + key)
            rows.sort(key=lambda x: (x.get(key) is not None, x.get(key)), reverse=True)
    limit = min(a.limit, 10) if use_abstract else a.limit
    items = rows[a.offset : a.offset + limit]
    if use_abstract:
        for x in items:
            x["abstract_excerpt"] = abstract_excerpt(abstracts[x["relation_id"]], a.keywords)
    return dict(total=len(rows), items=items)
