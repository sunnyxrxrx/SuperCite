"""Sequential work scope and deterministic order of unread citation relations."""

import re
from time import monotonic

from citationclaw.app.investigation_tools import pair
from citationclaw.core.investigation_planner import percentiles

from .candidates import abstract_excerpt, named_title, named_works
from .goal_evidence import evidence_by_goal
from .scholar_evidence import positive_relations
from .budget import active as active_budget

SCHOLAR_BATCH_SIZE = 5


def ensure(condition, reason):
    if not condition:
        raise ValueError(reason)


GENERIC_ENTITIES = {"flowmatching", "rectifiedflow", "rectifiedflowmatching", "diffusion", "vocoder"}


def specific_match(hit):
    name = "".join(hit.get("name", "").casefold().replace("-", " ").split())
    return not hit.get("ambiguous") and name not in GENERIC_ENTITIES and any(
        m.get("match_type") in ("exact", "normalized") for m in hit.get("mentions", [])
    )


def rank_edges(edges, renowned=False):
    weights = (0.25, 0.30, 0.15, 0.30) if renowned else (0.45, 0.30, 0.15, 0.10)
    similarity = percentiles({r: e["cosine"] for r, e in edges.items() if e.get("cosine") is not None})
    citations = percentiles({r: e.get("cited_by_count") or 0 for r, e in edges.items()})
    for rid, edge in edges.items():
        matched = any(specific_match(m) for m in edge.get("entity_matches", []))
        signals = (similarity.get(rid, 0), int(matched), citations[rid], edge.get("H") or 0)
        names = ("semantic_percentile", "exact_contribution", "citation_percentile", "registry")
        edge["ranking_signals"] = dict(zip(names, signals))
        edge["queue_score"] = round(sum(w * s for w, s in zip(weights, signals)), 8)
    order = sorted(edges, key=lambda rid: (-edges[rid]["queue_score"], not edges[rid].get("has_pdf"), rid))
    for i, rid in enumerate(order, 1):
        edges[rid]["queue_rank"] = i
    return order


def deduplicate_order(order, edges, records):
    """Merge identical DOI or identical title with a matching first-author name."""
    index, parent, dois = {}, {}, {}

    def root(rid):
        while rid in parent:
            rid = parent[rid]
        return rid

    for rid in order:
        edge = edges[rid]
        meta = records.get((edge["target_id"], edge["id"]), {}).get("metadata", {})
        title = " ".join(re.findall(r"\w+", edge["title"].casefold()))
        authors = meta.get("authors") or []
        first = (authors[0].get("name") or "").casefold() if authors else ""
        author = tuple(sorted(re.findall(r"\w+", first)))
        doi = (meta.get("doi") or "").casefold().removeprefix("https://doi.org/")
        dois[rid] = doi
        keys = ([("doi", doi)] if doi else []) + ([("title_author", title, author)] if title and author else [])
        representative = rid
        for k in keys:
            if k in index:
                other = root(index[k])
                if other != representative:
                    parent[representative] = other
                    representative = other
            index[k] = representative
    groups = {}
    for rid in order:
        edges[rid].pop("duplicate_of", None)
        groups.setdefault(root(rid), []).append(rid)
    winners = set()
    for group in groups.values():
        winner = min(group, key=lambda rid: (
            dois[rid].startswith("10.48550/arxiv."), edges[rid]["queue_rank"]
        ))
        winners.add(winner)
        for rid in group:
            if rid != winner:
                edges[rid]["duplicate_of"] = winner
    return [rid for rid in order if rid in winners]


