"""Run the Phase 1.5 experiment on a local OpenAlex snapshot."""
import argparse
from collections import Counter
import csv
from dataclasses import asdict
from itertools import combinations
import json
from pathlib import Path
from statistics import mean, median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from citationclaw.core import investigation_planner as planner

DATA = ROOT / "data/oa_pilot_ky"
REASONS = {"total": "累计被引", "annual": "年均被引", "first": "一作累计被引"}
ROUNDS = {"coverage": "保底", "global": "全局竞争", "shared": "附带保留"}


def load_data(path, cfg):
    def read(name):
        return json.loads((path / (name + ".json")).read_text(encoding="utf8"))

    def rows(name):
        return map(json.loads, (path / (name + ".jsonl")).read_text(encoding="utf8").splitlines())

    raw = read("targets")
    works = {planner.short_id(w["id"]): read(planner.short_id(w["id"])) for w in raw}
    registry = {r["paper_id"]: r for r in rows("registry_matches")}
    targets, citing, edges = planner.prepare(raw, works, registry, cfg)
    before = {(t, planner.short_id(c["id"])) for t, items in works.items() for c in items}
    sample = dict(targets=len(targets), raw_citing=len({c for _, c in before}),
                  raw_edges=len(before), self_edges=len(before)-len(edges),
                  citing=len(citing), edges=len(edges))
    for r in read("paper_profiles"):
        t = planner.short_id(r["id"])
        if t in targets:
            targets[t]["summary"] = (r.get("profile") or {}).get("summary")
    with (path / "specter2_rankings.csv").open(encoding="utf-8-sig", newline="") as f:
        similarities = {(r["target_id"], r["citing_id"]): float(r["cosine"])
                        for r in csv.DictReader(f) if r["cosine"]}
    entities = {(r["target_id"], r["citing_id"]): r for r in rows("entity_matches")}
    targets = planner.score_papers(targets, cfg.target_weights, "A", "S")
    citing = planner.score_papers(citing, cfg.citing_weights, "H", "I")
    relations = planner.score_relations(edges, citing, similarities, entities, cfg)
    return planner.aggregate(targets, relations, cfg), citing, relations, sample


def distribution(values):
    return dict(min=min(values), median=median(values), max=max(values), mean=mean(values)) if values else None


def metrics(selected, chosen, targets, citing, relations):
    ids = sorted({c for _, c in chosen})
    papers = [citing[c] for c in ids]
    edges = [relations[k] for k in chosen]
    cosines = [r["cosine"] for r in edges if r["cosine"] is not None]
    counts = Counter(t for (t, c), stage in chosen.items() if stage != "shared")
    return dict(
        target_ids=selected, citing_ids=ids, unique_citing=len(ids), relations=len(edges),
        covered_targets=len({t for t, c in chosen}), active_counts={t: counts[t] for t in selected},
        target_citations=distribution([targets[t]["cited_by_count"] for t in selected]),
        citing_citations=distribution([p["cited_by_count"] for p in papers]),
        scholar_rate=mean(bool(p["H"]) for p in papers) if papers else None,
        pdf_url_rate=mean(bool(p["pdf_url"]) for p in papers) if papers else None,
        entity_rate=mean(r["E"] for r in edges) if edges else None,
        mean_cosine=mean(cosines) if cosines else None,
        missing=dict(cosine=len(edges)-len(cosines), entity_rows=sum(r["entity_missing"] for r in edges),
                     registry=sum(p["registry_missing"] for p in papers),
                     abstracts=sum(not p["has_abstract"] for p in papers)))


def overlap(a, b):
    return len(set(a) & set(b)) / min(len(a), len(b)) if a and b else None


