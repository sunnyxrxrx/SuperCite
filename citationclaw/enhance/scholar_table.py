"""重建 dashboard 的「知名学者画像一览」，并同步依赖学者数据的计数与图表。

两处用途：

1. 新跑：数据在导出阶段已归一（``enhance.scholars``），本节由看板自身渲染，
   本模块用于核对与复算；
2. 老结果：在不重跑 LLM 的前提下，用归一后的记录替换原有表格、层级图与计数，
   使页面自洽。

表格 markup、徽章与国别标签沿用 ``dashboard_generator`` 的实现，不另写一套样式。
"""
from __future__ import annotations

import json
import re
from urllib.parse import quote
from typing import Iterable, Sequence

from citationclaw.core.dashboard_generator import TIER_CHART_COLORS, TIER_CHART_ORDER, DashboardGenerator
from citationclaw.enhance import scholars

CARD_ID = "scholar-table-card"
CARD_TITLE = (
    "引用论文中出现的权威学者详细信息"
    "（AI 检索 + 规则复核；层级按荣誉原文判定，标注为“未达判定标准”的记录仅为核查留痕）"
)
_TIER_SORT = {tier: index for index, tier in enumerate(
    [scholars.TIER_ACADEMICIAN_CN, scholars.TIER_ACADEMICIAN_OTHER, scholars.TIER_AWARD,
     scholars.TIER_FELLOW, scholars.TIER_TALENT, scholars.TIER_INDUSTRY,
     scholars.TIER_LEADERSHIP, scholars.TIER_UNQUALIFIED]
)}


