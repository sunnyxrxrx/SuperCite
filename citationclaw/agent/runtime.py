"""Object-scoped operations. All writes are owned by the supervisor's run directory."""

from collections import Counter
from pathlib import Path

from citationclaw.app.investigation_tools import InvestigationTools, write, pair
from citationclaw.core.investigation import rank_candidates, materialize, work_key
from citationclaw.core.pipeline_adapter import PipelineAdapter
from . import candidates


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Runtime(InvestigationTools):
    def __init__(self, executor, config, output, cfg, task, seed=None, fresh=False):
        super().__init__(executor, config, output, cfg, fresh)
        self.task, self.seed = task, seed
        self.author = seed["author"] if seed else {"name": task.name}
        self.works, self.cards, self.edges, self.features = {}, {}, {}, {}
        self.reasons, self.versions, self.attempts = {}, {}, []
        self.queue = []
        self.filters = []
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

    def available(self):
        names = ["finish_investigation"]
        if not self.seed:
            names.append("discover_scholar")
        if not self.works and not self.filters and not self.seed:
            return ["discover_scholar"]
        if self.works:
            names += ["inspect_candidates", "fetch_citations"]
        if self.sources and self.sources.keys() <= self.features.keys():
            names.append("update_queue")
        if self.queue or self.rows:
            names.append("investigate_papers")
        if self.rows:
            names += ["inspect_evidence", "verify_scholars"]
        if self.positions():
            names.append("review_evidence")
        return names

    async def fetch(self, a):
        require(set(a.target_ids) <= self.works.keys(), "unknown target")
        if self.task.fetch_target_limit:
            require(
                len(set(a.target_ids) | set(self.sources)) <= self.task.fetch_target_limit,
                "Target retrieval cap",
            )
        result = []
        dirty = []
        for k in dict.fromkeys(a.target_ids):
            prev = self.sources.get(k)
            if prev and (prev["complete"] or prev["collected"] >= self.task.per_target):
                if k not in self.features:
                    dirty.append(prev)
                result.append(dict(target=k, issue="complete_or_capped"))
                continue
            result.append(await self.fetch_citations(self.works[k], list(self.works).index(k) + 1, a.limit))
            dirty.append(self.sources[k])
        if dirty:
            self.refresh()
            scores, _, _, _, features = await rank_candidates(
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
        return dict(
            results=result,
            summaries=[self.cards[k] for k in a.target_ids],
            sample=[x for x in self.edges.values() if x["target_id"] in a.target_ids][:12],
        )

    def set_queue(self, a, check_only=False):
        require(set(a.relation_ids) <= self.edges.keys(), "unknown relation")
        if not a.targets:
            a.targets = {
                **self.reasons,
                **{self.edge(r)[0]: self.reasons.get(self.edge(r)[0], a.reason) for r in a.relation_ids},
            }
        require(
            0 < len(a.targets) <= self.task.target_limit and a.targets.keys() <= self.sources.keys(),
            f"targets只能从已采集原作{list(self.sources)}选取，最多{self.task.target_limit}篇。请保留relation_ids并删除targets字段。",
        )
        require(all(v.strip() for v in a.targets.values()), "missing selection reasons")
        require(set(a.relation_ids) <= self.edges.keys(), "unknown relation")
        require(
            all(self.edge(r)[0] in a.targets and self.edge(r) not in self.choices for r in a.relation_ids),
            "outside target list or already read",
        )
        require(
            len(set(self.attempts) | {self.edge(r)[1] for r in a.relation_ids}) <= self.task.paper_limit,
            "over paper budget",
        )
        if check_only:
            return
        self.reasons = a.targets
        self.selected = list(a.targets)
        self.queue = list(dict.fromkeys(a.relation_ids))
        return dict(selected=self.selected, queue=self.queue)

    def batch_keys(self, a):
        if a.alternate_relation:
            require(a.alternate_relation in self.rows, "unknown relation")
            return [pair(self.rows[a.alternate_relation])]
        require(self.queue, "empty queue")
        docs = list(dict.fromkeys(self.edge(r)[1] for r in self.queue))[: a.count]
        return [
            self.edge(r)
            for r in self.edges
            if self.edge(r)[0] in self.selected
            and self.edge(r)[1] in docs
            and self.edge(r) not in self.choices
        ]

    async def execute(self, name, a):
        if name == "discover_scholar":
            return await candidates.discover(self, a.alias)
        if name == "inspect_candidates":
            return candidates.query(self, a)
        if name == "fetch_citations":
            return await self.fetch(a)
        if name == "update_queue":
            return self.set_queue(a)
        if name == "investigate_papers":
            keys = self.batch_keys(a)
            if a.alternate_relation:
                old = self.rows[a.alternate_relation]
                result = await self.try_alternate(a.alternate_relation)
                if old is self.rows[a.alternate_relation]:
                    return dict(issue="alternative_unavailable")
            else:
                result = await self.investigate_papers(dict.fromkeys(keys, "agent"))
                self.queue = [r for r in self.queue if self.edge(r) not in self.choices]
            for rid in result["relations"]:
                self.versions[rid] = result["batch"]
            return dict(items=[self.describe(r) for r in result["relations"]], issues=result["issues"])
        if name == "review_evidence":
            require(a.evidence_id in self.positions(), "unknown position")
            rid, x = self.positions()[a.evidence_id]
            return await self.review_evidence(rid, x["evidence_id"], a.reason)
        if name == "inspect_evidence":
            index = {**self.evidence, **self.profiles, **{k: x for k, (_, x) in self.positions().items()}}
            require(set(a.ids) <= index.keys(), "unknown evidence")
            return {k: index[k] for k in a.ids}
        if name == "verify_scholars":
            people = self.candidates()
            keys = set(a.keys) | {c["key"] for c in people if set(c["relations"]) & set(a.relation_ids)}
            require(
                set(a.relation_ids) <= self.rows.keys() and keys and keys <= {c["key"] for c in people},
                "no eligible authors",
            )
            await self.verify_scholars(keys)
            return {k: self.profiles[k]["verification_status"] for k in keys if k in self.profiles}
        raise ValueError("unsupported action")

    def describe(self, rid):
        r = self.rows[rid]
        return dict(
            relation=rid,
            title=r["Paper_Title"],
            impact=r["Citation_Impact"],
            status=r["analysis_status"],
            location=r["location_status"],
            summary=[x.get("summary") for x in (r.get("Citation_Descriptions") or [])[:2]],
            positions=[k for k, (r, _) in self.positions().items() if r == rid],
        )
