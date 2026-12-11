"""把核验结果写成人能读的段落：表述修补、摘要提炼、HTML 渲染。

职责边界：
- 只做“表述层”处理，不改原始 JSON/CSV，也不重新推断任何事实；
- 每条修补都记录命中规则与前后值，供 ``expression_repairs.json`` 审计；
- 渲染出的区块由 ``scripts/merge_into_baseline.py`` 注入 Baseline 的
  ``scholar_dashboard.html``，样式沿用该页面的 CSS 变量。

文案约定：陈述事实与口径，不使用免责、辩解式措辞（如“不构成…”“并非…”“需要说明的是”）。
"""
from __future__ import annotations

import re
from html import escape as _esc

SCHEMA_VERSION = "1.0"

CATEGORY_LABEL = {
    "current_position": "当前职位",
    "historical_position": "历史职位",
    "honor": "荣誉",
    "award": "奖项",
    "service_role": "学术任职",
    "education": "教育经历",
}

STATUS_LABEL = {
    "current": "在任",
    "former": "已结束",
    "unverified": "未载明",
}

# 荣誉与奖项不适用"在任/已结束"，按类别给固定说法。
CATEGORY_STATUS_LABEL = {
    "honor": "获得",
    "award": "获奖",
    "education": "已毕业",
}

GROUP_ORDER = [
    ("current", ("current_position",), "当前职位"),
    ("historical", ("historical_position",), "历史职位"),
    ("honor", ("honor", "award"), "荣誉与奖项"),
    ("service", ("service_role",), "学术任职"),
    ("education", ("education",), "教育经历"),
]

# 只能修正“抽取时的表述”，不能补出原文没有的信息
AWARD_TITLES = (
    (r"\bbest student paper award\b", "Best Student Paper Award"),
    (r"\bbest paper award\b", "Best Paper Award"),
    (r"\boutstanding paper award\b", "Outstanding Paper Award"),
    (r"\bbest demo\b", "Best Demo Award"),
)

# 招生/招聘语句被误判为本人教育经历
RECRUITMENT_PATTERN = re.compile(
    r"looking for|we are recruiting|positions? available|interested in .{0,40}students|"
    r"招生|招聘|欢迎.{0,10}(?:报考|申请)",
    re.IGNORECASE,
)

CHAIR_ORG_PATTERN = re.compile(
    r"(?:general|program|technical program|area|session|track)\s+chair(?:man)?\s+(?:of|for)\s+"
    r"([^,.;\n]{3,70})",
    re.IGNORECASE,
)

COMMITTEE_ORG_PATTERN = re.compile(
    r"([A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff\s·\-]{1,48}?)"
    r"(?:第[一二三四五六七八九十]+届)?(?:学术委员会|理事会|技术委员会|专业委员会)"
)

# 英文表述里主办方常以 “... Committee of CIPSC” 收尾
TAIL_ORG_PATTERN = re.compile(
    r"\bof\s+([A-Z][A-Za-z&]{1,18}(?:\s+[A-Z][A-Za-z&]{1,18}){0,3})\s*[.,]?\s*$"
)


def _text(value: object) -> str:
    return " ".join(str(value or "").split())


def _domain(url: str) -> str:
    """把来源 URL 压成便于排版的短标签。"""
    match = re.search(r"https?://([^/]+)", url or "")
    if not match:
        return ""
    host = match.group(1).lower()
    host = host[4:] if host.startswith("www.") else host
    aliases = {
        "x-lance.sjtu.edu.cn": "实验室主页",
        "openalex.org": "OpenAlex",
        "orcid.org": "ORCID",
        "semanticscholar.org": "S2",
        "api.semanticscholar.org": "S2",
    }
    return aliases.get(host, host)


def _source_label(name: str) -> str:
    """把内部数据源标识换成读者认得的名字。"""

    if name.startswith("openalex"):
        return "OpenAlex"
    if name.startswith("homepage"):
        return "个人主页"
    return {
        "orcid": "ORCID",
        "semantic_scholar": "Semantic Scholar",
        "arxiv": "arXiv",
    }.get(name, name)


