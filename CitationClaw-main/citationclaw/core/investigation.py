"""Bridge indexed Phase 1 pages to the planner and filtered Phase 2 input."""
import asyncio
import hashlib
import json
from pathlib import Path

from . import investigation_planner as planner
from .academic_registry import AcademicRegistry
from .citation_identity import index_work_id
from .entity_matcher import EntityMatcher
from .investigation_report import export_plan, REASONS
from .pipeline_adapter import PipelineAdapter
from .self_citation import SelfCitationDetector


def work_key(meta):
    return index_work_id(meta).removeprefix("openalex:")


def as_work(meta):
    """Use the same scoring inputs as the OpenAlex pilot, retaining native index IDs."""
    authors = meta.get("authors") or []
    roles = []
    for i, author in enumerate(authors):
        position = author.get("author_position")
        if not position and meta.get("s2_id"):
            position = "first" if not i else "last" if i == len(authors)-1 else "middle"
        roles.append(dict(author={"id": str(author.get("openalex_id") or author.get("s2_id") or "")},
                          author_position=position, is_corresponding=author.get("is_corresponding")))
    pdf = meta.get("pdf_url") or ""
    if pdf.startswith("https://doi.org/"):
        pdf = ""
    return dict(id=work_key(meta), title=meta["title"], publication_year=meta.get("year"),
                target_author_index=meta.get("target_author_index"),
                cited_by_count=meta.get("cited_by_count") or 0, authorships=roles,
                doi=meta.get("doi"), abstract=meta.get("abstract") or "",
                primary_location=meta.get("primary_location"), best_oa_location={"pdf_url": pdf})


def registry_entry(meta, registry):
    candidates = []
    for author in meta.get("authors") or []:
        matches = registry.match_author(author)
        if matches:
            candidates.append(dict(name=author["name"], matches=matches))
    return dict(venue=registry.match_venue(meta), scholar_matches=candidates)


async def profiles(targets, config, cache, log):
    from openai import AsyncOpenAI
    from .http_utils import make_async_client
    from .paper_profiler import PROMPT, extract_profile, for_entity_matching

    model = config.openai_model
    cache.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(3)
    async with AsyncOpenAI(api_key=config.openai_api_key, base_url=config.openai_base_url,
                           http_client=make_async_client(timeout=60), max_retries=1) as client:
        async def one(t, w):
            title, abstract = w["title"], w["abstract"]
            if not abstract.strip():
                return t, dict(status="no_abstract")
            digest = hashlib.sha256(json.dumps([PROMPT, model, title, abstract]).encode()).hexdigest()
            path = cache / (digest+".json")
            if path.exists():
                profile = json.loads(path.read_text(encoding="utf8"))["profile"]
            else:
                async with sem:
                    try:
                        profile, _ = await extract_profile(client, model, title, abstract)
                    except Exception as exc:
                        log(f"Phase 1.5 · {t} 贡献提取失败 {type(exc).__name__}，保留语义评分")
                        return t, dict(status="error", error=type(exc).__name__)
                path.write_text(json.dumps(dict(profile=profile), ensure_ascii=False), encoding="utf8")
            return t, dict(status="ok", profile=for_entity_matching(profile))

        return dict(await asyncio.gather(*(one(t, w) for t, w in targets.items())))


import os

def similarities(docs, edges, cache=None):
    if not edges:
        return {}
    if os.getenv("CITATIONCLAW_SIMILARITY") == "tfidf":
        from sklearn.feature_extraction.text import TfidfVectorizer
        idx = {key: i for i, key in enumerate(docs)}
        matrix = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True).fit_transform(
            (row["title"] or "") + " " + (row.get("abstract") or "") for row in docs.values()
        )
        return {(t,c): round(float(matrix[idx[t]].multiply(matrix[idx[c]]).sum()), 6) for t,c in edges}
    try:
        from .specter_encoder import encode
    except ImportError as exc:
        raise RuntimeError("请运行 python -m pip install -e .[planning]") from exc
    models = Path(__file__).resolve().parents[2] / "model"
    if not all((models / name).is_dir() for name in ("specter2", "specter2_base")):
        raise RuntimeError("Phase 1.5 需要 model/specter2 和 model/specter2_base")
    if cache is None:
        vectors = encode(docs)
    else:
        import numpy as np
        cache.mkdir(exist_ok=True,parents=True)
        paths = {k: cache / (hashlib.sha256(json.dumps(
            ["specter2-v1", k, w["title"], w.get("abstract")]).encode()).hexdigest()+".npy")
            for k,w in docs.items()}
        vectors = {}
        for k,path in paths.items():
            if path.is_file():
                try:
                    vectors[k]=np.load(path,allow_pickle=False)
                except (OSError,ValueError,EOFError):
                    pass
        missing={k:w for k,w in docs.items() if k not in vectors}
        if missing:
            new=encode(missing)
            vectors.update(new)
            for k,vector in new.items():
                np.save(paths[k],vector,allow_pickle=False)
    return {(t, c): round(float(vectors[t] @ vectors[c]), 6) for t, c in edges}