def compare(targets, citing, relations, cfg):
    strategies = {}
    for name, tf, cf in [("citation", "cited_by_count", "cited_by_count"),
                         ("semantic", "cited_by_count", "cosine"), ("representative", "S", "V"),
                         ("joint", "score", "V")]:
        selected, _, _ = planner.select_targets(targets, cfg, tf)
        chosen, _ = planner.select_citing(selected, citing, relations, cfg, cf)
        strategies[name] = metrics(selected, chosen, targets, citing, relations)
    pairs = {a+"_"+b: {k: overlap(strategies[a][k], strategies[b][k])
                        for k in ("target_ids", "citing_ids")} for a, b in combinations(strategies, 2)}
    full = planner.aggregate(targets, relations, cfg, full=True)
    top = planner.target_order(targets, "D")
    all_rows = planner.target_order(full, "D")
    selected_full = planner.select_targets(full, cfg)[0]
    return dict(strategies=strategies, overlap_over_smaller_set=pairs,
                downstream=dict(top_k_order=top, full_order=all_rows,
                                top10_overlap=overlap(top[:10], all_rows[:10]),
                                full_selected=selected_full,
                                selected_overlap=overlap(selected_full, strategies["joint"]["target_ids"])))


def make_plan(targets, citing, relations, cfg):
    selected, direct, ranks = planner.select_targets(targets, cfg)
    chosen, edge_ranks = planner.select_citing(selected, citing, relations, cfg)
    active = Counter(t for (t, c), stage in chosen.items() if stage != "shared")
    covered = Counter(t for t, c in chosen)
    target_rows = {}
    for rank, t in enumerate(planner.target_order(targets), 1):
        p = targets[t]
        reason = None
        if t in selected and not covered[t]:
            reason = "无有效施引候选" if not p["candidates"] else "预算已用完"
        target_rows[t] = dict(p, rank=rank, selected=t in selected, direct=direct.get(t, []),
                              total_rank=ranks[t]["total"], first_rank=ranks[t].get("first"),
                              annual_rank=ranks[t].get("annual"), active=active[t],
                              relations=covered[t], uncovered_reason=reason)
    ids = sorted({c for t, c in chosen})
    notes = []
    if len(selected) < cfg.target_count:
        notes.append("目标候选不足")
    if len(ids) < cfg.budget:
        notes.append("可选施引论文已耗尽或已达每篇主动上限")
    plan = dict(config=asdict(cfg), notes=notes, selected_targets=len(selected),
                selected_citing_papers=len(ids), targets=[target_rows[t] for t in selected],
                citing_papers=[citing[c] for c in ids],
                relations=[dict(relations[k], rank=edge_ranks[k], selection_round=stage)
                           for k, stage in chosen.items()])
    edge_rows = []
    for t, c in sorted(relations, key=lambda k: (target_rows[k[0]]["rank"], edge_ranks[k])):
        p = citing[c]
        edge_rows.append(dict({k: v for k, v in p.items() if k not in ("id", "scholars")},
                              **{k: v for k, v in relations[t, c].items() if k != "I"},
                              target_title=targets[t]["title"], rank=edge_ranks[t, c],
                              selected=(t, c) in chosen, selection_round=chosen.get((t, c))))
    return plan, list(target_rows.values()), edge_rows