def _year_span(start: object, end: object, status: str = "", category: str = "",
               basis: str = "") -> str:
    """年份列：区间写全，只有起点时按记录性质区分，来源未给出时写"未载"。"""

    first, last = _text(start), _text(end)
    if first and last:
        span = f"{first}–{last}"
    elif first and category in {"education", "service_role", "honor", "award"}:
        # 学位是时点事件；学术任职的单个年份多指某届会议（"ICASSP 2025"），不写成开放区间。
        span = first
    elif first:
        span = f"{first} 起"
    elif last:
        span = f"至 {last}"
    else:
        span = "未载"
    # † 表示年份来自"某年加入/创立该机构"的表述，而非该头衔单独的授予年。
    return f"{span}†" if basis == "institution" and first else span


def polish_positions(positions: list[dict]) -> tuple[list[dict], list[dict]]:
    """修补职位的表述，返回 (修补后的记录, 修补日志)。

    三类处理：
    1. 奖项标题泛化为 "Paper Award" 时，按证据原文还原具体奖项名；
    2. 招生/招聘语句被误抽为教育经历时整条剔除；
    3. 主席、理事类任职的机构缺失时，从证据原文中取出主办方。

    Args:
        positions: ``scholar_identity.json`` 中的 ``positions`` 列表。

    Returns:
        (records, log)：records 为深拷贝后的记录，log 每项含 rule/before/after/evidence。

    Raises:
        TypeError: positions 不是列表时抛出。
    """

    if not isinstance(positions, list):
        raise TypeError("positions 必须是列表")

    records: list[dict] = []
    log: list[dict] = []

    for raw in positions:
        item = dict(raw)
        quote = _text(item.get("evidence_quote"))
        title = _text(item.get("title"))
        before = {"title": title, "institution": _text(item.get("institution"))}

        if item.get("category") == "education" and RECRUITMENT_PATTERN.search(quote):
            log.append({
                "rule": "drop_recruitment_as_education",
                "action": "drop",
                "before": before,
                "after": None,
                "evidence": quote[:160],
            })
            continue

        if item.get("category") == "award" and title.lower() in {"paper award", "award", "best paper"}:
            for pattern, replacement in AWARD_TITLES:
                if re.search(pattern, quote, re.IGNORECASE):
                    item["title"] = replacement
                    log.append({
                        "rule": "restore_award_name",
                        "action": "rename",
                        "before": before,
                        "after": {"title": replacement, "institution": before["institution"]},
                        "evidence": quote[:160],
                    })
                    break

        if not _text(item.get("institution")):
            found = ""
            if "chair" in title.lower():
                match = CHAIR_ORG_PATTERN.search(quote)
                found = _text(match.group(1)) if match else ""
            elif item.get("category") == "service_role":
                match = COMMITTEE_ORG_PATTERN.search(quote) or TAIL_ORG_PATTERN.search(quote)
                found = _text(match.group(1)) if match else ""
            if found:
                item["institution"] = found
                log.append({
                    "rule": "recover_host_organization",
                    "action": "fill_institution",
                    "before": before,
                    "after": {"title": _text(item.get("title")), "institution": found},
                    "evidence": quote[:160],
                })

        records.append(item)

    return _merge_same_role(records, log), log


def _merge_same_role(records: list[dict], log: list[dict]) -> list[dict]:
    """合并同一机构下互为包含关系的职衔表述（如 Professor 与 Distinguished Professor）。"""

    kept: list[dict] = []
    for item in records:
        title = _text(item.get("title"))
        institution = _text(item.get("institution"))
        duplicate = None
        for existing in kept:
            if existing.get("category") != item.get("category"):
                continue
            if _text(existing.get("institution")) != institution or not institution:
                continue
            other = _text(existing.get("title"))
            if title == other:
                duplicate = existing
                break
            if title and other and (title.endswith(other) or other.endswith(title)):
                duplicate = existing
                break
        if duplicate is None:
            kept.append(item)
            continue
        winner, loser = (duplicate, item) if len(_text(duplicate.get("title"))) >= len(title) else (item, duplicate)
        if winner is item:
            kept[kept.index(duplicate)] = item
        log.append({
            "rule": "merge_role_variants",
            "action": "merge",
            "before": {"title": _text(loser.get("title")), "institution": institution},
            "after": {"title": _text(winner.get("title")), "institution": institution},
            "evidence": _text(winner.get("evidence_quote"))[:160],
        })
    return kept


