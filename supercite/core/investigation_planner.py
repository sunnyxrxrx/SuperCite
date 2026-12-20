"""Offline joint selection of target works and citing papers (Phase 1.5)."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby


@dataclass(frozen=True)
class PlannerConfig:
    target_count: int = 10
    budget: int = 50
    downstream_top_k: int = 10
    direct_top_n: int = 2
    max_per_target: int = 10
    year: int = 2026
    author_id: str | None = "A5043098653"
    # citation percentile, author signal, venue
    target_weights: tuple = (0.7, 0.2, 0.1)
    citing_weights: tuple = (0.7, 0.2, 0.1)
    relevance_weights: tuple = (0.7, 0.3)
    target_share: float = 0.5

    def __post_init__(self):
        if min(self.target_count, self.downstream_top_k, self.max_per_target) < 1:
            raise ValueError("目标篇数、下游统计窗口和每篇上限必须为正数")
        if min(self.budget, self.direct_top_n) < 0:
            raise ValueError("预算和直通名额不能为负数")


def percentiles(values):
    """Average tied ranks, scaled from zero to one."""
    result = {}
    start = 0
    for _, group in groupby(sorted(values, key=values.get), key=values.get):
        keys = list(group)
        rank = start + (len(keys) - 1) / 2
        for key in keys:
            result[key] = rank / (len(values) - 1) if len(values) > 1 else 0.5
        start += len(keys)
    return result


def short_id(value):
    return (value or "").rstrip("/").rsplit("/", 1)[-1]


def author_ids(work):
    return [short_id((a.get("author") or {}).get("id")) for a in work.get("authorships") or []]


def prepare(targets, works, registry, cfg):
    """Index one copy of each eligible work, retaining every distinct edge."""
    def describe(w):
        key = short_id(w["id"])
        reg = registry.get(key, {})
        venue = reg.get("venue") or {}
        applicable = venue.get("ccf_applicability") == "applicable"
        j = {"A": 1, "B": 0.7, "C": 0.4}.get(venue.get("ccf_rank"), 0) if applicable else 0
        sources = [w.get(k) or {} for k in ("best_oa_location", "primary_location")]
        source = (sources[1].get("source") or {}).get("display_name")
        ids = author_ids(w)
        return dict(id=key, title=w.get("title") or key, year=w.get("publication_year"),
                    cited_by_count=w["cited_by_count"], doi=w.get("doi"),
                    has_abstract=bool(w.get("abstract") or w.get("abstract_inverted_index")),
                    incomplete_authors=not ids or not all(ids),
                    pdf_url=next((s["pdf_url"] for s in sources if s.get("pdf_url")), None),
                    venue=venue.get("name") or source, ccf_rank=venue.get("ccf_rank"),
                    applicability=venue.get("ccf_applicability"), J=j, registry_missing=key not in registry)

    target, citing, edges = {}, {}, set()
    for w in targets:
        row = describe(w)
        tid = row["id"]
        roles = w.get("authorships") or []
        if cfg.author_id:
            role = next((a for a in roles
                         if short_id((a.get("author") or {}).get("id")) == cfg.author_id), {})
        else:
            role = roles[w["target_author_index"]]
        target_id = cfg.author_id or short_id((role.get("author") or {}).get("id"))
        pos, corr = role.get("author_position"), bool(role.get("is_corresponding"))
        year = row["year"]
        target[tid] = dict(row, position=pos, corresponding=corr,
                           A=int(pos in ("first", "last") or corr),
                           annual=row["cited_by_count"] / max(1, cfg.year - year + 1) if year else None)
        for c in works[tid]:
            cid = short_id(c["id"])
            if target_id and target_id in author_ids(c):
                continue
            edges.add((tid, cid))
            if cid not in citing:
                scholars = registry.get(cid, {}).get("scholar_matches", [])
                h = max(({"verified": 1, "probable": 0.7}.get(m["match_status"], 0)
                         for a in scholars for m in a["matches"]), default=0)
                citing[cid] = dict(describe(c), H=h, scholars=scholars)
    return target, citing, sorted(edges)


def score_papers(papers, weights, signal, output):
    ranks = percentiles({k: p["cited_by_count"] for k, p in papers.items()})
    b, a, j = weights
    return {k: dict(p, citation_percentile=ranks[k], venue_bonus=j*p["J"],
                    **{output: b*ranks[k] + a*p[signal] + j*p["J"]})
            for k, p in papers.items()}


def score_relations(edges, citing, similarities, entities, cfg):
    ranks = percentiles({k: similarities[k] for k in edges if similarities.get(k) is not None})
    semantic, entity = cfg.relevance_weights
    relations = {}
    for key in edges:
        t, c = key
        hits = entities.get(key, {}).get("entity_matches", [])
        e = int(any(m.get("ambiguous") is False for m in hits))
        r = semantic*ranks.get(key, 0) + entity*e
        i = citing[c]["I"]
        relations[key] = dict(target_id=t, citing_id=c, cosine=similarities.get(key),
                              semantic_percentile=ranks.get(key), E=e, I=i, R=r, V=i*r,
                              entity_missing=key not in entities, entity_matches=hits,
                              has_entities=entities.get(key, {}).get("has_entities"))
    return relations


def aggregate(targets, relations, cfg, *, full=False):
    values = defaultdict(list)
    for (t, _), row in relations.items():
        values[t].append(row["V"])
    window = None if full else cfg.downstream_top_k
    totals = {t: sum(sorted(values[t], reverse=True)[:window]) for t in targets}
    ranks = percentiles(totals)
    a = cfg.target_share
    return {t: dict(p, D=totals[t], downstream_percentile=ranks[t], candidates=len(values[t]),
                    score=a*p["S"] + (1-a)*ranks[t]) for t, p in targets.items()}


def target_order(targets, field="score"):
    def key(t):
        p = targets[t]
        return (-p[field], -p["D"] if field == "score" else 0, -p["cited_by_count"], t)
    return sorted(targets, key=key)


def select_targets(targets, cfg, field="score"):
    by_count = target_order(targets, "cited_by_count")
    groups = {
        "total": by_count,
        "annual": sorted((t for t in by_count if targets[t]["annual"] is not None),
                         key=lambda t: -targets[t]["annual"]),
        "first": [t for t in by_count if targets[t]["position"] == "first"],
    }
    ranks = {t: {} for t in targets}
    direct = {}
    for name, order in groups.items():
        for i, t in enumerate(order, 1):
            ranks[t][name] = i
            if i <= cfg.direct_top_n:
                direct.setdefault(t, []).append(name)
    order = list(dict.fromkeys([*direct, *target_order(targets, field)]))
    return order[:cfg.target_count], direct, ranks


def rank_citing(citing, relations, field="V"):
    def key(pair):
        t, c = pair
        p, row = citing[c], relations[pair]
        similarity = row["cosine"] if row["cosine"] is not None else -2
        value = p["cited_by_count"] if field == "cited_by_count" else row[field]
        return (-(value if value is not None else -2), not p["pdf_url"], -similarity,
                -p["cited_by_count"], c, t)

    pool = sorted(relations, key=key)
    positions = Counter()
    ranks = {}
    for t, c in pool:
        positions[t] += 1
        ranks[t, c] = positions[t]
    return ranks


def select_citing(selected, citing, relations, cfg, field="V", *, previous=None, focus=None):
    ranks = rank_citing(citing, relations, field)
    selected_set = set(selected)
    pool = [k for k in ranks if k[0] in selected_set]
    groups = defaultdict(list)
    for t, c in pool:
        groups[t].append(c)
    active = {k: v for k, v in (previous or {}).items() if v != "shared"}
    used = Counter(t for t, c in active)
    seen = {c for t, c in (previous or {})}
    for t in selected:
        if len(seen) >= cfg.budget:
            break
        if (focus is None or t == focus) and groups[t] and seen.isdisjoint(groups[t]):
            c = groups[t][0]
            active[t, c] = "coverage"
            seen.add(c)
            used[t] += 1
    for t, c in pool:
        if len(seen) >= cfg.budget:
            break
        if (focus is None or t == focus) and c not in seen and used[t] < cfg.max_per_target:
            active[t, c] = "global"
            seen.add(c)
            used[t] += 1
    chosen = {k: active.get(k, "shared") for k in pool if k[1] in seen}
    return chosen, ranks
