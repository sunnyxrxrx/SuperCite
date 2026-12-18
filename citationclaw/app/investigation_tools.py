"""Domain operations for an indexed scholar investigation. No scheduling here."""
import json
import shutil
from dataclasses import replace
from pathlib import Path

from citationclaw.app.config_manager import DATA_DIR
from citationclaw.core import investigation_planner as planner
from citationclaw.core import scholar_investigation as scholars
from citationclaw.core import scholar_tiers
from citationclaw.core.citation_identity import index_work_id
from citationclaw.core.citation_impact import relation_summary
from citationclaw.core.citing_description_cache import CitingDescriptionCache
from citationclaw.core.investigation import materialize, rank_candidates, work_key
from citationclaw.core.investigation_report import export_plan, make_plan
from citationclaw.core.pipeline_adapter import PipelineAdapter
from citationclaw.skills.base import SkillContext
from citationclaw.skills.phase3_citation_extract import CitationExtractSkill


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines() if line]


def pair(row):
    return tuple(row[k].removeprefix("openalex:") for k in ("Target_Paper_ID", "Citing_Paper_ID"))


class InvestigationTools:
    def __init__(self, executor, config, output, cfg, fresh=False):
        self.executor, self.config, self.output, self.cfg = executor, config, output, cfg
        self.log = executor.log_manager.info
        self.folder = output / "agent"
        self.folder.mkdir(exist_ok=True)
        self.cache = output / "cache" if fresh else DATA_DIR / "cache"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.batch_cache = self.cache if fresh else None
        self.desc = CitingDescriptionCache(self.cache / ("citation_descriptions.json" if fresh
                                                        else "citing_description_cache.json"))
        self.ctx = SkillContext(config=config, log=self.log, cancel_check=lambda: executor.should_cancel)
        self.sources, self.records, self.rows, self.evidence = {}, {}, {}, {}
        self.metadata = {}
        self.profiles, self.choices, self.selected = {}, {}, []
        self.extra_candidates = {}
        self.expansion = {"triggered": False, "added_candidates": 0, "added_verified": 0,
                          "tiers_added": []}
        self.audit = []
        self.batch = 0
        self.pool = None

    async def fetch_citations(self, paper, index, count=None):
        key = work_key(paper)
        prev = self.sources.get(key)
        path = self.output / f"paper{index}_citing.jsonl"
        options = {}
        limit = self.config.max_citing_papers
        if prev:
            if prev["complete"] or (limit and prev["collected"] >= limit):
                raise ValueError("Collection already complete or capped")
            if limit:
                limit -= prev["collected"]
            existing = PipelineAdapter().flatten_phase1_file(path)
            options = dict(start_cursor=prev.get("next_cursor"), start_offset=prev.get("next_offset", 0),
                           exclude_ids={index_work_id(x["metadata"]) for x in existing})
        if count:
            limit = min(limit, count)
        dest = self.folder / path.name if prev else path
        result = await self.executor._run_skill(
            "phase1_citation_fetch", self.config, title=paper["title"], paper_id=index_work_id(paper),
            target_metadata=paper, planning=True, allow_partial=True, output_file=dest,
            max_papers=limit, **options)
        if result["cancelled"]:
            raise InterruptedError("Collection cancelled")
        changed = not prev or result["collected"] > 0
        if prev:
            with path.open("ab") as stream:
                stream.write(dest.read_bytes())
            result.update(output_file=str(path), collected=prev["collected"] + result["collected"],
                          max_papers=self.config.max_citing_papers)
        if prev:
            prev.update(result)  # Keep cached pool metadata current even on an empty last page.
        else:
            self.sources[key] = result
        if changed:
            self.pool = None
        return dict(target_id=key, collected=result["collected"], issue="partial_collection" if result.get("error") else None)

    async def rank_candidates(self):
        if self.pool is None:
            self.pool = await rank_candidates(list(self.sources.values()), self.output, self.config,
                                              self.cfg, self.cache / "phase1_5", self.log)
        if not self.selected:
            self.selected = planner.select_targets(self.pool[0][0], self.cfg)[0]
        return dict(**self.pool[1], selected=self.selected)

    @property
    def spent(self):
        return len({c for t, c in self.choices})

    def select_papers(self, count, focus=None):
        if focus is not None and focus not in self.selected:
            raise ValueError("Unknown target")
        if count <= 0:
            return {}
        _, citing, relations = self.pool[0]
        cfg = replace(self.cfg, budget=min(self.cfg.budget, self.spent + count))
        chosen, _ = planner.select_citing(self.selected, citing, relations, cfg,
                                          previous=self.choices, focus=focus)
        return {k: v for k, v in chosen.items() if k not in self.choices}

    def batch_plan(self, targets, choices):
        return make_plan(*self.pool[0], self.cfg, executed=(targets, choices))[0]

    async def investigate_papers(self, choices, *, alternate=None):
        if (not choices or not choices.keys() <= self.pool[0][2].keys()
                or any(t not in self.selected for t, c in choices)):
            raise ValueError("Invalid relation IDs")
        if alternate and (len(choices) != 1 or not choices.keys() <= self.choices.keys()):
            raise ValueError("Invalid relation IDs")
        if alternate is None and self.choices.keys() & choices.keys():
            raise ValueError("Already investigated")
        if len({c for t, c in self.choices.keys() | choices.keys()}) > self.cfg.budget:
            raise ValueError("Paper budget exceeded")
        self.batch += 1
        dest = self.folder / f"batch-{self.batch:03}"
        dest.mkdir(exist_ok=True)
        targets = [t for t in self.selected if any(k[0] == t for k in choices)]
        plan = self.batch_plan(targets, choices)
        write(dest / "selection.json", plan)
        sources = materialize(self.pool, plan, dest, self.log)
        files = [(Path(s["output_file"]), s["target_metadata"]["title"]) for s in sources]
        meta = {k: m for s in sources for m in [s["target_metadata"]] for k in (index_work_id(m), m["title"])}
        if alternate:
            for path, _ in files:
                items = lines(path)
                for item in items:
                    item["metadata"].update(pdf_url=alternate, oa_pdf_url=alternate)
                scholars.dump_lines(path, items)
        try:
            result = await self.executor.read_citation_batch(
                files, dest, "scholar", self.config, [title for _, title in files], meta,
                dest / "cache" if alternate else self.batch_cache, None if alternate else self.desc)
        finally:
            await self.desc.flush()
        if not result:
            raise RuntimeError("No citation batch returned")
        prepared, pdf, desc = result
        metadata = lines(Path(prepared["output_file"]))
        rows = lines(desc)
        records = lines(Path(pdf["output_file"]))
        sides = lines(desc.with_suffix(".evidence.jsonl"))
        ids = [r["Citation_Relation_ID"] for r in rows]
        if (ids != [r["relation_id"] for r in metadata] or ids != [r["relation_id"] for r in records] or ids != [r["relation_id"] for r in sides]
                or len(set(ids)) != len(choices) or len(rows) != len(choices)
                or {pair(r) for r in rows} != choices.keys()):
            raise ValueError("Batch does not match requested relations")
        for rid, row, record, side, raw in zip(ids, rows, records, sides, metadata, strict=True):
            if alternate and not row.get("Citation_Descriptions"):
                continue
            self.metadata[rid] = raw
            self.records[rid], self.rows[rid], self.evidence[rid] = record, row, side
        self.choices.update(choices)
        return dict(relations=ids, evidence_ids=[[r["Citation_Relation_ID"], dest.name, x["evidence_id"]] for r in rows
                    for x in r.get("Citation_Descriptions") or [] if x.get("evidence_id")], batch=dest.name,
                    issues={rid: r["location_status"] for rid, r in zip(ids, rows)
                            if not r.get("Citation_Descriptions")})

    async def try_alternate(self, rid):
        from citationclaw.core.openalex_client import OpenAlexClient

        meta = self.records[rid]["metadata"]
        tried = {meta.get("pdf_url"), self.rows[rid].get("pdf_url")}
        urls = [meta.get("oa_pdf_url")]
        if meta.get("openalex_id"):
            client = OpenAlexClient(api_key=self.config.openalex_api_key)
            try:
                urls.extend(await client.get_public_pdf_urls(meta["openalex_id"]))
            finally:
                await client.close()
        url = next((u for u in urls if u and u.startswith("https://") and u not in tried), None)
        if not url:
            return dict(relation_id=rid, issue="no_alternative")
        key = pair(self.rows[rid])
        return await self.investigate_papers({key: self.choices[key]}, alternate=url)

    def candidates(self):
        base = scholars.select(list(self.records.values()), list(self.rows.values()), True)
        if not self.extra_candidates:
            return base
        seen = {c["key"] for c in base}
        return base + [c for k, c in self.extra_candidates.items() if k not in seen]

    def _excluded_people(self, candidates):
        """扩展候选要排除的身份：已调查/待调查候选、以及代表作目标作者本人。"""
        ids, names = set(), set()
        for person in [*candidates, *self.profiles.values()]:
            for field in ("openalex_id", "orcid"):
                if person.get(field):
                    ids.add(scholars.bare(person[field]))
            if person.get("name"):
                names.add(scholars.identity_name(person["name"]))
        output = getattr(self, "output", None)
        selection = output / "selected_publications.json" if output is not None else None
        if selection is not None and selection.is_file():
            try:
                data = json.loads(selection.read_text(encoding="utf8"))
                for work in data.get("selected_publications") or []:
                    for author in work.get("authors") or []:
                        if author.get("name"):
                            names.add(scholars.identity_name(author["name"]))
                        for field in ("openalex_id", "orcid"):
                            if author.get(field):
                                ids.add(scholars.bare(author[field]))
            except (OSError, ValueError, TypeError):
                pass
        return ids, names

    def _diversity_report(self):
        verified = [p for p in self.profiles.values()
                    if p.get("verification_status") == "verified"]
        rules = scholar_tiers.diversity_rules()
        report = scholar_tiers.diversity(
            [scholar_tiers.profile_tier(p) for p in verified], rules["dominance_threshold"])
        return report, rules

    async def expand_diversity(self, force=False):
        """首轮已核验层级单一/被垄断时，对扩展候选池做一轮定向补查并纳入主流程。"""
        if self.expansion["triggered"]:
            return False
        report, rules = self._diversity_report()
        if not report["total"] or not rules.get("enabled", True):
            return False
        if report["verdict"] not in ("single_tier", "dominated", "insufficient"):
            return False
        candidates = self.candidates()
        if not force and any(c["key"] not in self.profiles for c in candidates):
            return False
        limit = int(rules["max_extra_candidates"])
        extra = scholars.select_expansion(
            list(self.records.values()), list(self.rows.values()),
            {c["key"] for c in candidates}, True,
            limit=limit, min_h=int(rules["min_h_index"]))
        source_note = "已精读关系"
        # 精读关系候选池往往已被首轮榨干；补充已抓取施引作品的第一/末位作者（OpenAlex h-index）。
        broad = []
        if getattr(self, "output", None) is not None:
            exclude_ids, exclude_names = self._excluded_people(candidates)
            try:
                broad = await scholars.select_citing_works_expansion(
                    self.output, exclude_ids=exclude_ids, exclude_names=exclude_names,
                    limit=limit, min_h=int(rules["min_h_index"]),
                    api_key=getattr(getattr(self, "config", None), "openalex_api_key", None))
            except Exception as error:
                self.log(f"[学者核验] 施引作品候选扩展失败：{error}")
                broad = []
        if broad:
            extra = scholars.merge_expansion_candidates(broad, extra, limit=limit)
            source_note = "已抓取施引作品作者与已精读关系"
        if not extra:
            self.expansion["triggered"] = True
            return False
        before = set(report["counts"])
        dest = self.folder / f"verification-{len(self.audit)+1}"
        self.log(f"[学者核验] 首轮层级结构 {report['verdict']}（最高层 {report['dominant']} "
                 f"{report['dominant_share']:.0%}），从{source_note}定向补查 {len(extra)} 位作者")
        profiles, stats = await scholars.investigate(
            extra, self.ctx, dest, self.cache / "verified_authors_v1",
            focus=scholar_tiers.focus_hint(report))
        self.audit.append((lines(dest / "search_evidence.jsonl"), stats))
        self.profiles.update({p["key"]: p for p in profiles})
        self.extra_candidates.update({c["key"]: c for c in extra})
        after = {scholar_tiers.profile_tier(p) for p in self.profiles.values()
                 if p.get("verification_status") == "verified"}
        self.expansion.update(
            triggered=True, added_candidates=len(extra),
            added_verified=sum(p.get("verification_status") == "verified" for p in profiles),
            tiers_added=sorted(after - before))
        self.log(f"[学者核验] 结构补查：新增候选 {len(extra)} 位，新增已核验 "
                 f"{self.expansion['added_verified']} 位，补充层级 "
                 f"{'、'.join(self.expansion['tiers_added']) or '无'}")
        return bool(self.expansion["tiers_added"])

    async def verify_scholars(self, keys=None, relation_id=None):
        pending = [c for c in self.candidates() if c["key"] not in self.profiles
                   and (keys is None or c["key"] in keys)
                   and (relation_id is None or relation_id in c["relations"])]
        if not pending:
            return {}
        dest = self.folder / f"verification-{len(self.audit)+1}"
        profiles, stats = await scholars.investigate(pending, self.ctx, dest, self.cache / "verified_authors_v1")
        self.profiles.update({p["key"]: p for p in profiles})
        self.audit.append((lines(dest / "search_evidence.jsonl"), stats))
        await self.expand_diversity()
        return dict(stats, keys=[p["key"] for p in profiles])

    async def review_evidence(self, rid, eid, reason):
        row = self.rows[rid]
        old = next(x for x in row["Citation_Evidence"] if x.get("evidence_id") == eid)
        if old.get("reference_match") != "confirmed" or not old.get("expanded_text"):
            raise ValueError("No confirmed local context")
        meta = row["Target_Metadata"]
        profile = dict(summary=meta.get("contribution_summary"), contributions=meta.get("contributions") or [])
        item = dict(old, _impact_input=(profile, self.records[rid]["metadata"].get("abstract")))
        skill = CitationExtractSkill()
        items = await skill._llm_extract(self.ctx, None, self.config.dashboard_model or self.config.openai_model,
                                         row["Paper_Title"], row["Citing_Paper"], [item], review_reason=reason)
        item.pop("_impact_input", None)
        write(self.folder / f"review-{len(list(self.folder.glob('review-*.json')))+1}.json",
              dict(relation_id=rid, before=old, after=item, result=items))
        if (not items or len(items) != 1 or items[0].get("evidence_id") != eid
                or item.get("analysis_status") != "completed"):
            return dict(issue="unresolved", relation_id=rid, evidence_ids=[eid])
        judgments = [x for x in row.get("Citation_Descriptions") or [] if x.get("evidence_id") != eid] + items
        description = "\n".join(skill._format_output(x) for x in judgments)
        impact = relation_summary(judgments)
        old.update(item)
        states = {x.get("analysis_status") for x in row["Citation_Evidence"]}
        status = next((s for s in ("analysis_failed", "insufficient_context") if s in states), "completed")
        row.update(Citation_Descriptions=judgments, Citation_Impact=impact,
                   analysis_status=status, citing_desc_source="pdf",
                   Citing_Description=description)
        self.evidence[rid].update(contexts=row["Citation_Evidence"], paragraphs=judgments,
                                  impact=row["Citation_Impact"], analysis_status=status,
                                  description=row["Citing_Description"], status="pdf")
        return dict(relation_id=rid, evidence_ids=[eid], impact=row["Citation_Impact"])

    def freeze(self, choices):
        folder = self.output / "phase1_5"
        plan = export_plan(folder, self.cfg, *self.pool[0], self.pool[1], executed=(self.selected, choices))
        sources = materialize(self.pool, plan, folder, self.log)
        write(folder / "collections.json", sources)
        return sources

    async def generate_report(self):
        if {pair(row) for row in self.rows.values()} != self.choices.keys():
            raise ValueError("Executed scope mismatch")
        sources = self.freeze(self.choices)
        if not self.rows:
            return dict(relations=0)
        out = self.output
        await self.expand_diversity(force=True)
        candidates = self.candidates()
        profiles = [dict(self.profiles[c["key"]], relations=c["relations"])
                    for c in candidates if c["key"] in self.profiles]
        extra_profiles = [p for p in profiles
                          if p["verification_status"] == "verified" and not p.get("relations")]
        directory = out / "phase4"
        directory.mkdir(exist_ok=True)
        scholars.dump_lines(directory / "candidates.jsonl", candidates)
        audit = [item for group, stats in self.audit for item in group]
        scholars.save_results(directory, candidates, profiles, audit,
                              sum(stats["elapsed_seconds"] for _, stats in self.audit),
                              self.expansion if self.expansion["triggered"] else None)
        rows, records = list(self.rows.values()), list(self.records.values())
        scholars.attach(rows, records, profiles)
        scholars.dump_lines(out / "phase2_metadata.jsonl", self.metadata.values())
        scholars.dump_lines(out / "phase2_pdf_authors.jsonl", records)
        scholars.dump_lines(out / "scholar_citing_desc.jsonl", rows)
        scholars.dump_lines(out / "scholar_citing_desc.evidence.jsonl", self.evidence.values())
        merged = out / "merged_authors.jsonl"
        scholars.dump_lines(merged, ({str(i): row} for i, row in enumerate(rows, 1)))
        excel = out / "scholar_results.xlsx"
        await self.executor._run_skill("phase4_export", self.config, input_file=merged,
                                       excel_output=excel, json_output=out / "scholar_results.json",
                                       extra_profiles=extra_profiles)
        sheet = out / "scholar_results_with_citing_desc.xlsx"
        shutil.copyfile(excel, sheet)
        all_file = excel.with_stem(excel.stem + "_all_renowned_scholar")
        top = excel.with_stem(excel.stem + "_top-tier_scholar")
        targets = [s["target_metadata"] for s in sources]
        await self.executor._run_skill(
            "phase5_report_generate", self.config, citing_desc_excel=sheet,
            renowned_all_xlsx=all_file, renowned_top_xlsx=top, output_html=out / "scholar_dashboard.html",
            canonical_titles=[m["title"] for m in targets], target_works=targets,
            source_collections=sources, skip_predictions=True,
            extra_profiles=extra_profiles,
            download_filenames=dict(excel=sheet.as_posix(), all_renowned=all_file.as_posix(),
                                    top_renowned=top.as_posix()),
            skip_citing_analysis=self.config.dashboard_skip_citing_analysis)
        return dict(relations=len(rows), scholars=len(profiles))