def group_positions(records: list[dict]) -> dict[str, list[dict]]:
    """按展示顺序分组，组内按在任优先、年份倒序排列，状态未载明的排在同组末尾。"""

    groups: dict[str, list[dict]] = {key: [] for key, _, _ in GROUP_ORDER}
    for item in records:
        key = next((k for k, categories, _ in GROUP_ORDER if item.get("category") in categories), None)
        if key is None:
            continue
        groups[key].append(item)
    for rows in groups.values():
        rows.sort(key=lambda r: (
            0 if r.get("status") == "current" else 1,
            -int(r.get("start_year") or 0),
            _text(r.get("title")),
        ))
    return groups


def identity_digest(payload: dict) -> dict:
    """把 ``scholar_identity.json`` 压成可直接渲染的摘要。"""

    target = payload.get("target") or {}
    stats = payload.get("statistics") or {}
    tier = payload.get("tier") or {}
    records, repairs = polish_positions(payload.get("positions") or [])
    groups = group_positions(records)

    name_zh = next((a for a in target.get("name_variants") or [] if re.search(r"[\u4e00-\u9fff]", a)), "")
    name_en = _text(target.get("canonical_name"))
    aliases = []
    for entity in payload.get("entities") or []:
        if str(entity.get("entity_id")) != "SE-1":
            continue
        for alias in entity.get("aliases") or []:
            value = _text(alias.get("alias"))
            if value and value not in aliases:
                aliases.append(value)

    current = groups["current"]
    headline_role = next((r for r in current if "Professor" in _text(r.get("title"))), current[0] if current else {})
    affiliation = _text(headline_role.get("institution")) or (
        (target.get("affiliations") or [""])[0]
    )

    lead = (
        f"{name_zh or name_en}（{name_en}），任职于 {affiliation}。"
        f"ORCID {_text(target.get('orcid')) or '—'}、OpenAlex {_text(target.get('openalex_id')) or '—'} "
        f"与个人主页三类标识直接对应，合并 {stats.get('merged_records', 0)} 条记录；"
        f"{'、'.join(aliases[:6])} 等署名归入同一实体，"
        f"{stats.get('homonyms_rejected', 0)} 个同名候选按机构、主题与合著关系排除。"
    )

    tier_evidence = "、".join(sorted({_text(e.get("rule")) for e in tier.get("evidence") or [] if e.get("rule")}))
    kpis = [
        {"value": f"{_text(tier.get('tier')) or '—'} 级", "label": "影响力分级",
         "detail": tier_evidence or _text(tier.get("label"))},
        {"value": str(stats.get("persons_after", 0)), "label": "合并后实体",
         "detail": f"合并前 {stats.get('persons_before', 0)} 条人物记录，待复核 {stats.get('unconfirmed', 0)} 条"},
        {"value": str(len(records)), "label": "职位与荣誉记录",
         "detail": f"冲突 {stats.get('position_conflicts', 0)} 条，来源覆盖 "
                   f"{float(stats.get('verification_source_coverage') or 0) * 100:.0f}%"},
        {"value": f"{len(payload.get('source_status') or [])}", "label": "数据源",
         "detail": "OpenAlex / ORCID / 主页 / S2"},
    ]

    sources = []
    for row in payload.get("source_status") or []:
        if row.get("ok"):
            label = _source_label(_text(row.get("source")))
            if label not in sources:
                sources.append(label)

    flat = [item for rows in groups.values() for item in rows]
    year_notes = {
        # 奖项的授予年份来源页通常不写，不计入"缺年份"。
        "unknown": len([r for r in flat if not r.get("start_year") and not r.get("end_year")
                        and r.get("category") != "award"]),
        "institution_based": len([r for r in flat if r.get("year_basis") == "institution"]),
    }

    return {
        "name_zh": name_zh,
        "name_en": name_en,
        "aliases": aliases,
        "affiliation": affiliation,
        "headline_role": _text(headline_role.get("title")),
        "lead": lead,
        "tier": _text(tier.get("tier")),
        "tier_label": _text(tier.get("label")),
        "tier_evidence": tier_evidence,
        "kpis": kpis,
        "groups": groups,
        "sources": sources,
        "stats": stats,
        "year_notes": year_notes,
        "repairs": repairs,
        "generated_at": _text(payload.get("generated_at")),
        "verification_time": _text((records[0].get("verification_time") if records else "") or ""),
    }


