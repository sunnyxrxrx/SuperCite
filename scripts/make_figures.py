"""TASK 3：代表作评价的可视化图表（真实数据，无模拟）。

用法::

    python scripts/make_figures.py \
        --data "D:/Area_Gurking/work_file/CitationClaw分析/output/papers/figure_data.json" \
        --out "D:/Area_Gurking/work_file/CitationClaw分析/plot"

产出 6 张 PNG + 一个可直接打开的 HTML 图册。
"""
from __future__ import annotations

import argparse
import base64
import json
import math
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager

INK = "#1f2933"
MUTED = "#7b8794"
GRID = "#e4e7eb"
ACCENT = "#b4232c"      # 中国学术图表习惯：强调/正向用红
ACCENT_2 = "#2f6f9f"
ACCENT_3 = "#c9a227"
PALETTE = ["#b4232c", "#2f6f9f", "#c9a227", "#4f8a5b", "#7d5ba6", "#c46a3a", "#5b7c8d", "#8c6d46"]


def setup_style() -> None:
    candidates = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Source Han Sans SC", "DejaVu Sans"]
    available = {font.name for font in font_manager.fontManager.ttflist}
    chosen = [name for name in candidates if name in available]
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": chosen or ["DejaVu Sans"],
        "axes.unicode_minus": False,
        "figure.dpi": 160,
        "savefig.dpi": 220,
        "axes.edgecolor": GRID,
        "axes.labelcolor": INK,
        "text.color": INK,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "axes.titlesize": 13,
        "axes.titleweight": "bold",
        "axes.labelsize": 10,
        "font.size": 9,
        "legend.fontsize": 8,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
    })


def _shorten(text: str, limit: int) -> str:
    """按词边界截断长标题，避免出现半个单词加冒号的断口。"""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut:
        head = cut[: cut.rfind(" ")]
        # 词边界回溯太狠（丢掉超过四成长度）时宁可按字符硬截，避免只剩一个词
        if len(head) >= limit * 0.6:
            cut = head
    return cut.rstrip(" -:,;") + "…"


