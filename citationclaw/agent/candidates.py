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


async def discover(t, alias):
    task = t.task
    if t.seed:
        papers = t.seed["selected_publications"]
    else:
        if task.source != "openalex":
            raise ValueError("S2 必须提供已确认的清单")
        identity, papers = await discover_scholar(
            t.config,
            task.author_id or None,
            None,
            alias or task.published_name or task.name,
            task.institution,
            ", ".join(task.identity_fields),
        )
        if not t.works or papers:
            t.author = dict(identity, name=task.name)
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
    for field, topics, minimum in [
        ("identity", task.identity_fields, 1),
        ("required", task.required_topics, 2),
        ("topic_match", task.preferences, 0),
    ]:
        if not topics or not candidates:
            continue
        await screen(candidates, ", ".join(topics), t.config, t.cache / "direction")
        for p in candidates:
            p[field] = p.pop("direction_label")
        t.filters.extend(
            exclusion(p, field, label=p[field]) for p in candidates if p[field] < minimum
        )
        candidates = [p for p in candidates if p[field] >= minimum]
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
            fetched=None,
        )
    cards = list(t.cards.values())
    preferred = [
        x for x in cards if x["topic_match"] != 0 and within(x["year"], task.preferred_years)
    ]
    reserve = len(cards) - len(preferred)
    for x in cards:
        x["reserve"] = x not in preferred
    cards = preferred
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
        named_works=named_works(t),
        total=len(t.cards),
        reserve=reserve,
        excluded=len(t.filters),
        new=len(candidates),
        years=dict(Counter(str(x["year"]) for x in cards)),
        topics=Counter(x["topic"] for x in cards).most_common(10),
        overview=list(union.values())[:30],
    )


def query(t, a):
    if not set(a.target_ids) <= t.works.keys():
        raise ValueError("Unknown target")
    if a.kind == "target":
        rows = [x for x in t.cards.values() if a.include_reserve or not x["reserve"]]
    else:
        rows = []
        for rid, item in t.edges.items():
            if rid not in t.rows:
                rows.append(item)
    rows = [
        dict(x)
        for x in rows
        if (not a.target_ids or x.get("target_id", x["id"]) in a.target_ids)
        and (
            not a.keywords
            or any(
                k.casefold() in (x["title"] + " " + str(x.get("topic", ""))).casefold()
                for k in a.keywords
            )
        )
        and all(x.get(k) == v for k, v in a.filters.items())
    ]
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
    return dict(total=len(rows), items=rows[a.offset : a.offset + a.limit])