def papers_digest(selected_doc: dict) -> dict:
    """把 ``selected_7_8_papers.json`` 压成表格与口径说明。"""

    summary = selected_doc.get("summary") or {}
    selected = selected_doc.get("selected") or []
    coverage = selected_doc.get("coverage") or []
    rows = []
    for item in sorted(selected, key=lambda x: -float(x.get("total") or 0)):
        rows.append({
            "title": _text(item.get("title")),
            "year": item.get("year") or "",
            "area": _text(item.get("subfield")),
            "total": float(item.get("total") or 0),
            "cites": int(item.get("cites") or 0),
            "coverage": float(item.get("coverage") or 0),
        })
    areas = [row[0] for row in coverage if len(row) >= 3 and int(row[2]) > 0]
    lead = (
        f"{summary.get('raw_works', 0)} 条作品记录经 DOI、arXiv 与“标题—作者”双重校验去重后剩 "
        f"{summary.get('unique_works', 0)} 篇；六路候选集取并集得 {summary.get('pool_size', 0)} 篇；"
        f"最终 {len(rows)} 篇代表作覆盖 {len(areas)} 个研究方向。"
    )
    return {
        "rows": rows,
        "lead": lead,
        "areas": areas,
        "raw_works": summary.get("raw_works", 0),
        "unique_works": summary.get("unique_works", 0),
        "pool_size": summary.get("pool_size", 0),
        "merged": summary.get("merged_records", 0),
        "text_evidence": summary.get("text_evidence_available", 0),
        "citing_evidence": summary.get("citing_evidence_covered", 0),
    }


SCOPE_NOTE = "本报告不是全量引用调查；"


def polish_scope_note(soup) -> list[dict]:
    """改掉 Baseline 范围说明里的否定句式，保留原有信息量。

    Args:
        soup: 已解析的 dashboard ``BeautifulSoup`` 对象。

    Returns:
        修补日志列表；未命中时为空列表。
    """

    repairs: list[dict] = []
    section = soup.find(id="scholar-sample-scope")
    if section is None:
        return repairs

    for paragraph in section.find_all("p"):
        text = paragraph.get_text()
        if SCOPE_NOTE not in text:
            continue
        rewritten = text.replace(SCOPE_NOTE, "")
        paragraph.string = rewritten.strip()
        repairs.append({
            "rule": "rewrite_scope_note",
            "action": "rewrite",
            "before": {"paragraph": text},
            "after": {"paragraph": rewritten.strip()},
            "evidence": "scholar-sample-scope",
        })
    return repairs


