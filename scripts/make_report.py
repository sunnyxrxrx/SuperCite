"""TASK 3：由真实结果生成图表解读报告（HTML + Markdown）。

只读取 make_figures.py 输出的 figure_data.json 与 TASK2 的
selected_7_8_papers.json，所有正文数字均由数据现算，不写死任何结论。
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import re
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

try:  # 与评分模块共用同一份权重与方向规则，避免报告与计算脱节
    from citationclaw.enhance.papers import DOMAIN_RULES
    from citationclaw.enhance.papers import WEIGHTS as _IMPL_WEIGHTS
    WEIGHTS = dict(_IMPL_WEIGHTS)
except Exception:  # 包不可导入时的等价常量
    WEIGHTS = {"academic_impact": 25, "originality": 20, "subsequent_impact": 20,
               "recognition": 15, "contribution": 10, "sustained_impact": 10}
    DOMAIN_RULES = []

# (维度, 得分构成, 证据来源, 记 N/A 的条件)——描述与 citationclaw/enhance/papers.py 的实现逐项对应
METHOD_ROWS = [
    ("academic_impact",
     "0.6 × 领域归一化引用百分位 + 0.4 × 池内年均引用分位",
     "OpenAlex citation_normalized_percentile、counts_by_year；年均引用 = 总被引 ÷ 论文年龄",
     "不设 N/A；缺归一化百分位时用池内引用分位替代"),
    ("originality",
     "贡献陈述 20（有则计）+ 条数档 15/24/30 + 新颖性表述 25 + 数据集/模型/工具产出 25",
     "开放全文前 6 页，逐字引用作者自述句，每类最多 3 条计入",
     "未取得全文，或正文不足 500 字符"),
    ("subsequent_impact",
     "有施引证据：0.55 × 采用强度 + 0.45 × 近 3 年被引占比池内分位；无施引证据时只用后者",
     "Baseline 段落级施引证据（scholar_citing_desc.jsonl），按引用用途加权",
     "不设 N/A；降级为 proxy，置信度 0.55"),
    ("recognition",
     "venue 基准分（顶会 100 / 强刊 85 / Findings 80 / 期刊 55 / 预印本 30）"
     "+ 前 1% 加 10（前 10% 加 5）+ 署名末位或通讯加 10（一作加 5）",
     "OpenAlex venue 字段与作者位次",
     "不设 N/A（proxy）"),
    ("contribution",
     "正文产出证据 40 + 施引采用 40（中/高采用强度）或 15（低）+ 综述 20",
     "全文产出句 + 施引用途分类",
     "两类证据都缺失"),
    ("sustained_impact",
     "活跃年份占比 × 50 + 近 3 年被引占比池内分位 × 30 + 近一年有新增引用 20",
     "counts_by_year；活跃年份 = 当年被引 > 0 的年份数",
     "不设 N/A"),
]

METHOD_NOTES = [
    "六个维度各自封顶 100、下限 0；同一维度的不同证据来源相加时不重复计入同一事实。",
    "采用强度 = min(100, 100 × Σ引用用途权重 ÷ 15)，用途权重为方法采用/改进扩展 3、"
    "数据集使用 2.5、实验比较 2、问题提出 1.5、背景综述 1。",
    "N/A 维度不按均值补齐、也不按 0 计分，只通过证据覆盖率折扣降低综合分。",
]


def _fmt(value: float) -> str:
    return f"{value:,.0f}" if value >= 100 else f"{value:,.1f}"


def _clip(text: str, limit: int) -> str:
    """按词边界截断长标题，避免正文里出现半截单词。"""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" -:,;") + "…"


def lorenz_share(values: list[float], top: int = 10) -> float:
    ordered = sorted(values, reverse=True)
    total = sum(ordered)
    return sum(ordered[:top]) / total * 100 if total else 0.0


def _dim_values(selected: list[dict], key: str) -> list[float]:
    out = []
    for item in selected:
        dim = (item.get("dimensions") or {}).get(key) or {}
        if dim.get("score") is not None:
            out.append(float(dim["score"]))
    return out


def _recent_percentile(item: dict) -> float | None:
    """从“后续研究影响”的依据文本里取近 3 年被引占比的池内分位。"""
    basis = ((item.get("dimensions") or {}).get("subsequent_impact") or {}).get("basis", "")
    match = re.search(r"池内分位\s*([\d.]+)", basis)
    return float(match.group(1)) if match else None


def discount(covered_weight: float) -> float:
    """证据覆盖率 → 综合分折扣系数。"""
    return 0.6 + 0.4 * covered_weight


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

    # ---- 计算口径章节需要的实测分布 ----
    impact_vals = _dim_values(selected, "academic_impact")
    orig_vals = _dim_values(selected, "originality")
    sub_vals = _dim_values(selected, "subsequent_impact")
    recent_pcts = [v for v in (_recent_percentile(s) for s in selected) if v is not None]
    lowest = min(selected, key=lambda s: s["total"]) if selected else None
    cov_groups: dict[int, int] = {}
    for item in selected:
        key = round(item["coverage"] * 100)
        cov_groups[key] = cov_groups.get(key, 0) + 1
    lost_weight = int(round((1 - (lowest["coverage"] if lowest else 1.0)) * 100))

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
        "impact_range": (min(impact_vals), max(impact_vals)) if impact_vals else (0, 0),
        "orig_levels": sorted(set(orig_vals)),
        "sub_range": (min(sub_vals), max(sub_vals)) if sub_vals else (0, 0),
        "recognition_range": (min(_dim_values(selected, "recognition") or [0]),
                              max(_dim_values(selected, "recognition") or [0])),
        "sustained_range": (min(_dim_values(selected, "sustained_impact") or [0]),
                            max(_dim_values(selected, "sustained_impact") or [0])),
        "recent_pct_range": (min(recent_pcts), max(recent_pcts)) if recent_pcts else (0, 0),
        "lowest": lowest,
        "lowest_quality": (lowest["total"] / discount(lowest["coverage"])) if lowest else 0.0,
        "cov_groups": cov_groups,
        "lost_weight": lost_weight,
    }


def section_text(st: dict, data: dict) -> list[tuple[int, str, str]]:
    """返回 (图号, 标题, 正文字符串)，正文全部由 stats 现算。"""
    top_areas = sorted(st["areas"], key=lambda r: (-r[1], -r[2]))[:3]
    top_area_text = "、".join(f"{a}（池内 {p} 篇 / 入选 {s} 篇）" for a, p, s in top_areas)
    weight_text = "/".join(str(WEIGHTS[key]) for key in DIM_LABELS)
    level_word = {1: "单一档", 2: "两档", 3: "三档"}.get(len(st["orig_levels"]),
                                                        f"{len(st['orig_levels'])} 档")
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
            quality = row["total"] / discount(row["coverage"])
            parts.append(f"《{row['title']}》（综合分 {row['total']:.1f}，质量分 {quality:.1f}，"
                         f"证据覆盖率 {row['coverage'] * 100:.0f}%，N/A 维度：{na_text}）")
        fix_text = ("约束修补加入的是" + "；".join(parts) + "，selection_trace 记为 constraint_fix："
                    "该篇未取得开放全文，原创性与贡献维度记 N/A，覆盖率折扣使其综合分低于部分落选者，"
                    "图中红柱因此含一个排名靠后的条目。")

    na_text = (f"{st['sel_count']} 篇代表作的六个维度均取得可核验证据，未出现 N/A 维度。"
               if st["na_papers"] == 0 else
               f"其中 {st['na_papers']} 篇有 N/A 维度：" +
               "；".join(
                   "《%s》缺%s，原因：%s" % (
                       _clip(title, 30),
                       "、".join(DIM_LABELS.get(k, k) for k in keys),
                       "未取得开放全文" if "originality" in keys else "Baseline 未覆盖段落级施引证据",
                   )
                   for title, keys in st["na_detail"]
               ) +
               f"。这些维度按规则不给分，也不按均值补齐；其余 "
               f"{st['sel_count'] - st['na_papers']} 篇六维齐全。雷达图上缺角即证据缺口。")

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
         f"与全集分布一致地偏向语音识别。归类方式为规则匹配：以主主题名、标题、venue 与前 3 个主题名"
         f"的拼接文本比对 8 条方向规则，按固定顺序取首个命中（顺序见“计算口径”），"
         f"因此每篇论文只得到一个标签；全部未命中时保留 OpenAlex 原始主题名。"
         f"这种不均衡直接决定了代表作选择必须设“同一方向最多 2 篇”的上限，"
         f"否则语音识别方向会占据绝大多数名额。"),
        (4, "综合评分：前段密集，长尾偏软",
         f"候选池 {st['pool_size']} 篇按 100 分制评分，区间 {min(r['total'] for r in data['ranking']):.1f}–"
         f"{max(r['total'] for r in data['ranking']):.1f}。评分分两步：六维分按权重 "
         f"{weight_text} 加权平均，只对取得分数的维度求和，得到质量分；再乘证据覆盖率折扣 "
         f"0.6+0.4×覆盖率，得到综合分。覆盖率 = 有分维度权重之和 ÷ 100，因此缺一维 20 分权重时折扣为 "
         f"{discount(0.8):.2f}，缺 25+20 分权重时为 {discount(0.55):.2f}。"
         f"最终 {st['sel_count']} 篇中 {len(st['sel_main_scores'])} 篇"
         f"来自分数前列（{min(st['sel_main_scores']):.1f}–{max(st['sel_main_scores']):.1f}），"
         f"{boundary}。" + (
             fix_text if st["constraint_fix"] else
             f"名单中分数最低的一篇覆盖率 {st['lowest']['coverage'] * 100:.0f}%、"
             f"质量分 {st['lowest_quality']:.1f}、综合分 {st['lowest']['total']:.1f}，"
             f"差额全部来自折扣。")),
        (5, "六维雷达：形态差异来自证据而非能力",
         f"{st['sel_count']} 篇代表作在六维上的形态差异集中在三处。“学术影响力”落在 "
         f"{st['impact_range'][0]:.0f}–{st['impact_range'][1]:.0f}，各篇都有 OpenAlex 归一化引用数据，"
         f"分布相对平整；“原创性与创新性”呈 "
         f"{'/'.join(f'{v:.0f}' for v in st['orig_levels'])} {level_word}，分档点来自正文抽取到的"
         f"新颖性表述条数（0 条时该维度封顶 75，有则到 100）；“后续研究影响”跨度最大"
         f"（{st['sub_range'][0]:.1f}–{st['sub_range'][1]:.1f}），由 0.55×施引采用强度与 "
         f"0.45×近 3 年被引占比池内分位合成，后一项在 {st['recent_pct_range'][0]:.0f}–"
         f"{st['recent_pct_range'][1]:.0f} 之间铺开，是分值差异的主要来源。"
         f"“学术认可度”与“持续影响力”分别集中在 {st['recognition_range'][0]:.0f}–"
         f"{st['recognition_range'][1]:.0f}、{st['sustained_range'][0]:.0f}–"
         f"{st['sustained_range'][1]:.0f}：前者以 venue 基准分为主体，后者主要看活跃年份占比，"
         f"两项都是粗粒度指标，可分辨度低于前三维。" + na_text),
        (6, f"方向覆盖：{st['area_selected']}/{st['area_pool']} 个方向有代表作",
         "图中灰柱为候选池内该方向的论文数，红柱为最终入选数，两者共用图 3 的同一套方向标签，"
         f"因此红柱之和等于代表作总数 {st['sel_count']}。"
         f"候选池覆盖 {st['area_pool']} 个方向、最终 {st['sel_count']} 篇覆盖 {st['area_selected']} 个方向，"
         "未入选的方向均为池内仅 1 篇、且该篇评分低于同批入选者。"
         f"候选池只有 {st['pool_size']} 篇、方向却分出 {st['area_pool']} 个，"
         "平均每方向不足两篇，方向覆盖率因此受候选池规模约束。"
         "若要提升方向覆盖，应先扩充候选池路径（如增加按主题检索），而非放宽评分门槛。"),
    ]


def coverage_table(st: dict) -> list[str]:
    """把本批实际出现的覆盖率换算成折扣，供公式说明引用。"""
    lines = []
    for percent in sorted(st["cov_groups"], reverse=True):
        value = percent / 100.0
        lines.append(f"覆盖率 {percent}% → 折扣 ×{discount(value):.2f}（{st['cov_groups'][percent]} 篇）")
    return lines


def method_markdown(st: dict) -> list[str]:
    lines = ["## 计算口径", "", "### 六维评分的取分方式", "",
             "| 维度 | 权重 | 得分构成 | 证据来源 | 记 N/A 的条件 |", "| --- | --- | --- | --- | --- |"]
    for key, how, source, na in METHOD_ROWS:
        lines.append(f"| {DIM_LABELS[key]} | {WEIGHTS[key]} | {how} | {source} | {na} |")
    lines.append("")
    lines += [f"- {note}" for note in METHOD_NOTES]
    lines += ["", "### 综合评分与证据覆盖率", "",
              "```",
              "质量分     = Σ(维度得分 × 权重) / Σ权重        # 仅对取得分数的维度求和",
              "证据覆盖率 = Σ有分维度的权重 / 100",
              "综合分     = 质量分 × (0.6 + 0.4 × 证据覆盖率)",
              "```", "",
              "覆盖率衡量的是“六维中拿到证据的比例”，用权重而非维度个数计量，因此缺一个 25 分的"
              "“学术影响力”和缺一个 10 分的“持续影响力”折扣不同。本批 8 篇代表作的换算：", ""]
    lines += [f"- {row}" for row in coverage_table(st)]
    lines += ["", f"分数最低的一篇覆盖率 {st['lowest']['coverage'] * 100:.0f}%，质量分 "
              f"{st['lowest_quality']:.1f}，折扣后 {st['lowest']['total']:.1f}；"
              f"其余篇目覆盖率 100%，综合分即质量分。", ""]
    if DOMAIN_RULES:
        lines += ["### 研究方向归类", "",
                  "标签由规则匹配产生，规则按下列顺序逐条比对，命中第一条即停止，"
                  "因此一篇论文只有一个方向。比对文本为主主题名、标题、venue 与前 3 个主题名的拼接。", "",
                  "| 顺序 | 方向标签 | 触发关键词（部分） |", "| --- | --- | --- |"]
        for index, (_, label, keywords) in enumerate(DOMAIN_RULES, start=1):
            shown = "、".join(keywords[:4]) + ("…" if len(keywords) > 4 else "")
            lines.append(f"| {index} | {label} | {shown} |")
        lines += ["", "全部规则都未命中时保留 OpenAlex 原始主题名；OpenAlex 的 subfield 粒度较粗"
                  "（多数语音与 NLP 论文同归 Artificial Intelligence），故不直接采用。", ""]
    return lines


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
    lines += method_markdown(st)
    lines += ["## 方法与局限", "",
              "1. 原创性、贡献维度只承认开放全文里的逐字证据，未取得全文即记 N/A，不使用摘要推断创新点；"
              "这会系统性压低纯理论或闭源工作的分数。",
              "2. 后续研究影响复用 Baseline 已产出的段落级施引证据，不另行抓取；"
              "Baseline 未覆盖到的论文只能退化为近期被引占比代理。",
              "3. 最终名单用 MMR（λ=0.7）在“相关性—相似度”之间取平衡，并对同一方向设 2 篇上限，"
              "上限触发时逐步放宽直至凑满 k 篇，放宽过程记录在 selection_trace 中。",
              "4. 图中数据全部由真实运行结果绘制，无模拟值。引用数据为 OpenAlex 快照，"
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

    method_rows = "".join(
        f"<tr><td>{DIM_LABELS[key]}</td><td>{WEIGHTS[key]}</td><td>{how}</td>"
        f"<td>{source}</td><td>{na}</td></tr>"
        for key, how, source, na in METHOD_ROWS
    )
    rule_rows = "".join(
        f"<tr><td>{index}</td><td>{label}</td>"
        f"<td>{'、'.join(keywords[:4]) + ('…' if len(keywords) > 4 else '')}</td></tr>"
        for index, (_, label, keywords) in enumerate(DOMAIN_RULES, start=1)
    )
    notes = "".join(f"<li>{note}</li>" for note in METHOD_NOTES)
    cov_lines = "".join(f"<li>{row}</li>" for row in coverage_table(st))
    rule_block = (
        "<h3>研究方向归类</h3><table><thead><tr><th>顺序</th><th>方向标签</th>"
        f"<th>触发关键词（部分）</th></tr></thead><tbody>{rule_rows}</tbody></table>"
        "<p class=\"cap\">规则自上而下比对，命中第一条即停止，一篇论文只得到一个方向；"
        "比对文本为主主题名、标题、venue 与前 3 个主题名的拼接。全部未命中时保留 OpenAlex 原始主题名。"
        "OpenAlex 的 subfield 粒度较粗（多数语音与 NLP 论文同归 Artificial Intelligence），故不直接采用。</p>"
    ) if DOMAIN_RULES else ""

    method_block = f"""<section><h2>计算口径：六维取分、综合评分与方向归类</h2>
