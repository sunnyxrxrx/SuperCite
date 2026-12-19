"""Object-scoped operations. All writes are owned by the supervisor's run directory."""

from collections import Counter
from itertools import islice, zip_longest
from pathlib import Path

from citationclaw.app.investigation_tools import InvestigationTools, lines, write, pair
from citationclaw.core.citation_impact import has_explicit_evaluation
from citationclaw.core.investigation import rank_candidates, materialize, work_key
from citationclaw.core.pipeline_adapter import PipelineAdapter
from . import candidates
from .scholar_evidence import eligible_relations
from citationclaw.core import scholar_investigation
from .state import LOW_YIELD_BATCH_LIMIT
from .work_schedule import WorkSchedule


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Runtime(WorkSchedule, InvestigationTools):
    verify_citation_evidence = True

    def __init__(self, executor, config, output, cfg, task, seed=None, fresh=False, sequential=False):
        super().__init__(executor, config, output, cfg, fresh)
        self.task, self.seed = task, seed
        self.author = seed["author"] if seed else {"name": task.name}
        self.works, self.cards, self.edges, self.features = {}, {}, {}, {}
        self.reasons, self.versions, self.attempts = {}, {}, []
        self.queue = []
        self.filters = []
        self.schedule = (dict(active=None, coverage_plan={}, closed={}, revisited=[],
                              alternate_urls=[], alternate_relations=[], visit_lead="", no_support_batches=0)
                         if sequential else None)
        if self.schedule:
            self.initialize_plan()
        self.refresh()

    def refresh(self):
        records = {}
        for key, source in self.sources.items():
            for row in PipelineAdapter().flatten_phase1_file(source["output_file"]):
                records[key, work_key(row["metadata"])] = row
        self.selected = list(self.reasons)
        self.choices = {pair(row): "agent" for row in self.rows.values()}
        self.pool = (
            (self.cards, {}, {self.edge(k): v for k, v in self.edges.items()}),
            {},
            self.sources,
            records,
            self.features,
        )

    def edge(self, rid):
        r = self.edges[rid]
        return r["target_id"], r["id"]

    def batch_plan(self, targets, choices):
        return dict(
            targets=[dict(self.cards[k], selection_reason=self.reasons[k]) for k in targets],
            citing_papers=list(dict.fromkeys(c for _, c in choices)),
            relations=[dict(target_id=k, citing_id=c) for k, c in choices],
        )

    def freeze(self, choices):
        folder = self.output / "phase1_5"
        folder.mkdir(exist_ok=True)
        plan = self.batch_plan(self.selected, choices)
        sources = materialize(self.pool, plan, folder, self.log)
        for name, obj in (
            ("investigation_plan", plan),
            ("collections", sources),
            ("profiles", self.features),
        ):
            write(folder / (name + ".json"), obj)
        return sources

    def positions(self):
        return {
            f"{rid}@{self.versions[rid]}:{x['evidence_id']}": (rid, x)
            for rid, row in self.rows.items()
            for x in row.get("Citation_Evidence") or []
            if x.get("evidence_id")
        }

    @staticmethod
    def is_effective(row):
        return not row.get("Is_Self_Citation") and any(
            pos.get("reference_match") == "confirmed"
            and pos.get("analysis_status") == "completed"
            and pos.get("sentence")
            and pos.get("evidence_id")
            and any(
                d.get("evidence_id") == pos["evidence_id"]
                and (d.get("impact") != "未知" or has_explicit_evaluation(d))
                for d in row.get("Citation_Descriptions") or []
            )
            for pos in row.get("Citation_Evidence") or []
        )

    def candidates(self):
        # Filter before grouping by author, so a verified profile cannot leak to
        # a different paper via the same byline during synthesis or export.
        eligible = eligible_relations(self)
        ids = [rid for rid in self.records if rid in eligible]
        if not ids:
            return []
        return scholar_investigation.select(
            [self.records[rid] for rid in ids], [self.rows[rid] for rid in ids], True, screened=True
        )

    def effective(self):
        """One distinct paper with at least one confirmed, analysed non-self citation."""
        return {pair(row)[1] for row in self.rows.values() if self.is_effective(row)}

    def slots(self):
        return max(
            0,
            min(
                self.task.paper_limit - len(self.effective()),
                self.task.attempt_cap - len(set(self.attempts)),
            ),
        )

    def check_budget(self, documents):
        docs = set(documents)
        require(
            len(self.effective() | docs) <= self.task.paper_limit,
            f"有效精读还可选{self.task.paper_limit - len(self.effective())}篇，删除备选项再提交",
        )
        require(
            len(set(self.attempts) | docs) <= self.task.attempt_cap,
            f"最多尝试{self.task.attempt_cap}篇不同论文，减少新论文数量或结束",
        )

    def available(self):
        names = ["finish_investigation"]
        room = self.slots() > 0
        more_targets = (
            not self.task.fetch_target_limit or len(self.sources) < self.task.fetch_target_limit
        )
        if not self.seed and room and more_targets:
            names.append("discover_scholar")
        if not self.works and not self.filters and not self.seed:
            return ["discover_scholar"]
        if self.works and room:
            if more_targets or self.edges.keys() - self.rows.keys():
                names.append("inspect_candidates")
            if more_targets or any(
                not src.get("complete") and (not self.task.per_target or src["collected"] < self.task.per_target)
                for src in self.sources.values()
            ):
                names.append("fetch_citations")
        if (
            room
            and self.edges.keys() - self.rows.keys()
            and self.sources.keys() <= self.features.keys()
        ):
            names.append("update_queue")
        if self.queue or self.rows:
            names.append("investigate_papers")
        if self.rows:
            if any(p["key"] not in self.profiles for p in self.candidates()):
                names.append("verify_scholars")
        return names

    async def fetch(self, a, **collection_options):
        require(set(a.target_ids) <= self.works.keys(), "unknown target")
        if self.task.fetch_target_limit:
            require(
                len(set(a.target_ids) | set(self.sources)) <= self.task.fetch_target_limit,
                "Target retrieval cap",
            )
        result = []
        dirty = []
        sample = {}
        for k in dict.fromkeys(a.target_ids):
            prev = self.sources.get(k)
            if prev and (prev["complete"] or (self.task.per_target and prev["collected"] >= self.task.per_target)):
                if k not in self.features:
                    dirty.append(prev)
                result.append(dict(target=k, issue="complete_or_capped"))
                continue
            result.append(
                await self.fetch_citations(self.works[k], list(self.works).index(k) + 1, a.limit,
                                           **collection_options)
            )
            dirty.append(self.sources[k])
        if dirty:
            self.refresh()
            scores, sample, _, _, features = await rank_candidates(
                dirty,
                self.output,
                self.config,
                self.cfg,
                self.cache / "phase1_5",
                self.log,
                signals_only=True,
                years=self.task.citing_years,
            )
            targets, citing, relations = scores
            self.features.update(features)
            for (k, c), rel in relations.items():
                prefix = "openalex:" if self.task.source == "openalex" else ""
                rid = prefix + k + "::" + prefix + c
                p = citing[c]
                self.edges[rid] = dict(
                    relation_id=rid,
                    entity_matches=rel["entity_matches"],
                    target_id=k,
                    id=c,
                    title=p["title"],
                    year=p["year"],
                    venue=p["venue"],
                    ccf_rank=p["ccf_rank"],
                    J=p["J"],
                    H=p["H"],
                    cited_by_count=p["cited_by_count"],
                    has_pdf=bool(p["pdf_url"]),
                    cosine=rel["cosine"],
                    entity_count=len(rel["entity_matches"]),
                )
            for k in targets:
                group = [x for x in self.edges.values() if x["target_id"] == k]
                self.cards[k].update(
                    fetched=self.sources[k]["collected"],
                    eligible=len(group),
                    scholar_hits=sum(x["H"] > 0 for x in group),
                    summary=targets[k].get("summary"),
                )
            self.refresh()
        by_target = {k: [] for k in a.target_ids}
        for rid, edge in self.edges.items():
            if edge["target_id"] in by_target and rid not in self.rows and edge["id"] not in self.attempts:
                by_target[edge["target_id"]].append(edge)
        preview = (edge for group in zip_longest(*by_target.values()) for edge in group if edge is not None)
        return dict(
            results=result,
            excluded_self=sample.get("excluded_self", []),
            issues=[r for r in result if r.get("issue")],
            summaries=[self.cards[k] for k in a.target_ids],
            sample=list(islice(preview, 12)),
        )

    def set_queue(self, a, check_only=False):
        require(set(a.relation_ids) <= self.edges.keys(), "unknown relation")
        # Preserve targets already investigated, replace unstarted selections.
        targets = {
            pair(row)[0]: self.reasons.get(pair(row)[0], a.reason) for row in self.rows.values()
        }
        for rid in a.relation_ids:
            key = self.edge(rid)[0]
            targets[key] = self.reasons.get(key, a.reason)
        require(
            0 < len(targets) <= self.task.target_limit and targets.keys() <= self.sources.keys(),
            f"已读和待查原作合计最多{self.task.target_limit}篇，请减少关系涉及的原作。",
        )
        require(all(v.strip() for v in targets.values()), "missing selection reasons")
        require(set(a.relation_ids) <= self.edges.keys(), "unknown relation")
        require(
            all(
                self.edge(r)[0] in targets and self.edge(r) not in self.choices
                for r in a.relation_ids
            ),
            "outside target list or already read",
        )
        self.check_budget(self.edge(r)[1] for r in a.relation_ids)
        if check_only:
            return
        self.reasons = targets
        self.selected = list(targets)
        self.queue = list(dict.fromkeys(a.relation_ids))
        return dict(selected=self.selected, queue=self.queue)

    def batch_keys(self, a, *, rounds=None):
        if a.alternate_relation:
            require(not a.relation_ids, "换版本时不能同时选择待精读论文")
            require(a.alternate_relation in self.rows, "unknown relation")
            if self.schedule:
                require(pair(self.rows[a.alternate_relation])[0] == self.schedule["active"],
                        "只能换查当前代表作的引用")
                require(a.alternate_relation in self.alternate_candidates(rounds or self.task.rounds),
                        "没有可换版本的关系或该关系已尝试过")
            return [pair(self.rows[a.alternate_relation])]
        require(self.queue, "empty queue")
        if self.schedule:
            picks = self.read_selection(a.relation_ids, rounds or self.task.rounds, a.count)
            if not self.trial_pending():
                require(
                    a.goal_ids and a.reason.strip() and a.expected_gain.strip(),
                    "追加阅读要提供目标 ID、跨作品选择理由和预期收益 expected_gain",
                )
            if self.schedule["no_support_batches"] >= LOW_YIELD_BATCH_LIMIT:
                from .goal_evidence import evidence_by_goal

                checks = evidence_by_goal(self)
                require(
                    any(
                        (
                            checks[g]["works"].get(self.schedule["active"], {}).get("status") == "open"
                            if g in checks
                            else g in self.schedule["plans"][self.schedule["active"]]["goal_ids"]
                            and not self.task.citation_checks
                        )
                        for g in a.goal_ids
                    ),
                    "低收益追加需指定仍有缺口的目标",
                )
                edge = self.edges[picks[0]]
                require(
                    a.lead.strip() and edge["relation_id"] in a.based_on,
                    f"连续 {LOW_YIELD_BATCH_LIMIT} 批未新增支持；如继续，须指出队首关系ID与尚未验证的具体线索",
                )
                require(
                    " ".join(a.lead.casefold().split()) not in self.schedule.get("used_leads", []),
                    "这个线索已用于继续精读，请提出不同线索或结束本篇",
                )
            return [self.edge(rid) for rid in picks]
        require(not a.relation_ids, "此调查模式使用 count 按队列精读")
        docs = list(dict.fromkeys(self.edge(r)[1] for r in self.queue))[: a.count]
        return [
            self.edge(r)
            for r in self.edges
            if self.edge(r)[0] in self.selected
            and self.edge(r)[1] in docs
            and self.edge(r) not in self.choices
        ]

    def read_selection(self, relation_ids, rounds, count):
        target = self.schedule["active"]
        room = self.work_room(self.queue, rounds, target)
        require(
            room, "当前作品不能常规追加，请选择 readable>0 的其他作品或指定 alternate_relation 换版本"
        )
        window = self.read_window(self.queue, room, target)
        if not getattr(self.config, "read_window_enabled", True):
            require(not relation_ids, "按队列精读时不接受 relation_ids")
            return window if self.trial_pending() else window[:count]
        picks = set(relation_ids)
        require(picks and len(picks) == len(relation_ids), "relation_ids 必须非空且不能重复")
        require(picks <= set(window), "relation_ids 只能选当前作品 next_candidates 中的关系")
        limit = min(len(room), len(window))
        require(len(picks) <= limit, f"当前批次最多选 {limit} 篇")
        if self.trial_pending():
            require(len(picks) == limit, f"首批试读须选 {limit} 篇")
        return [rid for rid in window if rid in picks]

    async def execute(self, name, a, *, batch_keys=None, rounds=None):
        if name == "plan_investigation":
            return self.make_plan(a, rounds + 1, commit=True)
        if name == "start_work":
            return await self.start_work(a, self.task.rounds if rounds is None else rounds)
        if name == "close_work":
            return self.close_work(a, rounds)
        if name == "discover_scholar":
            return await candidates.discover(self, a.alias)
        if name == "inspect_candidates":
            return candidates.query(self, a)
        if name == "fetch_citations":
            return await self.fetch(a)
        if name == "update_queue":
            return self.set_queue(a)
        if name == "investigate_papers":
            keys = batch_keys if batch_keys is not None else self.batch_keys(a)
            before = self.support_keys() if self.schedule else set()
            if a.alternate_relation:
                old = self.rows[a.alternate_relation]
                url = self.review_version(a.alternate_relation) if self.schedule else None
                result = await self.try_alternate(a.alternate_relation, preferred_url=url,
                                                  excluded=self.schedule["alternate_urls"] if self.schedule else ())
                if self.schedule:
                    self.schedule["alternate_relations"].append(a.alternate_relation)
                    if tried := result.get("alternate_url"):
                        self.schedule["alternate_urls"].append(tried)
                if old is self.rows[a.alternate_relation]:
                    failure = {"issue": "alternative_unavailable"}
                    if batch := result.get("batch"):
                        rows = lines(self.folder / batch / "scholar_citing_desc.jsonl")
                        failure.update(batch=batch, issues=result["issues"],
                                       items=[self.describe(a.alternate_relation, rows[0], batch)])
                    if self.schedule:
                        gain = dict(
                            target_id=self.schedule["active"],
                            new_support=[],
                            effective=0,
                            attempted=1,
                            failures=1,
                            alternate=True,
                            low_yield=self.schedule["no_support_batches"],
                        )
                        self.schedule["plans"][self.schedule["active"]]["batches"].append(gain)
                        failure["gain"] = gain
                    return failure
            else:
                if self.schedule:
                    accepted = set(keys)
                    self.queue = [r for r in self.queue if self.edge(r) not in accepted]
                result = await self.investigate_papers(dict.fromkeys(keys, "agent"))
                if not self.schedule:
                    self.queue = [r for r in self.queue if self.edge(r) not in self.choices]
            for rid in result["relations"]:
                self.versions[rid] = result["batch"]
            gain = {}
            if self.schedule:
                gained = self.support_keys() - before
                valid = sum(self.is_effective(self.rows[r]) for r in result["relations"])
                if not a.alternate_relation and a.lead.strip():
                    self.schedule.setdefault("used_leads", []).append(
                        " ".join(a.lead.casefold().split())
                    )
                if gained:
                    self.schedule["no_support_batches"] = 0
                elif valid and not a.alternate_relation:
                    self.schedule["no_support_batches"] += 1
                gain = dict(
                    target_id=self.schedule["active"],
                    new_support=sorted({g[1] + " · " + g[2] for g in gained}),
                    effective=valid,
                    attempted=len(result["relations"]),
                    failures=len(result["relations"]) - valid,
                    low_yield=self.schedule["no_support_batches"],
                    alternate=bool(a.alternate_relation),
                )
                self.schedule["plans"][self.schedule["active"]]["batches"].append(gain)
                self.store_active()
            return dict(
                items=[self.describe(r) for r in result["relations"]], issues=result["issues"], gain=gain,
                batch=result["batch"]
            )
        if name == "verify_scholars":
            if self.schedule:
                keys = [p["key"] for p in self.pending_scholars()]
                require(keys, "当前代表作没有可核验的合格引用署名作者")
                await self.verify_scholars(keys)
                return {k: self.profiles[k]["verification_status"] for k in keys if k in self.profiles}
            people = self.candidates()
            keys = set(a.keys) | {
                c["key"] for c in people if set(c["relations"]) & set(a.relation_ids)
            }
            require(
                set(a.relation_ids) <= self.rows.keys()
                and keys
                and keys <= {c["key"] for c in people},
                "no eligible authors",
            )
            await self.verify_scholars(keys)
            return {k: self.profiles[k]["verification_status"] for k in keys if k in self.profiles}
        raise ValueError("unsupported action")

    def describe(self, rid, row=None, batch=None):
        r = self.rows[rid] if row is None else row
        version = batch or self.versions[rid]
        item = dict(
            relation=rid,
            title=r["Paper_Title"],
            impact=r["Citation_Impact"],
            status=r["analysis_status"],
            location=r["location_status"],
            summary=[x.get("summary") for x in (r.get("Citation_Descriptions") or [])[:2]],
            positions=[f"{rid}@{version}:{p['evidence_id']}"
                       for p in r.get("Citation_Evidence") or [] if p.get("evidence_id")],
        )
        contexts = [p for p in r.get("Citation_Evidence") or [] if p.get("verification")]
        if contexts:
            item["verification"] = dict(Counter(p["verification"]["status"] for p in contexts))
            accepted = [p for p in contexts if p["verification"]["status"] in ("verified", "revised")]
            item["verified_evidence"] = [
                dict(id=f"{rid}@{version}:{p['evidence_id']}", quote=p["sentence"][:480],
                     page=p.get("page"), section=p.get("section"), locator=p.get("source_locator"),
                     verdict=p["verification"]["status"], reason=p["verification"]["reason"],
                     judgment=p["verification"].get("final"))
                for p in accepted[:3]
            ]
        if r["location_status"] == "pdf_unavailable" and r.get("PDF_Failure_Reasons"):
            item["pdf_failure"] = r["PDF_Failure_Reasons"][:400]
        return item