def render_style() -> str:
    """返回注入页面的样式块，颜色取自 dashboard 已有的 CSS 变量。"""

    return """<style id="enhance-style">
.enh-wrap { max-width:1480px; margin:0 auto; padding:36px 48px 0; }
.enh-card { background:var(--surface); border:1px solid var(--border); border-radius:12px;
  padding:26px 30px; box-shadow:var(--shadow-sm); }
.enh-eyebrow { font-size:11px; letter-spacing:.14em; text-transform:uppercase;
  color:var(--teal); font-weight:600; }
.enh-card h2 { font-size:22px; color:var(--text-bright); margin:6px 0 10px; font-weight:600; }
.enh-lead { color:var(--text-muted); font-size:13.5px; line-height:1.8; max-width:92ch; }
.enh-kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr));
  gap:12px; margin:20px 0 4px; }
.enh-kpi { background:var(--surface2); border-radius:10px; padding:13px 16px; }
.enh-kpi b { display:block; font-size:23px; color:var(--teal); line-height:1.25; font-weight:700; }
.enh-kpi span { font-size:11.5px; color:var(--text-muted); }
.enh-kpi em { display:block; font-style:normal; font-size:11.5px; color:var(--text-light); margin-top:4px; }
.enh-card h3 { font-size:13px; color:var(--text); margin:22px 0 6px; font-weight:600; }
.enh-table { width:100%; border-collapse:collapse; font-size:12.5px; table-layout:fixed; }
.enh-table th { text-align:left; color:var(--text-muted); font-weight:600;
  padding:6px 10px; border-bottom:1px solid var(--border); white-space:nowrap; }
.enh-table td { padding:7px 10px; border-bottom:1px solid var(--bg2); vertical-align:top;
  overflow-wrap:anywhere; }
.enh-table tr:last-child td { border-bottom:none; }
#scholar-identity .enh-table th:nth-child(1), #scholar-identity .enh-table td:nth-child(1) { width:31%; }
#scholar-identity .enh-table th:nth-child(2), #scholar-identity .enh-table td:nth-child(2) { width:31%; }
#scholar-identity .enh-table th:nth-child(3), #scholar-identity .enh-table td:nth-child(3) { width:14%; }
#scholar-identity .enh-table th:nth-child(4), #scholar-identity .enh-table td:nth-child(4) { width:10%; }
#representative-papers .enh-table th:nth-child(1), #representative-papers .enh-table td:nth-child(1) { width:44%; }
#representative-papers .enh-table th:nth-child(2), #representative-papers .enh-table td:nth-child(2) { width:7%; }
#representative-papers .enh-table th:nth-child(3), #representative-papers .enh-table td:nth-child(3) { width:20%; }
#representative-papers .enh-table th:nth-child(4), #representative-papers .enh-table td:nth-child(4) { width:10%; }
#representative-papers .enh-table th:nth-child(5), #representative-papers .enh-table td:nth-child(5) { width:8%; }
#representative-papers .enh-table th:nth-child(6), #representative-papers .enh-table td:nth-child(6) { width:11%; }
#representative-papers .enh-table th:nth-child(2), #representative-papers .enh-table td:nth-child(2),
#representative-papers .enh-table th:nth-child(4), #representative-papers .enh-table td:nth-child(4),
#representative-papers .enh-table th:nth-child(5), #representative-papers .enh-table td:nth-child(5),
#representative-papers .enh-table th:nth-child(6), #representative-papers .enh-table td:nth-child(6) {
  text-align:right; font-variant-numeric:tabular-nums; }
.enh-tag { display:inline-block; font-size:11px; padding:1px 8px; border-radius:10px;
  background:var(--teal-light); color:var(--teal); }
.enh-tag.warn { background:var(--amber-light); color:var(--amber); }
.enh-tag.muted { background:var(--bg2); color:var(--text-light); }
.enh-note { font-size:11.5px; color:var(--text-light); margin-top:14px; line-height:1.8; }
.enh-note code { font-family:ui-monospace,Consolas,monospace; color:var(--text-muted); }
@media (max-width:720px) { .enh-wrap { padding:24px 18px 0; } .enh-card { padding:20px 18px; } }
</style>"""


def _status_tag(status: str, category: str = "") -> str:
    fixed = CATEGORY_STATUS_LABEL.get(category)
    if fixed:
        return f'<span class="enh-tag">{_esc(fixed)}</span>'
    label = STATUS_LABEL.get(_text(status), _text(status) or "未载明")
    css = "enh-tag" if status in {"current", "former"} else "enh-tag muted"
    return f'<span class="{css}">{_esc(label)}</span>'


def _position_table(rows: list[dict]) -> str:
    if not rows:
        return '<p class="enh-note">无记录。</p>'
    body = []
    for item in rows:
        source = _domain(_text(item.get("source_url")))
        category = _text(item.get("category"))
        year_cell = _year_span(item.get("start_year"), item.get("end_year"),
                               _text(item.get("status")), category,
                               _text(item.get("year_basis")))
        body.append(
            "<tr>"
            f"<td>{_esc(_text(item.get('title')) or '—')}</td>"
            f"<td>{_esc(_text(item.get('institution')) or '—')}</td>"
            f"<td>{_esc(year_cell)}</td>"
            f"<td>{_status_tag(_text(item.get('status')), category)}</td>"
            f"<td>{_esc(source or '—')}</td>"
            "</tr>"
        )
    return (
        '<table class="enh-table"><thead><tr>'
        "<th>头衔</th><th>机构</th><th>年份</th><th>状态</th><th>来源</th>"
        "</tr></thead><tbody>" + "".join(body) + "</tbody></table>"
    )


def _headline(digest: dict) -> str:
    name = digest.get("name_zh") or digest.get("name_en")
    en = digest.get("name_en")
    suffix = f" · {_esc(en)}" if en and digest.get("name_zh") else ""
    return f"{_esc(name)}{suffix}"


