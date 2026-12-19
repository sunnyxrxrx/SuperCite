"""Global work planning and deterministic order of unread citation relations."""

import re
from time import monotonic

from citationclaw.app.investigation_tools import pair
from citationclaw.core.investigation_planner import percentiles

from .candidates import abstract_excerpt, named_title, named_works
from .goal_evidence import evidence_by_goal, gain_keys
from .scholar_evidence import eligible_relations
from .budget import active as active_budget

SCHOLAR_BATCH_SIZE = 5


def ensure(condition, reason):
    if not condition:
        raise ValueError(reason)


GENERIC_ENTITIES = {"flowmatching", "rectifiedflow", "rectifiedflowmatching", "diffusion", "vocoder"}


def specific_match(hit):
    name = "".join(hit.get("name", "").casefold().replace("-", " ").split())
    return (
        bool(name)
        and not hit.get("ambiguous")
        and name not in GENERIC_ENTITIES
        and any(m.get("match_type") in ("exact", "normalized") for m in hit.get("mentions", []))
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
    order = sorted(
        edges, key=lambda rid: (-edges[rid]["queue_score"], not edges[rid].get("has_pdf"), rid)
    )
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
        keys = ([("doi", doi)] if doi else []) + (
            [("title_author", title, author)] if title and author else []
        )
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
        winner = min(
            group, key=lambda rid: (dois[rid].startswith("10.48550/arxiv."), edges[rid]["queue_rank"])
        )
        winners.add(winner)
        for rid in group:
            if rid != winner:
                edges[rid]["duplicate_of"] = winner
    return [rid for rid in order if rid in winners]


class WorkSchedule:
    def scholar_candidates(self, target, candidates=None):
        eligible = eligible_relations(self, target)
        if not eligible:
            return []
        return [dict(key=p["key"], name=p["name"], relations=relations)
                for p in (self.candidates() if candidates is None else candidates)
                if (relations := [rid for rid in p["relations"] if rid in eligible])]

    def pending_scholars(self, target=None, candidates=None):
        target = target or self.schedule["active"]
        if not target:
            return []
        previous = self.schedule.get("scholar_batches", {}).get(target, {}).get("candidates", [])
        failed = {person["key"] for person in previous if person["status"] == "failed"}
        if candidates is None:
            candidates = self.scholar_candidates(target)
        return [person for person in candidates
                if self.profiles.get(person["key"], {}).get("verification_status", "not_searched") == "not_searched"
                and person["key"] not in failed][:SCHOLAR_BATCH_SIZE]

    def scholar_verification_room(self, rounds):
        budget = active_budget.get()
        return rounds >= 2 and not (budget and budget.exhausted())

    def initialize_plan(self):
        """Restore per-work slots, including older single-queue checkpoints."""
        s = self.schedule
        if "plans" not in s:
            s.update(plans={}, skipped={}, first_reads=s.get("first_reads", []))
            s.setdefault("used_leads", [])
            for k, reason in self.reasons.items():
                s["plans"][k] = dict(
                    target_id=k,
                    reason=reason,
                    topics=[topic for topic, tid in s["coverage_plan"].items() if k == tid],
                    goal_ids=[],
                    trial=5,
                    batches=[],
                    queue=[],
                    used_leads=[],
                    no_support_batches=0,
                )
        self.store_active()

    def store_active(self):
        s = self.schedule
        if s["active"] in s["plans"]:
            s["plans"][s["active"]].update(
                queue=self.queue,
                **{k: s.get(k) for k in ("no_support_batches", "used_leads", "visit_lead")},
            )

    def focus(self, tid):
        s = self.schedule
        self.store_active()
        if tid == s["active"]:
            return
        s["active"] = tid
        entry = s["plans"].get(tid, {})
        self.queue = entry.get("queue", [])
        s.update(
            no_support_batches=entry.get("no_support_batches", 0),
            used_leads=entry.get("used_leads") or [],
            visit_lead=entry.get("visit_lead") or "",
        )

    def trial_pending(self):
        s = self.schedule
        return [k for k in s["plans"] if k not in s["first_reads"] and k not in s["closed"]]

    def plan_capacity(self, rounds):
        limit = min(self.task.target_limit, self.task.fetch_target_limit or self.task.target_limit)
        return max(0, min(limit - len(self.schedule["plans"]), self.slots(), (rounds - 2) // 2))

    def make_plan(self, action, rounds, commit=False):
        s = self.schedule
        ensure(not self.trial_pending(), "先完成已有试读")
        cap = self.plan_capacity(rounds)
        ids = {x.target_id for x in action.works}
        ensure(len(ids) == len(action.works) and len(ids) <= cap, f"本轮最多计划{cap}篇不同新作")
        candidates = set(self.startable_works()) - s["plans"].keys()
        ensure(ids <= candidates, "只能选择合格且未计划的作品 ID")
        topics = set(self.task.coverage_topics)
        covered = dict(s["coverage_plan"])
        valid = {f"G{i+1}" for i in range(len(self.task.goals))}
        for x in action.works:
            ensure(set(x.goal_ids) <= valid, "每篇需使用 G1 等目标 ID")
            for topic in x.topics:
                ensure(topic.strip(), "方向不能为空")
                if not covered.get(topic):
                    covered[topic] = x.target_id
        if self.task.overall_impact and not topics:
            ensure(
                1 <= len(covered) <= 4,
                f"总体影响需覆盖 1 到 4 个上位研究方向，实际提交了 {len(covered)} 个。"
                "请先合并细分主题，再让 works[].topics 复用同一组标签。"
                f"当前方向：{', '.join(sorted(covered)) or '未填写'}",
            )
        missing = {k for k in topics if not covered.get(k)}
        names = named_works(self)
        selected = ids | set(s["plans"])
        required = set()
        named_ids = {h["id"] for v in names.values() for h in v["hits"]}
        mandatory_ids = {h["id"] for v in names.values() if v["required"] for h in v["hits"]}
        for name, info in names.items():
            if any(x["id"] in selected for x in info["hits"]):
                continue
            removable = any(
                x.target_id not in named_ids
                and all(
                    any(y != x and topic in y.topics for y in action.works)
                    for topic in set(x.topics) & topics
                )
                for x in action.works
            )
            if candidates.intersection(h["id"] for h in info["hits"]) and (
                len(ids) < cap
                or removable
                or (info["required"] and any(x.target_id not in mandatory_ids for x in action.works))
            ):
                required.add(name)
            missing.add(name)
        ensure(not required, f"请纳入点名作品 {sorted(required)}")
        ensure(
            all(action.skipped.get(k, "").strip() or s["skipped"].get(k) for k in missing),
            f"以下未纳入项须在 skipped 逐项说明原因 {sorted(missing)}",
        )
        n = len(ids)
        base, extra = divmod(min(5 * n, self.slots()), n)
        # Give indivisible slots first to required works and requested directions.
        ordered = sorted(
            action.works,
            key=lambda x: (
                x.target_id not in mandatory_ids,
                not topics.intersection(x.topics),
                x.target_id not in named_ids,
            ),
        )
        plan = [dict(x.model_dump(), trial=base + int(i < extra)) for i, x in enumerate(ordered)]
        if commit:
            for item in plan:
                s["plans"][item["target_id"]] = dict(
                    item, queue=[], batches=[], used_leads=[], no_support_batches=0
                )
            s["coverage_plan"] = covered
            s["skipped"].update(action.skipped)
            for k in set(s["skipped"]) - missing:
                del s["skipped"][k]
        return dict(
            plan=plan, skipped=action.skipped, extra_budget=self.slots() - sum(x["trial"] for x in plan)
        )

    def work_available(self, rounds):
        s = self.schedule
        if rounds <= 1:
            return ["finish_investigation"]
        pending = self.trial_pending()
        if pending and self.slots():
            if any(k in self.reasons for k in pending):
                return ["investigate_papers"]
            if rounds >= 3:
                return ["start_work"]
        if not s["plans"]:
            if not self.works and not self.filters and not self.seed:
                return ["discover_scholar"] if rounds >= 5 else ["finish_investigation"]
            if self.plan_capacity(rounds) and self.startable_works():
                return ["plan_investigation", "inspect_candidates", "discover_scholar"]
            return ["finish_investigation"]
        scope = self.comparison(rounds)
        verify = any(x["verify"] for x in scope.values())
        names = ["finish_investigation"]
        if verify:
            names.append("verify_scholars")
        if not self.slots():
            return names
        if any(x["readable"] or x["alternate"] for x in scope.values()):
            names.append("investigate_papers")
        if self.reasons.keys() - s["closed"].keys():
            names.append("close_work")
        if self.plan_capacity(rounds) and set(self.startable_works()) - s["plans"].keys():
            names.extend(["plan_investigation", "inspect_candidates"])
        if self.revisitable() and rounds >= 3:
            names.append("start_work")
        return names

    def startable_works(self):
        s = self.schedule
        return [
            tid
            for tid in self.works
            if not self.outside_named_scope(tid)
            and tid not in s["revisited"]
            and (tid in self.reasons or len(self.reasons) < self.task.target_limit)
            and (
                tid in self.sources
                or not self.task.fetch_target_limit
                or len(self.sources) < self.task.fetch_target_limit
            )
            and (
                self.slots()
                or any(
                    e["target_id"] == tid and e["id"] in self.attempts and rid not in self.rows
                    for rid, e in self.edges.items()
                )
            )
        ]

    def outside_named_scope(self, tid):
        checks = list(self.task.citation_checks.values())
        if (
            not checks
            or not all(check.work_names for check in checks)
            or len(checks) != len(self.task.goals)
            or self.task.coverage_topics
            or self.task.overall_impact
        ):
            return False
        names = {*self.task.required_works, *(n for check in checks for n in check.work_names)}
        return not any(named_title(n, self.works[tid]["title"]) for n in names)

    def alternate_candidates(self, rounds, target=None):
        target = target or self.schedule["active"]
        if rounds < 2 or self.trial_pending():
            return []
        effective = self.effective()
        return [
            rid
            for rid, row in self.rows.items()
            if pair(row)[0] == target
            and not self.is_effective(row)
            and (self.review_version(rid) or rid not in self.schedule["alternate_relations"])
            and len(effective | {pair(row)[1]}) <= self.task.paper_limit
        ]

    def review_version(self, rid):
        tid = pair(self.rows[rid])[0]
        url = (
            self.schedule["visit_lead"]
            if tid == self.schedule["active"]
            else (self.schedule["plans"].get(tid, {}).get("visit_lead") or "")
        )
        if not url.startswith("https://") or url in self.schedule["alternate_urls"]:
            return None
        metadata = self.records.get(rid, {}).get("metadata", {})
        if url in {metadata.get("oa_pdf_url"), metadata.get("pdf_url")}:
            return url
        return None

    def work_coverage(self):
        judged = {pair(row)[0] for row in self.rows.values() if self.is_effective(row)}
        directions = dict(self.schedule["coverage_plan"])
        for tid, plan in self.schedule.get("plans", {}).items():
            if tid in judged:
                for topic in plan["topics"]:
                    if directions.get(topic) not in judged:
                        directions[topic] = tid
        required = {
            name: [h["id"] for h in info["hits"]]
            for name, info in named_works(self).items()
            if info["required"]
        }
        return dict(
            directions={
                topic: dict(target_id=tid, covered=tid in judged) for topic, tid in directions.items()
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
        return [
            *(["主要研究方向尚未确定"] if coverage["missing_overview"] else []),
            *coverage["missing_topics"],
            *(
                name
                for group in ("directions", "required_works")
                for name, info in coverage[group].items()
                if not info["covered"]
            ),
        ]

    def reserve(self, current):
        return sum(self.schedule["plans"][k]["trial"] for k in self.trial_pending() if k != current)

    def work_room(self, docs, rounds, current=None):
        current = current or self.schedule["active"]
        pending = self.trial_pending()
        if not current or (pending and current not in pending) or rounds <= 1:
            return []
        if docs and self.schedule["plans"][current]["no_support_batches"] >= 2:
            if not self.edges[docs[0]].get("ranking_signals", {}).get("exact_contribution"):
                return []
            docs = docs[:1]
        room = self.slots() - self.reserve(current)
        if pending:
            room = min(room, self.schedule["plans"][current]["trial"])
        return docs[: max(0, room)]

    def comparison(self, rounds):
        self.store_active()
        s = self.schedule
        checks = evidence_by_goal(self)
        all_scholar_candidates = self.candidates()
        result = {}
        for tid, p in s["plans"].items():
            status = (
                "closed"
                if tid in s["closed"]
                else (
                    "planned"
                    if tid not in self.reasons
                    else "active" if tid == s["active"] else "paused"
                )
            )
            rows = {r: v for r, v in self.rows.items() if pair(v)[0] == tid}
            ready = status in ("active", "paused")
            scholar_candidates = self.scholar_candidates(tid, all_scholar_candidates)
            queue = p["queue"] if ready else []
            room = self.work_room(queue, rounds, tid)
            leads = [
                dict(
                    relation_id=r,
                    title=row.get("Paper_Title"),
                    issue=row.get("location_status"),
                    tried=r in s["alternate_relations"],
                )
                for r, row in rows.items()
                if not self.is_effective(row)
                and self.edges.get(r, {}).get("ranking_signals", {}).get("exact_contribution")
            ]
            if (
                room
                and p["no_support_batches"] >= 2
                and checks
                and not any(
                    check["works"].get(tid, {}).get("status") == "open" for check in checks.values()
                )
            ):
                room = []
            result[tid] = dict(
                title=self.cards[tid]["title"],
                status=status,
                trial=p["trial"],
                topics=p["topics"],
                goal_ids=p["goal_ids"],
                effective=len({pair(row)[1] for row in rows.values() if self.is_effective(row)}),
                attempts=len({pair(row)[1] for row in rows.values()}),
                queue_length=len(queue),
                readable=len(room),
                low_yield=p["no_support_batches"],
                recent=p["batches"][-2:],
                support={
                    g: {u: v["papers"] for u, v in info["works"][tid]["support"].items()}
                    for g, info in checks.items()
                    if tid in info["works"]
                },
                next_candidates=[self.queue_card(r) for r in queue[:3]] if room else [],
                leads=leads,
                low_yield_lead=room[0] if room and p["no_support_batches"] >= 2 else None,
                alternate=(
                    self.alternate_candidates(rounds, tid) if ready and not self.trial_pending() else []
                ),
                verify=(
                    [x["name"] for x in self.pending_scholars(tid, scholar_candidates)]
                    if ready and self.scholar_verification_room(rounds)
                    else []
                ),
                scholars_not_searched=[p["name"] for p in scholar_candidates
                                       if self.profiles.get(p["key"], {}).get(
                                           "verification_status", "not_searched") == "not_searched"][:10],
            )
        return result

    def work_context(self, rounds):
        s = self.schedule
        works = self.comparison(rounds)
        return dict(
            current_id=s["active"],
            works=works,
            coverage=self.work_coverage(),
            trial_pending=self.trial_pending(),
            plan_capacity=self.plan_capacity(rounds),
            skipped=s["skipped"],
            uncovered=self.uncovered(),
            revisit=self.revisitable(),
            closed={
                k: {n: v for n, v in x.items() if n != "seen_evidence"} for k, x in s["closed"].items()
            },
            collection={
                k: {n: v.get(n) for n in ("indexed_citation_count", "collected", "collection_stop")}
                for k, v in self.sources.items()
            },
        )

    def first_batch_picks(self, picks, count, rounds):
        first = picks[:count]
        target = self.schedule["active"]
        if (
            not first
            or target in self.schedule.get("first_reads", [])
            or any(pair(row)[0] == target for row in self.rows.values())
            or any((self.edges[r].get("H") or 0) >= 0.7 for r in first)
        ):
            return first, None
        prefix = first[:-1]
        for rid in self.queue:
            if rid not in first and (self.edges[rid].get("H") or 0) >= 0.7:
                if len(self.work_room([*prefix, rid], rounds)) == len(first):
                    return [*prefix, rid], dict(
                        relation_id=rid,
                        displaced_relation_id=first[-1],
                        title=self.edges[rid]["title"],
                        queue_rank=self.edges[rid].get("queue_rank"),
                        registry_signal=self.edges[rid]["H"],
                    )
        return first, None

    def queue_card(self, rid):
        edge = self.edges[rid]
        named = [m["name"] for m in edge.get("entity_matches", []) if specific_match(m)][:4]
        record = self.pool[3].get(self.edge(rid), {}).get("metadata", {})
        return dict(
            **{
                k: edge.get(k)
                for k in (
                    "relation_id",
                    "title",
                    "year",
                    "queue_score",
                    "queue_rank",
                    "ranking_signals",
                    "has_pdf",
                )
            },
            matching_names=named,
            abstract_excerpt=abstract_excerpt(record.get("abstract") or "", named)[:600],
        )

    def revisitable(self):
        s = self.schedule
        refs = set(self.positions())
        result = {}
        for tid, entry in s["closed"].items():
            if tid in s["revisited"]:
                continue
            new_refs = sorted(refs - set(entry["seen_evidence"]))
            urls = [
                url
                for rid, row in self.rows.items()
                if pair(row)[0] == tid
                and (url := self.records.get(rid, {}).get("metadata", {}).get("oa_pdf_url"))
                and url.startswith("https://")
                and url != row.get("pdf_url")
                and url not in s["alternate_urls"]
            ]
            if new_refs or urls:
                result[tid] = dict(evidence=new_refs[:3], urls=urls[:3])
        return result

    def validate_start(self, a, rounds):
        s, tid = self.schedule, a.target_id
        ensure(tid in s["plans"], "请使用计划中的作品ID")
        ensure(
            tid in self.trial_pending() or tid in s["closed"] and not self.trial_pending(),
            "该作品已开始，请直接精读",
        )
        ensure(rounds >= 2, "须留精读和收尾轮次")
        if tid in s["closed"]:
            ensure(tid not in s["revisited"] and a.new_lead.strip(), "回访必须有新线索，每篇最多一次")
            refs = self.positions()
            new_refs = set(refs) - set(s["closed"][tid]["seen_evidence"])
            has_version = (
                a.new_lead.startswith("https://")
                and a.new_lead not in s["alternate_urls"]
                and any(
                    pair(row)[0] == tid
                    and a.new_lead == self.records.get(rid, {}).get("metadata", {}).get("oa_pdf_url")
                    and a.new_lead != row.get("pdf_url")
                    for rid, row in self.rows.items()
                )
            )
            ensure(
                bool(set(a.based_on) & new_refs) or has_version,
                "回访需要结束该作品后新增的证据ID，或记录里的未尝试公开版本",
            )
        else:
            ensure(not a.new_lead, "只有回访需要 new_lead")

    async def start_work(self, a, rounds):
        self.validate_start(a, rounds)
        s, tid = self.schedule, a.target_id
        if tid not in self.features:
            from .state import Fetch

            collection = await self.fetch(
                Fetch(reason=a.reason, target_ids=[tid]),
                collection_deadline=monotonic() + 120,
                retry_page=True,
            )
        else:
            collection = {}
        self.focus(tid)
        if tid in s["closed"]:
            del s["closed"][tid]
            s["revisited"].append(tid)
            s["visit_lead"] = a.new_lead
        else:
            s["visit_lead"] = ""

        self.reasons.setdefault(tid, a.reason)
        self.selected = list(self.reasons)
        edges = {r: e for r, e in self.edges.items() if e["target_id"] == tid}
        order = rank_edges(edges, self.task.prioritize_renowned)
        self.queue = [r for r in deduplicate_order(order, edges, self.pool[3]) if r not in self.rows]
        self.store_active()
        if not self.queue and not self.alternate_candidates(rounds, tid):
            s["closed"][tid] = dict(
                outcome="technical_block" if collection.get("issues") else "empty",
                reason="没有可读关系",
                seen_evidence=list(self.positions()),
                unread_relations=0,
            )
            self.focus(None)
        return dict(
            target_id=tid,
            ordered_candidates=len(self.queue),
            excluded_self=collection.get("excluded_self", []),
            collection=collection.get("results", []),
            issues=collection.get("issues", []),
        )

    def validate_close(self, a):
        s, tid = self.schedule, self.schedule["active"]
        ensure(tid, "没有正在调查的作品")
        if a.outcome == "answered":
            goals = [g for g in evidence_by_goal(self).values() if tid in g["works"]]
            ensure(
                all(g["works"][tid]["status"] == "supported" for g in goals),
                "当前作品仍缺调查所需的证据，不能按已回答结束",
            )
            ensure(
                any(pair(r)[0] == tid and self.is_effective(r) for r in self.rows.values()),
                "没有有效正文证据，不能按已回答结束",
            )
        return tid

    def close_work(self, a, rounds=None):
        s = self.schedule
        tid = self.validate_close(a)
        entry = dict(
            outcome=a.outcome,
            reason=a.reason,
            seen_evidence=list(self.positions()),
            unread_relations=len(self.queue),
            read_blocker=None,
        )
        if self.pending_scholars():
            entry["scholar_verification_skip"] = "work_closed"
        s["closed"][tid] = entry
        self.focus(None)
        return dict(target_id=tid, **{k: v for k, v in entry.items() if k != "seen_evidence"})

    def support_keys(self):
        return gain_keys(self, self.schedule["active"])
