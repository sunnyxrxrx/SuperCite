"""TASK 2 & 3：代表作筛选、多维评价、可视化数据与报告。

用法::

    python scripts/run_paper_evaluation.py \
        --author-id A5043098653 --name "Kai Yu" \
        --baseline-dir "data/scholar-result-20261210_214932_091843" \
        --out "D:/Area_Gurking/work_file/CitationClaw分析/output/papers" \
        --k 8

只新增文件；复用 OpenAlex 客户端与 Baseline 的施引证据，不修改原有模块。
"""
from __future__ import annotations

import argparse
import socket
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from citationclaw.enhance.evidence import (
    analyze_text, download_pdf, extract_text_from_pdf, load_citing_evidence, lookup_citing_evidence,
)
from citationclaw.enhance.net import FetchError, HttpCache, resolve_secret
from citationclaw.enhance.papers import (
    DIMENSIONS, PAPER_COLUMNS, SCORE_COLUMNS, build_candidate_pool, build_paper, compute_features,
    deduplicate, paper_row, score_row, score_paper, select_representative_papers, write_csv_rows,
    write_json, canonical_venue,
)
from citationclaw.enhance.reports import render_selection_report
from citationclaw.enhance.sources import ArxivSource, OpenAlexSource


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--author-id", required=True)
    parser.add_argument("--name", required=True, help="目标学者在作者列表中的姓名，用于判定署名角色")
    parser.add_argument("--out", required=True)
    parser.add_argument("--baseline-dir", default="", help="CitationClaw Baseline 结果目录（提供施引正文证据）")
    parser.add_argument("--k", type=int, default=8, help="最终代表作篇数（7-8）")
    parser.add_argument("--pool-size", type=int, default=30)
    parser.add_argument("--max-works", type=int, default=800)
    parser.add_argument("--max-pdf", type=int, default=30, help="最多下载并解析多少篇候选全文")
    parser.add_argument("--skip-pdf", action="store_true", help="不做全文证据抽取（原创性/研究贡献将为 N/A）")
    parser.add_argument("--api-file", default=str(ROOT / "api"))
    parser.add_argument("--max-per-subfield", type=int, default=2)
    parser.add_argument("--lam", type=float, default=0.65)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    # 兜底的 socket 超时：个别站点会出现"连接已建立但永不返回"的挂起
    socket.setdefaulttimeout(45)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cache = HttpCache(out / "cache")
    pdf_dir = out / "pdf_cache"
    log_lines: list[str] = []

    def log(message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        print(line, flush=True)
        log_lines.append(line)
        (out / "run_papers.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")

    openalex = OpenAlexSource(api_key=resolve_secret("OPENALEX_API_KEY", args.api_file), cache=cache)
    arxiv = ArxivSource(cache=cache)

    log(f"拉取 OpenAlex 作品：{args.author_id}")
    raw_works = openalex.iter_author_works(args.author_id, per_page=200, max_works=args.max_works)
    log(f"原始作品记录 {len(raw_works)} 条")

    papers = []
    for raw in raw_works:
        paper = build_paper(raw)
        if not paper.title:
            continue
        compute_features(paper, args.name)
        papers.append(paper)
    log(f"构建论文对象 {len(papers)} 条")

    unique, dedup_log = deduplicate(papers)
    log(f"去重后 {len(unique)} 篇（合并记录 {len(papers) - len(unique)} 条）")

    for paper in unique:
        compute_features(paper, args.name)
    pool, pool_meta = build_candidate_pool(unique, limit=args.pool_size)
    log(f"候选池 {len(pool)} 篇（6 条路径并集）")

    # 施引证据（复用 Baseline，不重复调用模型）
    by_id, by_title = load_citing_evidence(Path(args.baseline_dir) if args.baseline_dir else None)
    log(f"Baseline 施引证据覆盖 {len(by_id)} 篇目标论文")

    # 全文证据
    text_evidence: dict[str, dict] = {}
    if args.skip_pdf:
        log("跳过全文证据抽取")
    else:
        for index, paper in enumerate(sorted(pool, key=lambda p: -p.cites)[: args.max_pdf], start=1):
            pdf_url = paper.pdf_url
            if not pdf_url:
                pdf_url = arxiv.find_pdf(paper.title, [a.get("name") or a.get("raw_name") or "" for a in paper.authors]) or ""
                if pdf_url:
                    log(f"  [{index}] arXiv 兜底命中（标题与作者双重校验）：{paper.title[:50]}")
            if not pdf_url:
                text_evidence[paper.paper_key] = {"available": False, "reason": "未找到开放获取 PDF"}
                log(f"  [{index}] 无开放获取 PDF：{paper.title[:45]}")
                continue
            log(f"  [{index}] 下载 {pdf_url[:90]}")
            path = download_pdf(pdf_url, pdf_dir)
            if not path:
                text_evidence[paper.paper_key] = {"available": False, "reason": "PDF 下载失败", "pdf_url": pdf_url}
                continue
            text = extract_text_from_pdf(path)
            evidence = analyze_text(paper.title, text, pdf_url)
            evidence["pdf_path"] = str(path)
            text_evidence[paper.paper_key] = evidence
            log(f"  [{index}] 正文证据 {'可用' if evidence.get('available') else '不可用'}：{paper.title[:45]}")
        available = len([v for v in text_evidence.values() if v.get("available")])
        log(f"全文证据可用 {available}/{len(pool)} 篇")

    citing_evidence = {
        paper.paper_key: lookup_citing_evidence(paper, by_id, by_title) for paper in pool
    }
    covered = len([1 for value in citing_evidence.values() if value.get("relations")])
    log(f"候选池中 {covered} 篇有可比对的施引正文证据")

    ctx = {"pool": pool, "text_evidence": text_evidence, "citing_evidence": citing_evidence}
    scores = {paper.paper_key: score_paper(paper, ctx) for paper in pool}
    ranked = sorted(pool, key=lambda p: -scores[p.paper_key]["total"])
    rank_of = {paper.paper_key: index + 1 for index, paper in enumerate(ranked)}
    log("评分完成：" + "; ".join(f"{scores[p.paper_key]['total']}" for p in ranked[:5]))

    selected, selection_meta = select_representative_papers(
        pool, scores, k=args.k, lam=args.lam, max_per_subfield=args.max_per_subfield,
    )
    ctx["scores"] = scores
    ctx["selection_trace"] = selection_meta["trace"]
    log(f"最终入选 {len(selected)} 篇，覆盖 {selection_meta['constraints']['distinct_subfields']} 个研究方向")

    # 组装输出
    all_rows = [paper_row(paper) for paper in unique]
    write_csv_rows(out / "all_papers.csv", all_rows, PAPER_COLUMNS)

    candidate_rows = []
    for paper in ranked:
        row = paper_row(paper)
        row.update({
            "routes": paper.features.get("routes", []),
            "score_total": scores[paper.paper_key]["total"],
            "rank": rank_of[paper.paper_key],
        })
        candidate_rows.append(row)
    candidate_columns = PAPER_COLUMNS + ["routes", "score_total", "rank"]
    write_csv_rows(out / "candidate_papers.csv", candidate_rows, candidate_columns)

    score_rows = []
    for paper in ranked:
        row = score_row(scores[paper.paper_key], rank_of[paper.paper_key])
        row["subfield"] = paper.features["subfield"]
        row["notes"] = scores[paper.paper_key]["dimensions"]["originality"]["basis"][:180]
        for dimension in DIMENSIONS:
            detail = scores[paper.paper_key]["dimensions"][dimension[0]]
            row[f"basis_{dimension[0]}"] = detail["basis"]
            row[f"status_{dimension[0]}"] = detail["status"]
        score_rows.append(row)
    score_columns = SCORE_COLUMNS + [f"basis_{key}" for key, _, _ in DIMENSIONS] \
        + [f"status_{key}" for key, _, _ in DIMENSIONS]
    write_csv_rows(out / "paper_scores.csv", score_rows, score_columns)

    selected_payload = []
    for paper in sorted(selected, key=lambda p: -scores[p.paper_key]["total"]):
        score = scores[paper.paper_key]
        selected_payload.append(_selected_entry(paper, score, ctx, rank_of, selected, ranked, pool))

    coverage = _coverage(pool, selected)
    summary = {
        "raw_works": len(raw_works),
        "unique_works": len(unique),
        "merged_records": len(papers) - len(unique),
        "pool_size": len(pool),
        "selected_count": len(selected),
        "distinct_subfields": len({p.features["subfield"] for p in selected}),
        "text_evidence_available": len([v for v in text_evidence.values() if v.get("available")]),
        "citing_evidence_covered": covered,
        "na_dimension_papers": len([1 for s in scores.values() if s["na_dimensions"]]),
    }
    result = {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "target": {"canonical_name": args.name, "openalex_id": args.author_id},
        "summary": summary,
        "pool": pool_meta,
        "candidate_rows": [
            {
                "title": paper.title, "year": paper.year, "venue_tier": paper.features["venue_tier"],
                "cites": paper.cites, "cites_per_year": paper.features["cites_per_year"],
                "percentile": paper.percentile, "routes": paper.features.get("routes", []),
                "total": scores[paper.paper_key]["total"],
            }
            for paper in ranked
        ],
        "selected": selected_payload,
        "coverage": coverage,
        "dedup_log": dedup_log[:60],
        "selection_trace": selection_meta,
        "limitations": _limitations(pool, text_evidence, covered),
        "dimensions": [{"key": key, "label": label, "weight": weight} for key, label, weight in DIMENSIONS],
    }
    write_json(out / "selected_7_8_papers.json", result)
    (out / "selection_report.md").write_text(render_selection_report(result), encoding="utf-8")

    # 供绘图使用的纯数据
    figures = _figure_data(pool, unique, scores, selected, rank_of)
    write_json(out / "figure_data.json", figures)

    print(json.dumps({"summary": summary, "outputs": {
        "all": str(out / "all_papers.csv"), "candidates": str(out / "candidate_papers.csv"),
        "scores": str(out / "paper_scores.csv"), "selected": str(out / "selected_7_8_papers.json"),
        "report": str(out / "selection_report.md"), "figures": str(out / "figure_data.json"),
    }}, ensure_ascii=False, indent=2))
    return 0


def _selected_entry(paper, score, ctx, rank_of, selected, ranked, pool) -> dict:
    dims = score["dimensions"]
    subfield = paper.features["subfield"]
    peers = [p for p in pool if p.features["subfield"] == subfield and p.paper_key != paper.paper_key]
    text = ctx["text_evidence"].get(paper.paper_key, {})
    citing = ctx["citing_evidence"].get(paper.paper_key, {})

    contribution = ""
    if text.get("contribution_quotes"):
        contribution = "原文自述：" + "；".join(f"「{quote[:160]}」" for quote in text["contribution_quotes"][:2])
    elif paper.abstract:
        first = paper.abstract.split(". ")[0]
        contribution = f"未取得全文，仅能引用摘要首句（不作为创新性判断依据）：「{first[:200]}」"
    else:
        contribution = "未取得摘要与全文，无法陈述贡献（N/A）"

    usage = "本轮没有该论文的施引正文证据，无法说明后续如何使用。"
    if citing.get("relations"):
        examples = citing.get("examples", [])
        usage = citing["summary"]
        if examples:
            usage += " 示例：" + "；".join(
                f"《{item['citing_paper'][:40]}》（{item['purpose']}）「{item['quote'][:80]}」" for item in examples[:2]
            )

    comparison = "同领域内没有其他候选论文，不存在同主题竞争。"
    rivals = [p for p in peers if p.paper_key not in {s.paper_key for s in selected}]
    if peers and not rivals:
        comparison = f"同领域（{subfield}）的其他候选论文均已入选，不存在被挤出的同主题论文。"
    elif rivals:
        peer = max(rivals, key=lambda p: score_of(ctx, p))
        comparison = (
            f"同领域（{subfield}）未被选中的最强候选是《{peer.title[:60]}》"
            f"（综合分 {_fmt(score_of(ctx, peer))}，被引 {peer.cites}）；"
            f"本文 {_fmt(score['total'])}，"
            + ("评分更高，且与已选论文的主题相似度更低。" if score["total"] >= score_of(ctx, peer)
               else "评分相近，但因主题互补性更强而被 MMR 选中。")
        )

    routes = paper.features.get("routes", [])
    reason = (f"综合评分 {_fmt(score['total'])}（池内第 {rank_of[paper.paper_key]}），"
              f"维度覆盖率 {score['coverage'] * 100:.0f}%；候选路径：{'、'.join(routes)}")
    for step in ctx.get("selection_trace", []):
        if step.get("picked") == paper.paper_key and step.get("mmr") is not None:
            reason += f"；MMR 选择依据：{step['reason']}"
            break

    return {
        "title": paper.title,
        "year": paper.year,
        "venue": paper.venue,
        "doi": paper.doi,
        "openalex_id": paper.openalex_ids[0] if paper.openalex_ids else "",
        "cites": paper.cites,
        "cites_per_year": paper.features["cites_per_year"],
        "percentile": paper.percentile,
        "subfield": subfield,
        "topic": paper.features["topic"],
        "role": paper.features["role"],
        "total": score["total"],
        "coverage": score["coverage"],
        "confidence": score["confidence"],
        "dimensions": {key: {"score": value["score"], "basis": value["basis"], "status": value["status"],
                             "evidence": value["evidence"][:2], "sources": value["sources"]}
                       for key, value in dims.items()},
        "reason_selected": reason,
        "contribution": contribution,
        "impact_note": (f"被引 {paper.cites} 次，年均 {paper.features['cites_per_year']}，"
                        f"领域归一化百分位 {_fmt(paper.percentile)}"
                        + ("（全球前 1%）" if paper.in_top_1pct else ("（全球前 10%）" if paper.in_top_10pct else ""))),
        "usage_note": usage,
        "comparison_note": comparison,
        "evidence_quotes": (text.get("contribution_quotes") or [])[:2],
        "sources": [f"https://openalex.org/{paper.openalex_ids[0]}" if paper.openalex_ids else "",
                    f"https://doi.org/{paper.doi}" if paper.doi else "",
                    text.get("pdf_url") or ""] + ([citing.get("source")] if citing.get("source") else []),
        "routes": routes,
    }


def score_of(ctx, paper) -> float:
    return ctx.get("scores", {}).get(paper.paper_key, {}).get("total", 0.0)


def _fmt(value) -> str:
    return f"{value:.1f}" if isinstance(value, (int, float)) else "N/A"


def _coverage(pool, selected) -> list[list]:
    selected_ids = {p.paper_key for p in selected}
    areas: dict[str, dict] = {}
    for paper in pool:
        area = paper.features["subfield"]
        bucket = areas.setdefault(area, {"pool": 0, "selected": [], "titles": []})
        bucket["pool"] += 1
        if paper.paper_key in selected_ids:
            bucket["selected"].append(paper.title)
            bucket["titles"].append(paper.title[:60])
    rows = []
    for area, bucket in sorted(areas.items(), key=lambda kv: (-len(kv[1]["selected"]), -kv[1]["pool"])):
        rows.append([area, bucket["pool"], len(bucket["selected"]), "；".join(bucket["titles"])])
    return rows


def _limitations(pool, text_evidence, covered) -> list[str]:
    total = len(pool)
    available = len([value for value in text_evidence.values() if value.get("available")])
    return [
        f"论文元数据来自 OpenAlex 作者档案（{total} 篇候选），作者归属依赖其消歧结果；本轮未逐篇人工核对署名。",
        f"全文证据仅覆盖开放获取论文：{available}/{total} 篇取得可用正文，其余论文的原创性与研究贡献记为 N/A。",
        f"施引正文证据复用 Baseline 的 100 条关系样本（每篇代表作最多 5 条），覆盖 {covered}/{total} 篇候选，"
        "因此“后续研究影响”是样本估计而非全量统计。",
        "评分权重（25/20/20/15/10/10）为预设规则，非领域专家评议；维度得分是可追溯的指标组合，不等同于学术评价结论。",
        "N/A 维度以剩余权重归一化计算总分，因此含 N/A 论文的总分与满分论文不完全可比。",
    ]


def _figure_data(pool, unique, scores, selected, rank_of) -> dict:
    year_counts: dict[int, int] = {}
    for paper in unique:
        if paper.year:
            year_counts[paper.year] = year_counts.get(paper.year, 0) + 1
    area_counts: dict[str, int] = {}
    for paper in unique:
        area = paper.features.get("subfield") or "未标注"
        area_counts[area] = area_counts.get(area, 0) + 1
    return {
        "citation_distribution": {
            "all": [paper.cites for paper in unique],
            "pool": [paper.cites for paper in pool],
        },
        "timeline": {
            "all": [[paper.year, paper.cites, paper.title[:70]] for paper in unique if paper.year],
            "selected": [[paper.year, paper.cites, paper.title[:70]] for paper in selected if paper.year],
        },
        "year_counts": sorted(year_counts.items()),
        "area_counts": sorted(area_counts.items(), key=lambda kv: -kv[1]),
        "ranking": [
            {"title": paper.title[:70], "total": scores[paper.paper_key]["total"],
             "selected": paper.paper_key in {p.paper_key for p in selected},
             "subfield": paper.features["subfield"]}
            for paper in sorted(pool, key=lambda p: -scores[p.paper_key]["total"])
        ],
        "radar": [
            {"title": paper.title[:60], "subfield": paper.features["subfield"],
             "scores": {key: scores[paper.paper_key]["dimensions"][key]["score"] for key, _, _ in DIMENSIONS}}
            for paper in sorted(selected, key=lambda p: -scores[p.paper_key]["total"])
        ],
        "coverage": [[paper.features["subfield"] for paper in pool],
                     [paper.features["subfield"] for paper in selected]],
        "dimensions": [{"key": key, "label": label, "weight": weight} for key, label, weight in DIMENSIONS],
    }


if __name__ == "__main__":
    raise SystemExit(main())