def score(targets, citing, docs, edges, profiles_by_id, cfg, vector_cache=None, contexts=None):
    matchers = {}
    for t, row in targets.items():
        profile = profiles_by_id[t].get("profile") or {}
        row["summary"] = profile.get("summary")
        row["profile_status"] = profiles_by_id[t]["status"]
        matchers[t] = EntityMatcher(profile, row["title"])
    hits = {}
    for t, c in edges:
        matcher = matchers[t]
        hits[t, c] = dict(has_entities=bool(matcher.rules),
                          entity_matches=matcher.match(docs[c]["title"], docs[c]["abstract"],
                                                       (contexts or {}).get((t, c), ())))
    cosines = similarities(docs, edges, vector_cache) if vector_cache else similarities(docs, edges)
    if cfg is None:
        return targets, citing, {(t,c): dict(cosine=cosines[t,c], **hits[t,c]) for t,c in edges}
    targets = planner.score_papers(targets, cfg.target_weights, "A", "S")
    citing = planner.score_papers(citing, cfg.citing_weights, "H", "I")
    relations = planner.score_relations(edges, citing, cosines, hits, cfg)
    return planner.aggregate(targets, relations, cfg), citing, relations


async def rank_candidates(collections, result_dir, config, cfg, cache, log, *, signals_only=False, years=()):
    """Score the complete pool and keep indexed records for later batches."""
    registry = AcademicRegistry()
    adapter = PipelineAdapter()
    excluded = []
    detector = SelfCitationDetector()
    all_targets, works, entries, records, sources = {}, {}, {}, {}, {}
    for source in collections:
        meta = source["target_metadata"]
        t = work_key(meta)
        sources[t] = source
        all_targets[t] = as_work(meta)
        entries[t] = registry_entry(meta, registry)
        works[t] = []
        for record in adapter.flatten_phase1_file(source["output_file"]):
            paper = record["metadata"]
            if years and not years[0] <= (paper.get("year") or 0) <= years[1]:
                continue
            c = work_key(paper)
            check = detector.indexed(meta.get("authors"), paper.get("authors"))
            if check["is_self_citation"]:
                excluded.append(dict(target_id=t, citing_id=c, title=paper.get("title"), **check))
                continue
            if c not in entries:
                entries[c] = registry_entry(paper, registry)
            works[t].append(as_work(paper))
            records[t, c] = record

    targets, citing, edges = planner.prepare(all_targets.values(), works, entries, cfg)
    sample = dict(targets=len(targets), raw_citing=len({c for t, c in records} | {x["citing_id"] for x in excluded}), raw_edges=len(records)+len(excluded),
                  self_edges=len(records)+len(excluded)-len(edges), citing=len(citing), edges=len(edges))
    if signals_only:
        sample["excluded_self"] = excluded
    log(f"Phase 1.5 · {len(targets)} 篇候选目标作，过滤 {sample['self_edges']} 条明确自引，剩余 {len(edges)} 条关系")
    output = Path(result_dir) / "phase1_5"
    output.mkdir(exist_ok=True)
    docs = {w["id"]: w for group in works.values() for w in group if w["id"] in citing}
    docs.update(all_targets)
    features = await profiles(all_targets, config, cache / "profiles", log) if edges else {
        t: dict(status="no_candidates") for t in targets}
    (output / "profiles.json").write_text(json.dumps(features, ensure_ascii=False, indent=2), encoding="utf8")
    log(f"Phase 1.5 · {len(docs)} 篇论文中 {sum(bool(w['abstract']) for w in docs.values())} 篇有摘要，计算 {os.getenv('CITATIONCLAW_SIMILARITY', 'SPECTER2')} 相似度")
    scores = await asyncio.to_thread(score, targets, citing, docs, edges, features, None if signals_only else cfg,
                                     cache / "vectors" if signals_only else None,
                                     {key: row.get("citation_contexts") for key, row in records.items()}
                                     if signals_only else None)
    return scores, sample, sources, records, features


async def plan_phase1(collections, result_dir, config, cfg, cache, log):
    pool = await rank_candidates(collections, result_dir, config, cfg, cache, log)
    output = Path(result_dir) / "phase1_5"
    plan = export_plan(output, cfg, *pool[0], pool[1])
    return materialize(pool, plan, output, log)


def materialize(pool, plan, output, log):
    _, _, sources, records, features = pool
    filtered = []
    # Preserve the reviewed Phase 1 order for Phase 2 and the final report.
    picked = {row["id"]: row for row in plan["targets"]}
    for i, tid in enumerate(sources, 1):
        if tid not in picked:
            continue
        target = picked[tid]
        t = target["id"]
        source = sources[t]
        reasons = [target["selection_reason"]] if "selection_reason" in target else [
            *[REASONS[k] + "直通" for k in target["direct"]], f"综合第 {target['rank']} 名"]
        meta = dict(source["target_metadata"], contribution_summary=target.get("summary"),
                    contributions=(features[t].get("profile") or {}).get("contributions", []),
                    selection_reason="、".join(reasons))
        path = output / f"paper{i}_citing.jsonl"
        rows = [records[t, r["citing_id"]] for r in plan["relations"] if r["target_id"] == t]
        with path.open("w", encoding="utf8") as stream:
            for record in rows:
                print(json.dumps(dict(record, target_metadata=meta), ensure_ascii=False), file=stream)
        filtered.append(dict(source, output_file=str(path), target_metadata=meta,
                             candidate_count=source["collected"], collected=len(rows),
                             complete=source["complete"] and len(rows) == source["collected"]))
    log(f"Phase 1.5 · 入选 {len(filtered)} 篇目标作、{len(plan['citing_papers'])} 篇施引论文、"
        f"{len(plan['relations'])} 条关系。输出目录 {output}")
    return filtered