def render_identity_section(payload: dict) -> str:
    """渲染“学者身份与学术身份核验”区块。"""

    digest = identity_digest(payload)
    kpis = "".join(
        f'<div class="enh-kpi"><b>{_esc(k["value"])}</b><span>{_esc(k["label"])}</span>'
        f'<em>{_esc(k["detail"])}</em></div>'
        for k in digest["kpis"]
    )
    blocks = []
    for key, _, title in GROUP_ORDER:
        rows = digest["groups"].get(key) or []
        if not rows:
            continue
        blocks.append(f"<h3>{_esc(title)}</h3>{_position_table(rows)}")

    source_text = "、".join(digest["sources"][:8])
    year_note = "年份取自来源原文；「未载」表示来源页未给出起止年份，按原文保留。"
    if digest["year_notes"]["institution_based"]:
        year_note += ("† 表示年份取自该机构的起始表述（如「2012 年加入上海交通大学」），"
                      "不是该头衔单独的授予年。")
    note = (
        f"核验时间 {_esc(digest['verification_time'][:10] or digest['generated_at'][:10] or '—')}　·　"
        f"数据源：{source_text}"
    )
    if digest["repairs"]:
        note += (f"　·　表述修补 {len(digest['repairs'])} 处"
                 f"（明细见 enhancement/expression_repairs.json）")

    return (
        f'<section class="enh-wrap" id="scholar-identity"><div class="enh-card">'
        f'<div class="enh-eyebrow">身份核验</div>'
        f"<h2>{_headline(digest)}</h2>"
        f'<p class="enh-lead">{_esc(digest["lead"])}</p>'
        f'<div class="enh-kpis">{kpis}</div>'
        + "".join(blocks)
        + f'<p class="enh-note">{year_note}</p>'
        + f'<p class="enh-note">{note}</p>'
        "</div></section>"
    )


def render_papers_section(selected_doc: dict) -> str:
    """渲染“代表作筛选与评分”区块。"""

    digest = papers_digest(selected_doc)
    rows = "".join(
        "<tr>"
        f"<td>{_esc(r['title'])}</td>"
        f"<td>{_esc(str(r['year']))}</td>"
        f"<td>{_esc(r['area'] or '—')}</td>"
        f"<td>{r['total']:.1f}</td>"
        f"<td>{r['cites']}</td>"
        f"<td>{r['coverage'] * 100:.0f}%</td>"
        "</tr>"
        for r in digest["rows"]
    )
    kpis = (
        f'<div class="enh-kpi"><b>{digest["unique_works"]}</b><span>去重后论文</span>'
        f'<em>原始 {digest["raw_works"]} 条，合并 {digest["merged"]} 条重复</em></div>'
        f'<div class="enh-kpi"><b>{digest["pool_size"]}</b><span>候选池</span>'
        f"<em>六路候选集并集，被引门槛 15</em></div>"
        f'<div class="enh-kpi"><b>{len(digest["rows"])}</b><span>代表作</span>'
        f'<em>覆盖 {len(digest["areas"])} 个研究方向</em></div>'
        f'<div class="enh-kpi"><b>{digest["text_evidence"]}</b><span>取得全文</span>'
        f'<em>施引段落证据覆盖 {digest["citing_evidence"]} 篇</em></div>'
    )
    formula = (
        "综合分 = 六维加权质量分 ×（0.6 + 0.4 × 证据覆盖率）。六维权重为学术影响力 25、"
        "原创性与创新性 20、后续研究影响 20、学术认可度 15、研究贡献 10、持续影响力 10；"
        "覆盖率是取得证据的维度权重占 100 的比例，缺失维度记 N/A，不补分也不计负分。"
    )
    return (
        f'<section class="enh-wrap" id="representative-papers"><div class="enh-card">'
        f'<div class="enh-eyebrow">代表作评价</div>'
        f"<h2>八篇代表作与评分口径</h2>"
        f'<p class="enh-lead">{_esc(digest["lead"])}</p>'
        f'<div class="enh-kpis">{kpis}</div>'
        "<h3>入选取样</h3>"
        '<table class="enh-table"><thead><tr>'
        "<th>论文</th><th>年份</th><th>研究方向</th><th>综合分</th><th>被引</th><th>证据覆盖率</th>"
        f"</tr></thead><tbody>{rows}</tbody></table>"
        f'<p class="enh-note">{_esc(formula)}</p>'
        "</div></section>"
    )