def _clean(ax, grid_axis: str = "y") -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.grid(axis=grid_axis, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def fig_citation_distribution(data, out: Path) -> Path:
    all_cites = np.array([c for c in data["citation_distribution"]["all"] if c > 0], dtype=float)
    pool_cites = np.array([c for c in data["citation_distribution"]["pool"] if c > 0], dtype=float)
    bins = np.logspace(0, math.log10(max(all_cites.max(), 10)) + 0.1, 26)

    fig, axes = plt.subplots(1, 2, figsize=(11, 4.1), gridspec_kw={"width_ratios": [1.25, 1]})
    ax = axes[0]
    ax.hist(all_cites, bins=bins, color="#cbd2d9", edgecolor="white", label=f"全部论文（n={len(all_cites)}）")
    ax.hist(pool_cites, bins=bins, color=ACCENT, alpha=0.78, edgecolor="white", label=f"候选池（n={len(pool_cites)}）")
    ax.set_xscale("log")
    ax.set_xlabel("被引次数（对数刻度）")
    ax.set_ylabel("论文数量")
    ax.set_title("Fig 1  被引量分布：典型长尾结构", loc="left")
    ax.legend(frameon=False, loc="upper right")
    _clean(ax)
    median = float(np.median(all_cites)) if len(all_cites) else 0
    ax.axvline(median, color=MUTED, linestyle="--", linewidth=1)
    ax.annotate(f"中位数 {median:.0f}", xy=(median, ax.get_ylim()[1] * 0.72),
                xytext=(median * 1.25, ax.get_ylim()[1] * 0.72), color=MUTED, fontsize=8)

    ax2 = axes[1]
    ordered = np.sort(all_cites)[::-1]
    cumulative = np.cumsum(ordered) / ordered.sum() * 100
    ax2.plot(np.arange(1, len(ordered) + 1), cumulative, color=ACCENT_2, linewidth=1.8)
    ax2.set_xscale("log")
    ax2.set_xlabel("论文按被引降序排名（对数刻度）")
    ax2.set_ylabel("累计被引占比（%）")
    ax2.set_title("Fig 1b  引用集中度（洛伦兹曲线）", loc="left")
    ax2.set_ylim(0, 102)
    _clean(ax2)
    top10 = min(10, len(ordered))
    share = cumulative[top10 - 1]
    ax2.annotate(f"前 {top10} 篇贡献 {share:.0f}% 引用",
                 xy=(top10, share), xytext=(top10 * 1.6, max(8, share - 26)),
                 arrowprops={"arrowstyle": "->", "color": MUTED, "lw": 0.9}, fontsize=8, color=INK)
    fig.tight_layout()
    path = out / "fig1_citation_distribution.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def fig_timeline(data, out: Path) -> Path:
    points = data["timeline"]["all"]
    selected = {(year, title): cites for year, cites, title in data["timeline"]["selected"]}
    fig, ax = plt.subplots(figsize=(10.5, 4.6))
    years = [p[0] for p in points]
    cites = [max(p[1], 1) for p in points]
    sizes = [18 + 7 * math.log1p(c) for c in cites]
    ax.scatter(years, cites, s=sizes, color="#cbd2d9", edgecolor="white", linewidth=0.6,
               label="论文（面积 ∝ log 被引）", zorder=2)
    sel_years = [p[0] for p in points if p[2] in selected]
    sel_cites = [max(p[1], 1) for p in points if p[2] in selected]
    ax.scatter(sel_years, sel_cites, s=[40 + 9 * math.log1p(c) for c in sel_cites],
               color=ACCENT, edgecolor="white", linewidth=0.8, label="最终代表作", zorder=3)
    ax.set_yscale("log")
    ax.set_xlabel("发表年份")
    ax.set_ylabel("被引次数（对数刻度）")
    ax.set_title("Fig 2  发表时间线与被引强度：代表作横跨 2009–2025 年", loc="left")
    ax.legend(frameon=False, loc="upper left")
    _clean(ax, "both")
    for index, (year, cites_value, title) in enumerate(
            sorted(data["timeline"]["selected"], key=lambda x: -x[1])[:5]):
        # 靠近右边界的高被引代表作改为向左标注，避免文字被裁切；纵向交替错开减少重叠
        right_side = year > (max(years) - 8)
        offset = (-9, 6 + 12 * (index % 2)) if right_side else (9, 6 + 12 * (index % 2))
        ax.annotate(_shorten(title, 22), xy=(year, max(cites_value, 1)), xytext=offset,
                    textcoords="offset points", fontsize=7, color=INK,
                    ha="right" if right_side else "left", va="bottom")
    ax.margins(x=0.10, y=0.12)
    fig.tight_layout()
    path = out / "fig2_timeline.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def fig_area_distribution(data, out: Path) -> Path:
    counts = data["area_counts"][:12]
    labels = [item[0] for item in counts][::-1]
    values = [item[1] for item in counts][::-1]
    fig, ax = plt.subplots(figsize=(9.2, 4.6))
    bars = ax.barh(labels, values, color=ACCENT_2, height=0.62)
    for bar, value in zip(bars, values):
        ax.text(bar.get_width() + max(values) * 0.012, bar.get_y() + bar.get_height() / 2,
                str(value), va="center", fontsize=8, color=MUTED)
    ax.set_xlabel("论文数量")
    ax.set_title("Fig 3  全部论文的研究方向分布（共 %d 篇）" % sum(v for _, v in data["area_counts"]), loc="left")
    _clean(ax, "x")
    fig.tight_layout()
    path = out / "fig3_area_distribution.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def fig_ranking(data, out: Path) -> Path:
    # 画全量候选池：入选者可能因“早期经典”约束排在 15 名之外，截断会让图与名单对不上
    ranking = data["ranking"][::-1]
    labels = [_shorten(item["title"], 44) for item in ranking]
    values = [item["total"] for item in ranking]
    colors = [ACCENT if item["selected"] else "#cbd2d9" for item in ranking]
    fig, ax = plt.subplots(figsize=(10.4, 0.30 * len(ranking) + 1.9))
    bars = ax.barh(labels, values, color=colors, height=0.70)
    for bar, value in zip(bars, values):
        ax.text(bar.get_width() + 0.6, bar.get_y() + bar.get_height() / 2, f"{value:.1f}",
                va="center", fontsize=7, color=INK)
    ax.set_xlim(0, max(values) * 1.10)
    ax.tick_params(axis="y", labelsize=7.5)
    ax.set_xlabel("综合评分（100 分制，已含证据覆盖率折扣）")
    ax.set_title("Fig 4  候选池综合评分排名（红色为最终代表作）", loc="left")
    _clean(ax, "x")
    fig.tight_layout()
    path = out / "fig4_score_ranking.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def fig_radar(data, out: Path) -> Path:
    dims = data["dimensions"]
    labels = [item["label"] for item in dims]
    keys = [item["key"] for item in dims]
    angles = np.linspace(0, 2 * math.pi, len(labels), endpoint=False).tolist()
    angles += angles[:1]
    radar = data["radar"]
    half = math.ceil(len(radar) / 2)
    fig, axes = plt.subplots(1, 2, figsize=(11.4, 5.0), subplot_kw={"polar": True})
    for panel, group in enumerate((radar[:half], radar[half:])):
        ax = axes[panel]
        for index, item in enumerate(group):
            values = [item["scores"].get(key) or 0 for key in keys]
            values += values[:1]
            color = PALETTE[index % len(PALETTE)]
            ax.plot(angles, values, color=color, linewidth=1.6,
                    label=f"{_shorten(item['title'], 22)}（{item['subfield']}）")
            ax.fill(angles, values, color=color, alpha=0.07)
        ax.set_xticks(angles[:-1])
        ax.set_xticklabels(labels, fontsize=7.5, color=INK)
        ax.tick_params(axis="x", pad=1.5)
        ax.set_ylim(0, 100)
        ax.set_yticks([20, 40, 60, 80, 100])
        ax.set_yticklabels(["20", "40", "60", "80", "100"], fontsize=6.5, color=MUTED)
        ax.set_title(f"Fig 5{chr(97 + panel)}  代表作多维评分（{panel + 1}/{2}）", loc="left", pad=16)
        ax.grid(color=GRID, linewidth=0.8)
        ax.spines["polar"].set_color(GRID)
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.09), frameon=False, fontsize=7,
                  handlelength=1.6, labelspacing=0.35)
    fig.subplots_adjust(wspace=0.42)
    fig.tight_layout()
    path = out / "fig5_radar.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def fig_coverage(data, out: Path) -> Path:
    pool_areas, selected_areas = data["coverage"]
    areas = sorted(set(pool_areas) | set(selected_areas),
                   key=lambda a: (-selected_areas.count(a), -pool_areas.count(a), a))
    pool_counts = [pool_areas.count(a) for a in areas]
    selected_counts = [selected_areas.count(a) for a in areas]

    fig, ax = plt.subplots(figsize=(10.2, 4.8))
    x = np.arange(len(areas))
    width = 0.38
    ax.bar(x - width / 2, pool_counts, width, color="#cbd2d9", label="候选池")
    ax.bar(x + width / 2, selected_counts, width, color=ACCENT, label="最终代表作")
    for index, value in enumerate(selected_counts):
        if value:
            ax.text(x[index] + width / 2, value + 0.08, str(value), ha="center", fontsize=8, color=INK)
    ax.set_xticks(x)
    ax.set_xticklabels([_shorten(a, 18) for a in areas], rotation=18, ha="right", fontsize=8)
    ax.set_ylabel("论文数量")
    ax.set_title("Fig 6  研究方向的候选覆盖与最终入选（多样性约束：同一方向原则上不超过 2 篇）", loc="left")
    ax.legend(frameon=False)
    _clean(ax)
    fig.tight_layout()
    path = out / "fig6_area_coverage.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def build_gallery(paths: list[Path], html_path: Path, data: dict, title: str) -> Path:
    captions = {
        "fig1_citation_distribution.png": "被引量分布与引用集中度。左图按对数刻度展示全部 468 篇论文与 25 篇候选；右图给出累计占比，说明少数论文贡献了绝大部分引用。",
        "fig2_timeline.png": "发表时间线。横轴为年份，纵轴为被引（对数刻度），红点为最终代表作，可见入选论文同时覆盖早期经典与近两年成果。",
        "fig3_area_distribution.png": "全部论文的研究方向分布，方向标签由主题关键词规则生成。",
        "fig4_score_ranking.png": "候选池综合评分排名，分数已乘证据覆盖率折扣（0.6+0.4×覆盖率）。",
        "fig5_radar.png": "最终代表作在六个维度上的得分，未取得证据的维度不计分（连线上取 0 仅为绘图，报告中标注为 N/A）。",
        "fig6_area_coverage.png": "候选池与最终代表作的研究方向覆盖对比。",
    }
    cards = []
    for path in paths:
        encoded = base64.b64encode(path.read_bytes()).decode()
        cards.append(
            f'<section><h2>{path.stem.replace("_", " ")}</h2>'
            f'<p class="cap">{captions.get(path.name, "")}</p>'
            f'<img src="data:image/png;base64,{encoded}" alt="{path.name}"></section>'
        )
    summary_rows = "".join(
        f"<tr><td>{item['title'][:74]}</td><td>{item['total']}</td>"
        f"<td>{'入选' if item['selected'] else ''}</td><td>{item['subfield']}</td></tr>"
        for item in data["ranking"]
    )
    html = f"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8"><title>{title}</title>