def review(plan):
    papers = {p["id"]: p for p in plan["citing_papers"]}
    def link(p):
        return f"[{p['title']}](https://openalex.org/{p['id']})"

    def venue(p):
        label = p["venue"] or "来源未知"
        return label + (f"（CCF {p['ccf_rank']}）" if p["J"] else "")

    def reasons(t):
        return "、".join(REASONS[r] + "第" + str(t[r+"_rank"]) for r in t["direct"]) or "综合排名"

    targets = plan["targets"]
    lines = ["# 代表作和施引论文调查清单", "",
             f"共选出 {len(targets)} 篇目标作、{len(papers)} 篇独立施引论文，保留 {len(plan['relations'])} 条引用关系。",
             "附带关系不占精读名额。学者候选、引用用途和 PDF 可访问性仍需复核。", *plan["notes"], "",
             "|目标作|入选理由|综合排名|主动名额|引用关系|", "|---|---|---:|---:|---:|"]
    for t in targets:
        lines.append(f"|{link(t).replace('|', '｜')}|{reasons(t)}|{t['rank']}|{t['active']}|{t['relations']}|")
    for i, t in enumerate(targets, 1):
        role = {"first": "一作", "middle": "中间作者", "last": "末位作者"}.get(t["position"], "位次未知")
        if t["corresponding"]:
            role += "、通讯作者"
        annual = f"{t['annual']:.2f}" if t["annual"] is not None else "未知"
        lines.extend(["", f"## {i}. {link(t)}", "", t.get("summary") or "贡献概括未知", "",
                      f"- {reasons(t)} · 综合第 {t['rank']} · {role} · {venue(t)}",
                      f"- {t['year'] or '年份未知'} · 被引 {t['cited_by_count']} 次 · 年均 {annual} 次",
                      f"- S {t['S']:.3f} · D {t['D']:.3f} · 综合分 {t['score']:.3f} · 有效候选 {t['candidates']} 篇"])
        if t["uncovered_reason"]:
            lines.append("- " + t["uncovered_reason"])
        for r in plan["relations"]:
            if r["target_id"] != t["id"]:
                continue
            p = papers[r["citing_id"]]
            pdf = f"[PDF 地址](<{p['pdf_url']}>)" if p["pdf_url"] else "PDF 地址未知"
            cosine = f"{r['cosine']:.4f}" if r["cosine"] is not None else "未知"
            lines.extend(["", f"### {ROUNDS[r['selection_round']]} · 候选第 {r['rank']} · {link(p)}", "",
                          f"- {p['year'] or '年份未知'} · {venue(p)} · 被引 {p['cited_by_count']} 次 · {pdf}",
                          f"- 余弦相似度 {cosine} · I {r['I']:.3f} · R {r['R']:.3f} · V {r['V']:.3f}"])
            if not p["has_abstract"]:
                lines.append("- 施引论文缺少摘要")
            if p["incomplete_authors"]:
                lines.append("- 作者 ID 不完整")
            matches = [f"{a['name']} → [{m['name']} · {m['honor']}]({m['source_url']})（{m['match_status']}）"
                       for a in p["scholars"] for m in a["matches"]]
            lines.append("- 学者候选　" + ("、".join(matches) or ("未知" if p["registry_missing"] else "未命中")))
            if not r["entity_matches"]:
                state = "标题和摘要未命中" if p["has_abstract"] else "仅标题可查，未命中"
                if r["entity_missing"]:
                    state = "缺少匹配记录"
                elif r["has_entities"] is False:
                    state = "目标作无可匹配实体"
                lines.append("- 核心实体　" + state)
            for m in r["entity_matches"]:
                label = "（歧义，未加分）" if m["ambiguous"] else ""
                if any(x.get("evidence") == "target_title_and_type_context" for x in m["mentions"]):
                    label = "（目标标题含该缩写，施引句中有对应类型词）"
                lines.append("- 核心实体　" + m["name"] + label)
                for mention in m["mentions"]:
                    lines.append("  > " + mention["context"].replace("\n", " "))
    return "\n".join(lines) + "\n"


def run(path, cfg):
    targets, citing, relations, sample = load_data(path, cfg)
    plan, target_rows, edge_rows = make_plan(targets, citing, relations, cfg)
    stats = dict(sample=sample, config=asdict(cfg), notes=plan["notes"],
                 **compare(targets, citing, relations, cfg))
    for name, data in [("investigation_plan", plan), ("investigation_stats", stats)]:
        (path / (name+".json")).write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)
                                           + "\n", encoding="utf8")
    for name, rows in [("target_ranking", target_rows), ("relation_ranking", edge_rows)]:
        with (path / (name+".csv")).open("w", newline="", encoding="utf-8-sig") as f:
            columns = list(rows[0]) if rows else (["id"] if name == "target_ranking" else ["target_id", "citing_id"])
            writer = csv.DictWriter(f, fieldnames=columns)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, list) else v
                                 for k, v in row.items()})
    (path / "investigation_review.md").write_text(review(plan), encoding="utf8")
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = planner.PlannerConfig()
    for key in ("target_count", "budget", "downstream_top_k", "direct_top_n", "max_per_target"):
        parser.add_argument("--"+key.replace("_", "-"), type=int, default=getattr(defaults, key))
    try:
        config = planner.PlannerConfig(**vars(parser.parse_args()))
    except ValueError as error:
        parser.error(str(error))
    plan = run(DATA, config)
    print(f"目标作 {plan['selected_targets']} 篇，独立施引论文 {plan['selected_citing_papers']} 篇，"
          f"引用关系 {len(plan['relations'])} 条。")
    for note in plan["notes"]:
        print(note)
    print("审阅清单", DATA / "investigation_review.md")


if __name__ == "__main__":
    main()