class WorkSchedule:
    def pending_scholars(self):
        target = self.schedule["active"]
        if not target or target in self.schedule.get("scholar_batches", {}):
            return []
        positive = positive_relations(self, target)
        if not positive:
            return []
        people = {}
        for person in self.candidates():
            key = person["key"]
            relations = [rid for rid in person["relations"] if rid in positive]
            if not relations or key in self.profiles:
                continue
            if key not in people and len(people) == SCHOLAR_BATCH_SIZE:
                continue
            entry = people.setdefault(key, dict(key=key, name=person["name"], relations=[]))
            entry["relations"] = list(dict.fromkeys([*entry["relations"], *relations]))
        return list(people.values())

    def scholar_verification_room(self, rounds):
        budget = active_budget.get()
        return (rounds >= 3 * self.reserve(self.schedule["active"]) + 3
                and not (budget and budget.exhausted()))

    def narrow_answered(self):
        checks = evidence_by_goal(self)
        return (bool(checks) and len(checks) == len(self.task.goals)
                and not self.task.overall_impact and not self.uncovered() and all(
                    g["status"] == "supported" and self.task.citation_checks[gid].work_names
                    for gid, g in checks.items()))

    def work_available(self, rounds):
        s = self.schedule
        if s["active"]:
            answered = self.narrow_answered()
            minimum = 3 * self.reserve(s["active"]) + 3
            has_verification = self.scholar_verification_room(rounds) and self.pending_scholars()
            if has_verification and (answered or rounds == minimum):
                return ["verify_scholars"]
            if rounds < minimum or answered:
                return ["close_work"]
            names = ["close_work"]
            if self.work_room(self.queue, rounds) or self.alternate_candidates(rounds):
                names.append("investigate_papers")
            if self.positions():
                names.append("inspect_evidence")
                if any(pair(self.rows[rid])[0] == s["active"] and pos.get("reference_match") == "confirmed"
                       and pos.get("expanded_text") for rid, pos in self.positions().values()):
                    names.append("review_evidence")
            if has_verification:
                names.append("verify_scholars")
            return names
        if not self.works and not self.filters and not self.seed and rounds >= 5:
            return ["discover_scholar"]
        if self.narrow_answered():
            return ["finish_investigation"]
        names = [] if self.required_next(rounds) else ["finish_investigation"]
        if rounds >= 4 and (self.slots() or (self.attempts and self.edges)):
            if self.works:
                names.append("inspect_candidates")
                if self.startable_works():
                    names.append("start_work")
            if not self.seed:
                names.append("discover_scholar")
        return names

    def startable_works(self):
        s = self.schedule
        return [
            tid for tid in self.works
            if not self.outside_named_scope(tid) and tid not in s["revisited"]
            and (tid in self.reasons or len(self.reasons) < self.task.target_limit)
            and (tid in self.sources or not self.task.fetch_target_limit
                 or len(self.sources) < self.task.fetch_target_limit)
            and (self.slots() or any(e["target_id"] == tid and e["id"] in self.attempts
                                    and rid not in self.rows for rid, e in self.edges.items()))
        ]

    def outside_named_scope(self, tid):
        checks = list(self.task.citation_checks.values())
        if (not checks or not all(check.work_names for check in checks)
                or len(checks) != len(self.task.goals) or self.task.coverage_topics or self.task.overall_impact):
            return False
        names = {*self.task.required_works, *(n for check in checks for n in check.work_names)}
        return not any(named_title(n, self.works[tid]["title"]) for n in names)

    def alternate_candidates(self, rounds):
        reserve = self.reserve(self.schedule["active"])
        if rounds < 3 * reserve + 3:
            return []
        effective = self.effective()
        return [
            rid for rid, row in self.rows.items()
            if pair(row)[0] == self.schedule["active"] and not self.is_effective(row)
            and (self.review_version(rid) or rid not in self.schedule["alternate_relations"])
            and len(effective | {pair(row)[1]}) + reserve <= self.task.paper_limit
        ]

    def review_version(self, rid):
        url = self.schedule["visit_lead"]
        if not url.startswith("https://") or url in self.schedule["alternate_urls"]:
            return None
        metadata = self.records.get(rid, {}).get("metadata", {})
        if url in {metadata.get("oa_pdf_url"), metadata.get("pdf_url")}:
            return url
        return None

    def work_coverage(self):
        judged = {pair(row)[0] for row in self.rows.values() if self.is_effective(row)}
        directions = self.schedule["coverage_plan"]
        required = {name: [h["id"] for h in info["hits"]]
                    for name, info in named_works(self).items() if info["required"]}
        return dict(
            directions={
                topic: dict(target_id=tid, covered=tid in judged)
                for topic, tid in directions.items()
            },
            required_works={
                name: dict(target_ids=ids, covered=bool(judged.intersection(ids)))
                for name, ids in required.items()
            },
            missing_topics=[topic for topic in self.task.coverage_topics if topic not in directions],
            missing_overview=self.task.overall_impact and not directions,
        )

    def uncovered(self):
        coverage = self.work_coverage()
        return [*(["主要研究方向尚未确定"] if coverage["missing_overview"] else []),
                *coverage["missing_topics"], *(
            name for group in ("directions", "required_works")
            for name, info in coverage[group].items() if not info["covered"]
        )]

    def required_next(self, rounds):
        if rounds < 4:
            return []
        coverage = self.work_coverage()
        ids = {item["target_id"] for item in coverage["directions"].values()
               if not item["covered"] and item["target_id"]}
        ids.update(tid for item in coverage["required_works"].values() if not item["covered"]
                   for tid in item["target_ids"])
        return [tid for tid in self.startable_works() if tid in ids and tid not in self.reasons]

    def reserve(self, current):
        coverage = self.work_coverage()
        pending = {
            x["target_id"] for x in coverage["directions"].values()
            if not x["covered"] and x["target_id"] and x["target_id"] != current
            and x["target_id"] not in self.schedule["closed"]
        }
        for info in coverage["required_works"].values():
            options = [tid for tid in info["target_ids"] if tid not in self.schedule["closed"]]
            if not info["covered"] and current not in options and options and not pending.intersection(options):
                pending.add(options[0])
        return len(pending)

    def work_room(self, docs, rounds, current=None):
        current = current or self.schedule["active"]
        reserve = self.reserve(current)
        # Starting performs collection in the same action. Each reserved work needs start/read/close.
        if rounds < 3 * reserve + 3:
            return []
        effective, attempted = self.effective(), set(self.attempts)
        result = []
        for rid in docs:
            _, citing = self.edge(rid)
            e, a = effective | {citing}, attempted | {citing}
            if len(e) + reserve <= self.task.paper_limit and len(a) + reserve <= self.task.attempt_cap:
                result.append(rid)
                effective, attempted = e, a
        return result

    def first_batch_picks(self, picks, count, rounds):
        first = picks[:count]
        target = self.schedule["active"]
        if (not first or target in self.schedule.get("first_reads", [])
                or any(pair(row)[0] == target for row in self.rows.values())
                or any((self.edges[r].get("H") or 0) >= 0.7 for r in first)):
            return first, None
        prefix = first[:-1]
        for rid in self.queue:
            if rid not in first and (self.edges[rid].get("H") or 0) >= 0.7:
                if len(self.work_room([*prefix, rid], rounds)) == len(first):
                    return [*prefix, rid], dict(
                        relation_id=rid, displaced_relation_id=first[-1],
                        title=self.edges[rid]["title"], queue_rank=self.edges[rid].get("queue_rank"),
                        registry_signal=self.edges[rid]["H"],
                    )
        return first, None

    def work_context(self, rounds):
        active = self.schedule["active"]
        source = self.sources.get(active, {})
        readable = self.work_room(self.queue, rounds) if active else []
        blocker = None
        if active and not readable:
            blocker = (
                "queue_empty" if not self.queue else
                "global_reading_budget" if not self.slots() else
                "budget_reserved_for_other_works"
            )
        return dict(
            current_id=active, closed={
                tid: {k: entry[k] for k in ("outcome", "reason", "unread_relations", "read_blocker")
                      if k in entry}
                for tid, entry in self.schedule["closed"].items()
            }, coverage=self.work_coverage(),
            reserved_works=self.reserve(active), readable_now=len(readable),
            no_support_batches=self.schedule["no_support_batches"],
            collection={k: source.get(k) for k in ("indexed_citation_count", "collected", "collection_stop")} if source else {},
            queue_length=len(self.queue),
            read_blocker=blocker,
            required_next=self.required_next(rounds) if not active else [],
            next_candidates=[self.queue_card(r) for r in readable[:10]],
            alternate_candidates=self.alternate_candidates(rounds),
            startable_targets=self.startable_works()[:15] if not active else [],
            scholar_verification=dict(
                candidates=self.pending_scholars() if active else [],
                available=bool(active and self.scholar_verification_room(rounds)),
                batch=self.schedule.get("scholar_batches", {}).get(active),
            ),
        )

    def queue_card(self, rid):
        edge = self.edges[rid]
        named = [m["name"] for m in edge.get("entity_matches", []) if specific_match(m)][:4]
        record = self.pool[3].get(self.edge(rid), {}).get("metadata", {})
        return dict(
            **{k: edge.get(k) for k in ("relation_id", "title", "year", "queue_score", "queue_rank",
                                       "ranking_signals", "has_pdf")},
            matching_names=named,
            abstract_excerpt=abstract_excerpt(record.get("abstract") or "", named)[:600],
        )

    def validate_start(self, a, rounds):
        s, tid = self.schedule, a.target_id
        ensure(not s["active"], "先结束当前代表作")
        ensure(tid in self.works, "请选择候选池中的作品ID")
        ensure(not self.outside_named_scope(tid), "请只调查该问题指定的作品")
        ensure(tid in self.startable_works() or (tid in s["closed"] and a.new_lead.startswith("https://")),
               "当前没有可分配给这篇作品的精读预算")
        required = self.required_next(rounds + 1)
        ensure(not required or tid in required, "先调查 work_scope.required_next 中尚未尝试的必查作品")
        if tid not in self.reasons:
            ensure(len(self.reasons) < self.task.target_limit, "目标作名额已用完")
        if tid not in self.sources and self.task.fetch_target_limit:
            ensure(len(self.sources) < self.task.fetch_target_limit, "可采集的目标作名额已用完")
        if tid in s["closed"]:
            ensure(tid not in s["revisited"] and a.new_lead.strip(), "回访必须有新线索，每篇最多一次")
            refs = self.positions()
            new_refs = set(refs) - set(s["closed"][tid]["seen_evidence"])
            has_version = a.new_lead.startswith("https://") and a.new_lead not in s["alternate_urls"] and any(
                pair(row)[0] == tid and a.new_lead == self.records.get(rid, {}).get("metadata", {}).get("oa_pdf_url")
                and a.new_lead != row.get("pdf_url") for rid, row in self.rows.items()
            )
            ensure(bool(set(a.based_on) & new_refs) or has_version,
                   "回访需要结束该作品后新增的证据ID，或记录里的未尝试公开版本")
        else:
            ensure(not a.new_lead, "只有回访需要 new_lead")
        plan = dict(s["coverage_plan"])
        if not self.reasons:
            plan = dict(a.coverage_plan)
            ensure(all(topic.strip() and (not work or work in self.works) for topic, work in plan.items()),
                   "覆盖计划只能引用候选池中的作品；找不到可以填空字符串")
            if self.task.coverage_topics:
                ensure(set(plan) == set(self.task.coverage_topics), "首次启动须列齐用户要求的方向")
            elif self.task.overall_impact:
                ensure(1 <= len(plan) <= 3, "总体影响调查须计划1至3个主要方向")
            else:
                ensure(not plan, "具体问题不需要额外规划方向")
        else:
            ensure(not a.coverage_plan, "只有首次启动时提交覆盖计划")
        ensure(set(a.topics) <= plan.keys(), "topics 必须来自调查方向计划")
        covered = self.work_coverage()["directions"]
        for topic in a.topics:
            if not covered.get(topic, {}).get("covered"):
                plan[topic] = tid
        ensure(rounds >= 3, "剩余轮数不足以精读、结束本篇和全局收尾")
        return plan

    async def start_work(self, a, rounds):
        plan = self.validate_start(a, rounds)
        s, tid = self.schedule, a.target_id
        if tid not in self.features:
            from .state import Fetch

            collection = await self.fetch(Fetch(reason=a.reason, target_ids=[tid]),
                                          collection_deadline=monotonic() + 120, retry_page=True)
        else:
            collection = {}
        if tid in s["closed"]:
            s["revisited"].append(tid)
            s["visit_lead"] = a.new_lead
        else:
            s["visit_lead"] = ""
        s.update(active=tid, coverage_plan=plan, no_support_batches=0, used_leads=[])
        self.reasons.setdefault(tid, a.reason)
        self.selected = list(self.reasons)
        edges = {r: e for r, e in self.edges.items() if e["target_id"] == tid}
        order = rank_edges(edges, self.task.prioritize_renowned)
        self.queue = [r for r in deduplicate_order(order, edges, self.pool[3]) if r not in self.rows]
        return dict(target_id=tid, ordered_candidates=len(self.queue),
                    collection=collection.get("results", []), issues=collection.get("issues", []))

    def validate_close(self, a):
        s, tid = self.schedule, self.schedule["active"]
        ensure(tid, "没有正在调查的作品")
        if a.outcome == "answered":
            goals = [g for g in evidence_by_goal(self).values() if tid in g["works"]]
            ensure(all(g["works"][tid]["status"] == "supported" for g in goals),
                   "当前作品仍缺调查所需的证据，不能按已回答结束")
            ensure(any(pair(r)[0] == tid and self.is_effective(r) for r in self.rows.values()),
                   "没有有效正文证据，不能按已回答结束")
        return tid

    def close_work(self, a, rounds=None):
        s = self.schedule
        tid = self.validate_close(a)
        scope = self.work_context(self.task.rounds if rounds is None else rounds)
        entry = dict(outcome=a.outcome, reason=a.reason, seen_evidence=list(self.positions()),
                     unread_relations=scope["queue_length"], read_blocker=scope["read_blocker"])
        pending = self.pending_scholars()
        if pending:
            entry["scholar_verification_skip"] = "budget"
        elif not scope["scholar_verification"]["batch"] and positive_relations(self, tid):
            entry["scholar_verification_skip"] = "no_pending_candidates"
        s["closed"][tid] = entry
        s.update(active=None, no_support_batches=0, visit_lead="")
        self.queue = []
        return dict(target_id=tid, **{k: v for k, v in entry.items() if k != "seen_evidence"})

    def support_keys(self):
        tid = self.schedule["active"]
        checks = evidence_by_goal(self)
        if not any(tid in goal["works"] for goal in checks.values()):
            return {
                (pair(row)[1], desc.get("purpose"), desc.get("sentiment"))
                for row in self.rows.values() if pair(row)[0] == tid and self.is_effective(row)
                for desc in row.get("Citation_Descriptions") or []
                if desc.get("impact") not in (None, "未知") and (
                    desc.get("purpose") in ("方法采用", "方法扩展", "实验比较", "资源复用", "评测协议")
                    or desc.get("sentiment") == "正面")
            }
        return {
            (goal_id, purpose, support["papers"])
            for goal_id, goal in checks.items()
            for work in [goal["works"].get(tid, {})]
            for purpose, support in work.get("support", {}).items()
            if support["papers"]
        }