<style>
:root {{ color-scheme: light; }}
body {{ margin:0; padding:40px 6vw; background:#fbfbf9; color:#1f2933;
  font-family:"Microsoft YaHei","PingFang SC","Noto Sans CJK SC",system-ui,sans-serif; line-height:1.65; }}
h1 {{ font-size:26px; margin:0 0 8px; letter-spacing:.5px; }}
.sub {{ color:#7b8794; font-size:13px; margin-bottom:32px; }}
section {{ background:#fff; border:1px solid #e4e7eb; border-radius:10px; padding:22px 24px; margin-bottom:24px; }}
section h2 {{ font-size:14px; margin:0 0 4px; color:#1f2933; font-weight:600; }}
.cap {{ color:#7b8794; font-size:12.5px; margin:0 0 14px; }}
img {{ width:100%; height:auto; display:block; }}
table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
th, td {{ text-align:left; padding:7px 10px; border-bottom:1px solid #eef1f4; }}
th {{ color:#7b8794; font-weight:600; }}
</style></head><body>
<h1>{title}</h1>
<div class="sub">生成时间 {datetime.now().strftime('%Y-%m-%d %H:%M')} · 数据来源 OpenAlex 与 CitationClaw Baseline 施引证据 · 图中数据均由真实结果绘制</div>
{''.join(cards)}
<section><h2>候选池评分明细</h2>
<table><thead><tr><th>论文</th><th>综合分</th><th>结果</th><th>研究方向</th></tr></thead>
<tbody>{summary_rows}</tbody></table></section>
</body></html>"""
    html_path.write_text(html, encoding="utf-8")
    return html_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, help="figure_data.json 路径")
    parser.add_argument("--out", required=True, help="图表输出目录")
    parser.add_argument("--title", default="俞凯（Kai Yu）代表作评价图表")
    args = parser.parse_args()

    setup_style()
    data = json.loads(Path(args.data).read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    paths = [
        fig_citation_distribution(data, out),
        fig_timeline(data, out),
        fig_area_distribution(data, out),
        fig_ranking(data, out),
        fig_radar(data, out),
        fig_coverage(data, out),
    ]
    gallery = build_gallery(paths, out / "index.html", data, args.title)
    for path in paths:
        print(path)
    print(gallery)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