def _esc(text: str) -> str:
    """HTML 转义。"""

    return (str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _valid_country(value: str) -> str:
    """过滤掉被误填成职务 / 机构的国家字段。"""

    text = str(value or "").strip()
    if not text or text.lower() in {"nan", "none", "null", "-"}:
        return ""
    if len(text) > 8 or any(key in text for key in
                            ("教授", "研究员", "主任", "院长", "Professor", "Director")):
        return ""
    return text


def group_records(records: Sequence[dict]) -> list[dict]:
    """把逐（学者, 施引论文）的记录按学者合并成表格行。

    Args:
        records: 已归一的学者记录，字段为 ``Name`` / ``Institution`` / ``Country`` /
            ``Title`` / ``PaperTitle`` / ``PaperLink`` / ``两院院士/其他院士/Fellow``。

    Returns:
        每位学者一条，含合并后的论文列表与最完整的荣誉原文。
    """

    groups: dict[str, dict] = {}
    for row in records:
        name = str(row.get("Name") or "").strip()
        if not name:
            continue
        tier = str(row.get("两院院士/其他院士/Fellow") or "").strip()
        entry = groups.setdefault(name, {
            "name": name,
            "institution": "",
            "country": "",
            "title": "",
            "tier": tier,
            "papers": [],
        })
        if _TIER_SORT.get(tier, 99) < _TIER_SORT.get(entry["tier"], 99):
            entry["tier"] = tier
        institution = str(row.get("Institution") or "").strip()
        if institution and (not entry["institution"] or len(institution) > len(entry["institution"])):
            entry["institution"] = institution
        if not entry["country"]:
            entry["country"] = _valid_country(row.get("Country") or "")
        honors = str(row.get("Title") or "").strip()
        if len(honors) > len(entry["title"]):
            entry["title"] = honors
        paper = str(row.get("PaperTitle") or "").strip()
        if paper and paper not in entry["papers"]:
            entry["papers"].append(paper)

    ordered = sorted(groups.values(), key=lambda item: (_TIER_SORT.get(item["tier"], 99), item["name"]))
    return ordered


def summarize(records: Sequence[dict]) -> dict:
    """复算页面上依赖学者数据的三个量：人数、院士/Fellow 人数、层级分布。"""

    groups = group_records(records)
    level_counter: dict[str, int] = {}
    for item in groups:
        level_counter[item["tier"]] = level_counter.get(item["tier"], 0) + 1
    fellow_count = sum(count for tier, count in level_counter.items() if tier in scholars.TOP_TIERS)
    return {
        "unique_scholars": len(groups),
        "fellow_count": fellow_count,
        "level_counter": level_counter,
    }


def render_rows(groups: Sequence[dict], desc_lookup: dict, title_to_link: dict) -> str:
    """渲染表格行，含可折叠的引用描述。"""

    rows = ""
    for index, item in enumerate(groups, 1):
        badge_class, badge_label = DashboardGenerator._level_badge(item["tier"])
        name = item["name"]
        name_url = f'https://scholar.google.com/scholar?q="{name.replace(" ", "+")}"'
        name_html = (f'<a href="{name_url}" target="_blank" rel="noopener" '
                     f'style="color:var(--text-body);text-decoration:none;'
                     f'border-bottom:1px dashed var(--border2)">{_esc(name)}</a>')

        institution = item["institution"]
        if institution and institution not in ("nan", "None", "未知", "未知机构"):
            inst_url = f'https://www.google.com/search?q={institution.replace(" ", "+")}'
            inst_html = (f'<a href="{inst_url}" target="_blank" rel="noopener" '
                         f'style="color:var(--text-body);text-decoration:none;'
                         f'border-bottom:1px dashed var(--border2);font-size:11.5px">'
                         f'{_esc(institution[:35])}{"…" if len(institution) > 35 else ""}</a>')
        else:
            inst_html = '<span style="color:var(--text-light);font-size:11px">—</span>'

        paper_html = ""
        for paper in item["papers"]:
            label = _esc(paper[:45]) + ("…" if len(paper) > 45 else "")
            link = (title_to_link.get(paper) or "").strip()
            if link and link not in ("nan", "None"):
                paper_html += (f'<a href="{link}" target="_blank" rel="noopener" '
                               f'style="font-size:10px;color:var(--accent);text-decoration:none;'
                               f'display:block;margin:1px 0">{label}</a>')
            else:
                paper_html += (f'<span style="font-size:10px;color:var(--text-light);'
                               f'display:block;margin:1px 0">{label}</span>')
        if not paper_html:
            paper_html = '<span style="color:var(--text-light);font-size:10px">—</span>'

        descriptions: list[str] = []
        for paper in item["papers"]:
            for desc in desc_lookup.get(paper, []):
                if desc and desc not in descriptions:
                    descriptions.append(desc)
        descriptions = [d for d in descriptions if "未在" not in d and "参考文献条目" not in d]
        if descriptions:
            merged = _esc("\n\n— — —\n\n".join(descriptions))
            button = (f'<button class="desc-btn" onclick="toggleDesc(\'desc_{index}\')">'
                      f'{"查看 (" + str(len(descriptions)) + ")" if len(descriptions) > 1 else "查看"} ▾</button>')
            desc_row = (f'\n        <tr id="desc_{index}" class="desc-row" style="display:none">'
                        f'\n          <td colspan="8"><div class="md-content">{merged}</div></td>'
                        f'\n        </tr>')
        else:
            button = ""
            desc_row = ""

        rows += f"""
        <tr>
          <td style="color:var(--text-light);font-size:11px">{str(index).zfill(2)}</td>
          <td class="sname">{name_html}</td>
          <td>{inst_html}</td>
          <td>{DashboardGenerator._country_badge(item["country"])}</td>
          <td><span class="badge {badge_class}">{badge_label}</span></td>
          <td class="stitle">{_esc(item["title"][:90])}</td>
          <td style="max-width:180px">{paper_html}</td>
          <td>{button}</td>
        </tr>{desc_row}"""
    return rows


def render_card(groups: Sequence[dict], desc_lookup: dict, title_to_link: dict) -> str:
    """渲染整张卡片（标题 + 表格）。"""

    rows = render_rows(groups, desc_lookup, title_to_link)
    return f"""<div class="card grid-1" id="{CARD_ID}">
  <div class="card-title"><div class="card-title-dot"></div>{CARD_TITLE}</div>
  <div style="overflow-x:auto">
    <table class="scholar-table">
      <thead><tr><th>#</th><th>学者</th><th>机构</th><th>国家/地区</th><th>层级</th><th>头衔 / 荣誉</th><th>施引论文</th><th>引用描述</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </div>
</div>"""


def replace_card(soup, groups: Sequence[dict], desc_lookup: dict, title_to_link: dict) -> bool:
    """把页面里的学者卡片换成按归一数据渲染的版本。

    Args:
        soup: BeautifulSoup 文档（原地修改）。
        groups: ``group_records`` 的输出。
        desc_lookup: 目标论文标题 → 引用描述列表。
        title_to_link: 目标论文标题 → 链接。

    Returns:
        是否找到并替换了目标卡片。
    """

    from bs4 import BeautifulSoup

    title = soup.find(class_="section-title",
                      string=lambda value: bool(value) and "知名学者画像一览" in value)
    if title is None:
        return False
    header = title.find_parent(class_="section-header")
    if header is None:
        return False
    card = header.find_next_sibling("div", class_="card")
    if card is None:
        return False
    new_card = BeautifulSoup(render_card(groups, desc_lookup, title_to_link), "html.parser").find(
        "div", id=CARD_ID)
    card.replace_with(new_card)
    return True


def sync_stat_items(soup, stats: dict) -> list[dict]:
    """更新顶部统计条里的两个人数。"""

    repairs: list[dict] = []
    targets = {"知名学者数量": stats["unique_scholars"], "院士 / Fellow": stats["fellow_count"]}
    for label, value in targets.items():
        for item in soup.select("div.stat-item"):
            label_node = item.find(class_="stat-label")
            if label_node is None or label_node.get_text(strip=True) != label:
                continue
            number = item.find(class_="stat-num")
            if number is None:
                continue
            before = number.get_text(strip=True)
            if before != str(value):
                number.string = str(value)
                repairs.append({"where": f"stat:{label}", "from": before, "to": str(value)})
    return repairs


_COUNT_PATTERNS = (
    # 头部副标题：基于 98 篇引用论文与 86 位知名学者（含 55 位院士/Fellow）
    (re.compile(r"与 (\d+) 位知名学者（含 (\d+) 位院士/Fellow）"),
     lambda m, s: f"与 {s['unique_scholars']} 位知名学者（含 {s['fellow_count']} 位院士/Fellow）"),
    # 洞察卡与内置问答语料：共涉及 86 位知名学者，其中院士/Fellow 达 55 人（约 64%）
    (re.compile(r"(\d+)位知名学者，其中院士/Fellow达(\d+)人（约(\d+)%）"),
     lambda m, s: (f"{s['unique_scholars']}位知名学者，其中院士/Fellow达{s['fellow_count']}人"
                   f"（约{round(s['fellow_count'] / s['unique_scholars'] * 100) if s['unique_scholars'] else 0}%）")),
    (re.compile(r"(\d+) 位知名学者引用"),
     lambda m, s: f"{s['unique_scholars']} 位知名学者引用"),
    (re.compile(r"共来自(\d+)位知名学者"),
     lambda m, s: f"共来自{s['unique_scholars']}位知名学者"),
    (re.compile(r"其中院士/Fellow (\d+) 位"),
     lambda m, s: f"其中院士/Fellow {s['fellow_count']} 位"),
)


def sync_count_text(html: str, stats: dict) -> tuple[str, list[dict]]:
    """同步散文中由统计插值而来的数字。

    只改写句式固定、含义明确的计数短语；每处替换都记入返回的修补清单。
    """

    repairs: list[dict] = []
    for pattern, builder in _COUNT_PATTERNS:
        def _replace(match, builder=builder, pattern=pattern):
            new = builder(match, stats)
            if new != match.group(0):
                repairs.append({"where": "prose", "pattern": pattern.pattern,
                                "from": match.group(0), "to": new})
            return new

        html = pattern.sub(_replace, html)
    return html, repairs


def sync_tier_chart(html: str, level_counter: dict) -> tuple[str, list[dict]]:
    """按新的层级分布重画头部层级环形图。"""

    start = html.find("document.getElementById('cFellow')")
    if start < 0:
        return html, []
    end = html.find("});", start)
    block = html[start:end]
    labels, values, backgrounds, borders = [], [], [], []
    for tier in TIER_CHART_ORDER:
        count = level_counter.get(tier, 0)
        if not count:
            continue
        border, background = TIER_CHART_COLORS.get(tier, ("#94a3b8", "rgba(148,163,184,0.5)"))
        labels.append(f"{tier} {count}人")
        values.append(count)
        backgrounds.append(background)
        borders.append(border)

    new_block = re.sub(r"labels: \[[^\]]*\]", "labels: " + json.dumps(labels, ensure_ascii=False), block, count=1)
    new_block = re.sub(r"data: \[[^\]]*\]", "data: " + json.dumps(values), new_block, count=1)
    new_block = re.sub(r"backgroundColor: \[[^\]]*\]",
                       "backgroundColor: [" + ",".join(f"'{item}'" for item in backgrounds) + "]",
                       new_block, count=1)
    new_block = re.sub(r"borderColor: \[[^\]]*\]",
                       "borderColor: [" + ",".join(f"'{item}'" for item in borders) + "]",
                       new_block, count=1)
    repairs = [{"where": "chart:cFellow", "labels": labels, "data": values}]
    return html[:start] + new_block + html[end:], repairs


def repair_search_links(soup) -> list[dict]:
    """修复被写坏的 Google Scholar 链接。

    旧版把姓名直接塞进 ``href`` 的引号里，解析后姓名会变成标签属性
    （``target="_blank" 刘云浩""=""``），链接本身为空。这里按可见文字重建链接，
    并清掉这些多余属性。

    Args:
        soup: BeautifulSoup 文档（原地修改）。

    Returns:
        修补清单。
    """

    repairs: list[dict] = []
    allowed = {"href", "target", "rel", "style", "class"}
    for anchor in soup.find_all("a"):
        href = str(anchor.get("href") or "")
        if "scholar.google.com/scholar?q=" not in href:
            continue
        text = anchor.get_text(strip=True)
        if not text:
            continue
        extra = {key: value for key, value in anchor.attrs.items() if key not in allowed}
        empty_query = href.rstrip("/").endswith("?q=") or href.endswith('?q="')
        if not extra and not empty_query:
            continue
        for key in extra:
            anchor.attrs.pop(key, None)
        if empty_query:
            anchor["href"] = "https://scholar.google.com/scholar?q=" + quote(text)
        repairs.append({"where": "link", "name": text, "href": anchor["href"]})
    return repairs


def load_desc_lookup(rows: Iterable[dict]) -> dict[str, list[str]]:
    """从施引记录构造（目标论文 → 引用描述）查表。"""

    lookup: dict[str, list[str]] = {}
    for row in rows:
        paper = str(row.get("Paper_Title") or "").strip()
        description = str(row.get("Citing_Description") or "").strip()
        if not paper or not description:
            continue
        if description.upper() in {"NONE", "NAN", "N/A", "NA"}:
            continue
        bucket = lookup.setdefault(paper, [])
        if description not in bucket:
            bucket.append(description)
    return lookup


def load_title_to_link(records: Iterable[dict]) -> dict[str, str]:
    """从学者记录构造（目标论文 → 链接）查表。"""

    mapping: dict[str, str] = {}
    for row in records:
        paper = str(row.get("PaperTitle") or "").strip()
        link = str(row.get("PaperLink") or "").strip()
        if paper and link and paper not in mapping:
            mapping[paper] = link
    return mapping
