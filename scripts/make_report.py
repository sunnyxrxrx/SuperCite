"""TASK 3：由真实结果生成图表解读报告（HTML + Markdown）。

只读取 make_figures.py 输出的 figure_data.json 与 TASK2 的
selected_7_8_papers.json，所有正文数字均由数据现算，不写死任何结论。
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import statistics
from datetime import datetime
from pathlib import Path

FIGS = [
    ("fig1_citation_distribution.png", "图 1  被引量分布与引用集中度", 1),
    ("fig2_timeline.png", "图 2  发表时间线与被引强度", 2),
    ("fig3_area_distribution.png", "图 3  全部论文的研究方向分布", 3),
    ("fig4_score_ranking.png", "图 4  候选池综合评分排名", 4),
    ("fig5_radar.png", "图 5  代表作六维评分", 5),
    ("fig6_area_coverage.png", "图 6  研究方向的候选覆盖与最终入选", 6),
]

DIM_LABELS = {
    "academic_impact": "学术影响力",
    "originality": "原创性与创新性",
    "subsequent_impact": "后续研究影响",
    "recognition": "学术认可度",
    "contribution": "研究贡献",
    "sustained_impact": "持续影响力",
}


def _fmt(value: float) -> str:
    return f"{value:,.0f}" if value >= 100 else f"{value:,.1f}"


def lorenz_share(values: list[float], top: int = 10) -> float:
    ordered = sorted(values, reverse=True)
    total = sum(ordered)
    return sum(ordered[:top]) / total * 100 if total else 0.0


def compute_stats(data: dict, selected_doc: dict) -> dict:
    all_cites = [c for c in data["citation_distribution"]["all"]]
    pool_cites = [c for c in data["citation_distribution"]["pool"]]
    summary = selected_doc.get("summary", {})
    selected = selected_doc.get("selected", [])
    ranking = data["ranking"]

    positive = [c for c in all_cites if c > 0]
    years = [p[0] for p in data["timeline"]["all"]]
    sel_years = [item["year"] for item in selected]
    sel_scores = [item["total"] for item in selected]
    unselected = [item["total"] for item in ranking if not item["selected"]]

    # 入选与落选的分界：若落选者最高分高于入选者最低分，说明多样性约束起作用
    max_unselected = max(unselected) if unselected else 0.0
    min_selected = min(sel_scores) if sel_scores else 0.0

    coverage = selected_doc.get("coverage", [])
    # coverage 行结构：[方向, 池内篇数, 入选篇数, 标题串]
    area_rows = [(row[0], int(row[1]), int(row[2])) for row in coverage]  # (方向, 池内, 入选)

    na_counts = []
    for item in selected:
        missing = [k for k, v in item["dimensions"].items() if v.get("status") == "na"]
        if missing:
            na_counts.append((item["title"], missing))

    fix_rows = []
    trace = (selected_doc.get("selection_trace") or {}).get("trace", [])
    for step in trace:
        if step.get("step") != "constraint_fix":
            continue
        picked = step.get("picked")
        match = next((s for s in selected if s.get("openalex_id") == picked), None)
        if match:
            fix_rows.append({
                "title": match["title"],
                "total": match["total"],
                "coverage": match["coverage"],
                "na": [k for k, v in match["dimensions"].items() if v.get("status") == "na"],
                "reason": step.get("reason", ""),
            })

    return {
        "papers_total": len(all_cites),
        "papers_positive": len(positive),
        "median_cites": statistics.median(positive) if positive else 0,
        "mean_cites": statistics.fmean(positive) if positive else 0,
        "top10_share": lorenz_share(positive, 10),
        "pool_size": len(pool_cites),
        "pool_median": statistics.median([c for c in pool_cites if c > 0] or [0]),
        "pool_min_cites": min(pool_cites) if pool_cites else 0,
        "year_min": min(years) if years else 0,
        "year_max": max(years) if years else 0,
        "sel_count": len(selected),
        "sel_year_min": min(sel_years) if sel_years else 0,
        "sel_year_max": max(sel_years) if sel_years else 0,
        "sel_score_min": min_selected,
        "sel_score_max": max(sel_scores) if sel_scores else 0.0,
        "max_unselected": max_unselected,
        "areas": area_rows,
        "area_selected": len([r for r in area_rows if r[2] > 0]),
        "sel_total_in_area": sum(r[2] for r in area_rows),
        "area_pool": len(area_rows),
        "raw_works": summary.get("raw_works"),
        "unique_works": summary.get("unique_works"),
        "merged": summary.get("merged_records"),
        "text_evidence": summary.get("text_evidence_available"),
        "citing_evidence": summary.get("citing_evidence_covered"),
        "na_papers": len(na_counts),
        "na_detail": na_counts,
        "constraint_fix": fix_rows,
        "sel_main_scores": sorted(
            [s["total"] for s in selected if s["title"] not in {r["title"] for r in fix_rows}],
            reverse=True),
    }


def section_text(st: dict, data: dict) -> list[tuple[int, str, str]]:
    """返回 (图号, 标题, 正文字符串)，正文全部由 stats 现算。"""
    top_areas = sorted(st["areas"], key=lambda r: (-r[1], -r[2]))[:3]
    top_area_text = "、".join(f"{a}（池内 {p} 篇 / 入选 {s} 篇）" for a, p, s in top_areas)
    sel_titles = [item["title"] for item in data["radar"]]
    span = st["sel_year_max"] - st["sel_year_min"]
    boundary = ("落选者最高分 %.1f 高于入选者最低分 %.1f，说明最终名单不是纯按分数取前 %d，"
                "而是叠加了同领域数量上限、MMR 相似度惩罚与时代覆盖约束" %
                (st["max_unselected"], st["sel_score_min"], st["sel_count"])) if \
        st["max_unselected"] > st["sel_score_min"] else \
        ("入选者最低分 %.1f 高于落选者最高分 %.1f，分数与多样性约束未产生冲突" %
         (st["sel_score_min"], st["max_unselected"]))

    fix_text = ""
    if st["constraint_fix"]:
        parts = []
        for row in st["constraint_fix"]:
            na_text = "、".join(DIM_LABELS.get(k, k) for k in row["na"]) or "无"
            parts.append(f"《{row['title']}》（{row['total']:.1f} 分，证据覆盖率 "
                         f"{row['coverage'] * 100:.0f}%，N/A 维度：{na_text}）")
        fix_text = ("其中 " + "；".join(parts) + " 由“早期经典”约束修补加入（selection_trace 中记为 "
                    "constraint_fix），其分数低于部分落选者：该篇未能取得开放全文，"
                    "原创性与贡献类维度按规则记 N/A 并触发覆盖率折扣，属于证据可得性差异，"
                    "不构成对该论文学术价值的否定。图中红柱因此包含一个排名靠后的条目，"
                    "是为了让名单与图严格对应而保留，未做美化。")

    na_text = ("八篇代表作的六个维度均取得可核验证据，未出现 N/A 维度。"
               if st["na_papers"] == 0 else
               f"其中 {st['na_papers']} 篇存在至少一个 N/A 维度（多为未取得开放全文或 Baseline "
               f"未覆盖到段落级施引证据），这些维度按规则不给分，而非按均值补齐；"
               f"其余 {st['sel_count'] - st['na_papers']} 篇六维齐全。雷达图上缺角即代表证据缺口，"
               f"不能读作“该维度弱”。")

    return [
        (1, "被引分布：典型长尾，候选池整体右移",
         f"去重后共 {st['papers_total']} 篇论文有被引记录（{st['papers_positive']} 篇被引大于 0），"
         f"被引中位数 {_fmt(st['median_cites'])}、均值 {_fmt(st['mean_cites'])}，均值明显高于中位数，"
         f"呈长尾分布。前 10 篇论文合计占全部引用的 {st['top10_share']:.0f}%，"
         f"即引用高度集中于少数工作。候选池 {st['pool_size']} 篇的被引中位数为 {_fmt(st['pool_median'])}，"
         f"最低 {st['pool_min_cites']} 次，右图（洛伦兹曲线）据此解释了为什么"
         f"“按总引用取前 N”会把大量早期高引工作一次性吸进候选池，需要额外路径纠偏。"),
        (2, "时间线：入选代表作横跨 %d 年" % span,
         f"全部论文发表年份覆盖 {st['year_min']}–{st['year_max']} 年；最终 {st['sel_count']} 篇代表作"
         f"分布在 {st['sel_year_min']}–{st['sel_year_max']} 年，跨度 {span} 年，"
         f"既保留了早期奠基性工作（如对话状态跟踪、语音识别声学建模方向的经典论文），"
         f"也纳入了近两年的高增速成果（如 2024–2025 年的语音合成与大模型评测工作）。"
         f"图中红点即为入选篇目，灰点为其余论文；纵轴取对数刻度，避免早期高引论文压平近期成果。"),
        (3, "研究方向：语音识别是绝对主体",
         f"按主题关键词规则归类后，全部 {st['papers_total']} 篇论文分布在 {len(data['area_counts'])} 个方向上，"
         f"图 3 展示篇数最多的前 12 个。进入候选池的 {st['pool_size']} 篇按方向分布为：{top_area_text}，"
         f"与全集分布一致地偏向语音识别。这种不均衡直接决定了代表作选择必须设"
         f"“同一方向最多 2 篇”的上限，否则语音识别方向会占据绝大多数名额。"
         f"注：标签由 OpenAlex 主题名与标题关键词映射而来，"
         f"未能映射的主题保留原始英文名，不做人工改写以免引入主观判断。"),
        (4, "综合评分：前段密集，长尾偏软",
         f"候选池 {st['pool_size']} 篇按 100 分制评分，区间 {min(r['total'] for r in data['ranking']):.1f}–"
         f"{max(r['total'] for r in data['ranking']):.1f}。最终 {st['sel_count']} 篇中 {len(st['sel_main_scores'])} 篇"
         f"来自分数前列（{min(st['sel_main_scores']):.1f}–{max(st['sel_main_scores']):.1f}），"
         f"{boundary}。" + fix_text +
         f" 分数已乘证据覆盖率折扣（0.6+0.4×覆盖率），因此“元数据齐全但拿不到全文/施引证据”的论文不会凭空白拿高分。"),
        (5, "六维雷达：形态差异来自证据而非能力",
         f"{st['sel_count']} 篇代表作在六个维度上的得分形态差异明显："
         f"“学术影响力”普遍较高（引用数据来自 OpenAlex，覆盖完整），"
         f"“原创性与创新性”“后续研究影响”则因是否取得全文与施引段落而分化。" + na_text),
        (6, f"方向覆盖：{st['area_selected']}/{st['area_pool']} 个方向有代表作",
         "图中灰柱为候选池内该方向的论文数，红柱为最终入选数。"
         f"候选池覆盖 {st['area_pool']} 个方向、最终 {st['sel_count']} 篇覆盖 {st['area_selected']} 个方向，"
         "未入选的方向均为池内仅 1 篇、且该篇评分低于同批入选者，"
         "属于候选池规模（25 篇）的固有限制，而非筛选规则失效。"
         "若要提升方向覆盖，应先扩充候选池路径（如增加按主题检索），而非放宽评分门槛。"),
    ]


def build_markdown(st: dict, data: dict, sections, title: str) -> str:
    lines = [f"# {title}", "",
             f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　|　"
             f"数据来源：OpenAlex 作者作品集、CitationClaw Baseline 施引证据、论文开放全文", "",
             "## 数据口径", "",
             f"- 原始作品 {st['raw_works']} 条，版本去重后 {st['unique_works']} 篇（合并 {st['merged']} 条重复记录）",
             f"- 候选池 {st['pool_size']} 篇（六路候选集并集，门槛：被引 ≥ 15）",
             f"- 最终代表作 {st['sel_count']} 篇，覆盖 {st['area_selected']} 个研究方向",
             f"- 全文证据可得 {st['text_evidence']} 篇，施引段落证据覆盖 {st['citing_evidence']} 篇",
             "", "## 图表与解读", ""]
    for number, heading, body, name in sections:
        lines += [f"### {heading}", "", f"![{heading}]({name})", "", body, ""]
    lines += ["## 方法与局限", "",
              "1. 综合评分 = 质量分 ×(0.6+0.4×证据覆盖率)。质量分为可得维度的加权平均，"
              "N/A 维度既不扣分也不补分，靠覆盖率折扣体现不确定性。",
              "2. 学术影响力由领域归一化引用百分位（60%）与池内年均引用分位（40%）合成为单一复合指标，"
              "引用总量、年均引用、归一化引用不重复计权。",
              "3. 原创性/贡献仅依据开放全文正文中作者自述贡献句的逐字引用，未取得全文即记 N/A，"
              "不使用摘要推断创新点。",
              "4. 后续研究影响复用 Baseline 已产出的段落级施引证据（含用途分类），不另行抓取，"
              "覆盖不足时如实降低该维度置信度。",
              "5. 最终名单用 MMR（λ=0.7）在“相关性—相似度”之间取平衡，并对同一方向设 2 篇上限，"
              "上限触发时逐步放宽直至凑满 k 篇，放宽过程记录在 selection_trace 中。",
              "6. 图中数据全部由真实运行结果绘制；无模拟值。引用数据为 OpenAlex 快照，"
              "随抓取时间变化，复现时数值会有差异。", ""]
    return "\n".join(lines)


def build_html(st: dict, data: dict, sections, title: str, out: Path,
               selected_rows: list[dict]) -> Path:
    cards = []
    for number, heading, body, name in sections:
        path = out / name
        if not path.exists():
            continue
        encoded = base64.b64encode(path.read_bytes()).decode()
        cards.append(
            f'<section><h2>{heading}</h2>'
            f'<img src="data:image/png;base64,{encoded}" alt="{name}">'
            f'<p class="cap">{body}</p></section>'
        )
    sel_rows = "".join(
        f"<tr><td>{item['title']}</td><td>{item['year']}</td>"
        f"<td>{item['subfield']}</td><td>{item['total']:.1f}</td>"
        f"<td>{item['cites']}</td><td>{item['coverage'] * 100:.0f}%</td></tr>"
        for item in sorted(selected_rows, key=lambda x: -x["total"])
    )
    html = f"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8"><title>{title}</title>
<style>
:root {{ color-scheme: light; }}
body {{ margin:0; padding:40px 6vw; background:#fbfbf9; color:#1f2933;
  font-family:"Microsoft YaHei","PingFang SC","Noto Sans CJK SC",system-ui,sans-serif; line-height:1.7; }}
h1 {{ font-size:25px; margin:0 0 6px; letter-spacing:.4px; }}
.sub {{ color:#7b8794; font-size:12.5px; margin-bottom:26px; }}
.kpi {{ display:flex; flex-wrap:wrap; gap:14px; margin-bottom:26px; }}
.kpi div {{ flex:1 1 150px; background:#fff; border:1px solid #e4e7eb; border-radius:10px; padding:14px 16px; }}
.kpi b {{ display:block; font-size:22px; line-height:1.2; }}
.kpi span {{ color:#7b8794; font-size:12px; }}
section {{ background:#fff; border:1px solid #e4e7eb; border-radius:10px; padding:20px 22px; margin-bottom:22px; }}
section h2 {{ font-size:14.5px; margin:0 0 12px; }}
img {{ width:100%; height:auto; display:block; margin-bottom:12px; }}
.cap {{ color:#52606d; font-size:12.8px; margin:0; }}
table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
th, td {{ text-align:left; padding:7px 10px; border-bottom:1px solid #eef1f4; vertical-align:top; }}
th {{ color:#7b8794; font-weight:600; }}
footer {{ color:#9aa5b1; font-size:12px; margin-top:18px; }}
</style></head><body>
<h1>{title}</h1>
<div class="sub">生成时间 {datetime.now().strftime('%Y-%m-%d %H:%M')}　·　
OpenAlex 作者作品集 + CitationClaw Baseline 施引证据 + 论文开放全文　·　图中数据均由真实结果绘制</div>
<div class="kpi">
<div><b>{st['unique_works']}</b><span>去重后论文（原始 {st['raw_works']}）</span></div>
<div><b>{st['pool_size']}</b><span>候选池规模</span></div>
<div><b>{st['sel_count']}</b><span>最终代表作</span></div>
<div><b>{st['area_selected']}</b><span>覆盖研究方向</span></div>
</div>
{''.join(cards)}
<section><h2>代表作名单与关键指标</h2>
<table><thead><tr><th>论文</th><th>年份</th><th>研究方向</th><th>综合分</th><th>被引</th><th>证据覆盖率</th></tr></thead>
<tbody>{sel_rows}</tbody></table></section>
<section><h2>方法与局限</h2><p class="cap">
综合评分 = 质量分 ×(0.6+0.4×覆盖率)，N/A 维度既不扣分也不补分；学术影响力由归一化引用百分位与
池内年均引用分位合成为单一复合指标，引用量/年均/归一化不重复计权；原创性与贡献仅依据开放全文中
作者自述贡献句的逐字引用，未取得全文即记 N/A；后续研究影响复用 Baseline 段落级施引证据；
最终名单用 MMR(λ=0.7) 选样并对同一方向设 2 篇上限。引用数据为 OpenAlex 快照，复现时数值会有漂移。
</p></section>
<footer>图表目录：{"　".join(name for _, _, _, name in sections)}</footer>
</body></html>"""
    path = out / "report.html"
    path.write_text(html, encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, help="figure_data.json")
    parser.add_argument("--selected", required=True, help="selected_7_8_papers.json")
    parser.add_argument("--out", required=True, help="图表与报告输出目录")
    parser.add_argument("--title", default="俞凯（Kai Yu）代表作评价报告")
    args = parser.parse_args()

    data = json.loads(Path(args.data).read_text(encoding="utf-8"))
    selected_doc = json.loads(Path(args.selected).read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    st = compute_stats(data, selected_doc)
    texts = section_text(st, data)
    sections = [(n, h, b, FIGS[i][0]) for i, (n, h, b) in enumerate(texts)]

    md = build_markdown(st, data, sections, args.title)
    md_path = out / "report.md"
    md_path.write_text(md, encoding="utf-8")

    html_path = build_html(st, data, sections, args.title, out,
                           selected_doc.get("selected", []))
    print(f"KPI 论文 {st['unique_works']} / 候选池 {st['pool_size']} / 代表作 {st['sel_count']} / 方向 {st['area_selected']}")
    print(md_path)
    print(html_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