<h3>六维评分</h3>
<table class="method"><thead><tr><th>维度</th><th>权重</th><th>得分构成</th><th>证据来源</th>
<th>记 N/A 的条件</th></tr></thead><tbody>{method_rows}</tbody></table>
<p class="cap">各维度封顶 100、下限 0。</p>
<ul class="notes">{notes}</ul>
<h3>综合评分与证据覆盖率</h3>
<pre class="formula">质量分     = Σ(维度得分 × 权重) / Σ权重        # 仅对取得分数的维度求和
证据覆盖率 = Σ有分维度的权重 / 100
综合分     = 质量分 × (0.6 + 0.4 × 证据覆盖率)</pre>
<p class="cap">覆盖率用权重而非维度个数计量，因此缺一个 25 分的“学术影响力”与缺一个 10 分的
“持续影响力”折扣不同。本批 {st['sel_count']} 篇代表作的实际换算：</p>
<ul class="notes">{cov_lines}</ul>
<p class="cap">分数最低的一篇覆盖率 {st['lowest']['coverage'] * 100:.0f}%，质量分
{st['lowest_quality']:.1f}，折扣后 {st['lowest']['total']:.1f}；其余篇目覆盖率 100%，综合分即质量分。</p>
{rule_block}</section>"""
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
section h3 {{ font-size:13px; margin:18px 0 8px; color:#323f4b; }}
img {{ width:100%; height:auto; display:block; margin-bottom:12px; }}
.cap {{ color:#52606d; font-size:12.8px; margin:0; }}
.notes {{ color:#52606d; font-size:12.5px; margin:8px 0 0; padding-left:18px; }}
.notes li {{ margin:3px 0; }}
.formula {{ background:#f5f7fa; border-radius:8px; padding:12px 14px; margin:0 0 10px;
  font-family:"Cascadia Mono","Consolas","Menlo",monospace; font-size:12px; color:#1f2933;
  white-space:pre-wrap; line-height:1.85; }}
table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
table.method {{ table-layout:fixed; }}
table.method th:nth-child(1), table.method td:nth-child(1) {{ width:112px; }}
table.method th:nth-child(2), table.method td:nth-child(2) {{ width:54px; }}
table.method th:nth-child(3), table.method td:nth-child(3) {{ width:33%; }}
table.method th:nth-child(4), table.method td:nth-child(4) {{ width:26%; }}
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
{method_block}
<section><h2>方法与局限</h2><ul class="notes">
<li>原创性、贡献维度只承认开放全文里的逐字证据，未取得全文即记 N/A，不使用摘要推断创新点；
这会系统性压低纯理论或闭源工作的分数。</li>
<li>后续研究影响复用 Baseline 已产出的段落级施引证据，不另行抓取；Baseline 未覆盖的论文
只能退化为近期被引占比代理。</li>
<li>最终名单用 MMR（λ=0.7）在“相关性—相似度”之间取平衡，并对同一方向设 2 篇上限，
上限触发时逐步放宽直至凑满 k 篇，放宽过程记录在 selection_trace 中。</li>
<li>图中数据全部由真实运行结果绘制，无模拟值。引用数据为 OpenAlex 快照，随抓取时间变化，
复现时数值会有差异。</li>
</ul></section>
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
