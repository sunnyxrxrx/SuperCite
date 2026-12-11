"""Markdown 报告渲染：身份核验报告与代表作选择报告。

文案原则：只陈述数据里已有的内容；空值写"未取得/未检索到"，不补默认描述。
"""
from __future__ import annotations

import json
from datetime import datetime


def _md_table(headers: list[str], rows: list[list]) -> str:
    if not rows:
        return "_（无记录）_\n"
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        cells = []
        for cell in row:
            text = "" if cell is None else str(cell)
            text = text.replace("|", "\\|").replace("\n", " ").strip()
            if len(text) > 220:
                text = text[:217] + "…"
            cells.append(text)
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def _fmt(value, digits: int = 3) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def render_identity_report(payload: dict) -> str:
    target = payload["target"]
    stats = payload["statistics"]
    tier = payload["tier"]
    entities = payload["entities"]
    edges = payload["merge_edges"]
    positions = payload["positions"]
    conflicts = payload["position_conflicts"]

    lines: list[str] = []
    lines.append("# 学者身份消歧与职位核验报告\n")
    lines.append(f"- 生成时间：{payload['generated_at']}")
    lines.append(f"- 目标学者：**{target['canonical_name']}**（别名：{'、'.join(target['name_variants']) or '无'}）")
    lines.append(f"- ORCID：{target['orcid'] or '未提供'}；OpenAlex：{target['openalex_id'] or '未提供'}")
    lines.append(f"- 个人主页：{target['homepage'] or '未提供'}")
    lines.append(f"- 影响力分级：**{tier['tier']} 级 — {tier['label']}**\n")

    lines.append("## 1. 消歧结果概览\n")
    lines.append(_md_table(
        ["指标", "数值"],
        [
            ["抓取到的身份观测记录数", stats.get("records_total")],
            ["合并前人物记录数（判定为目标学者的部分）", stats.get("persons_before")],
            ["合并后实体数", stats.get("persons_after")],
            ["成功合并的记录数", stats.get("merged_records")],
            ["锚点直接合并数（ORCID / OpenAlex ID / 主页）", stats.get("anchor_merges")],
            ["同名但判定为不同人（含 ORCID 冲突）", stats.get("homonyms_rejected")],
            ["无法确认（保留待复核）", stats.get("unconfirmed")],
            ["职位记录数", stats.get("position_records")],
            ["其中现任职位 / 历任职位 / 荣誉 / 服务任职",
             f"{stats.get('current_positions')} / {stats.get('historical_positions')} / "
             f"{stats.get('honors')} / {len([r for r in positions if r['category'] == 'service_role'])}"],
            ["被否定语义抑制的候选（如“无…院士”）", stats.get("negated_candidates_suppressed")],
            ["职位冲突数", stats.get("position_conflicts")],
            ["职位来源覆盖率", f"{stats.get('verification_source_coverage', 0) * 100:.1f}%"],
        ],
    ))

    lines.append("\n## 2. 合并后的学者实体\n")
    rows = []
    for entity in [item for item in entities if item["status"] != "distinct"]:
        names = list(dict.fromkeys(alias["alias"] for alias in entity["aliases"]))
        rows.append([
            entity["entity_id"], entity["canonical_name"], entity["status"],
            len(entity["record_ids"]), "、".join(names),
            "、".join(entity["institutions"][:4]), _fmt(entity["confidence"], 2),
        ])
    lines.append(_md_table(["实体", "规范名", "状态", "记录数", "姓名变体", "机构", "置信度"], rows))

    reviews = [item for item in entities if item["status"] == "needs_review"]
    if reviews:
        lines.append("\n**待人工复核的实体**（仅有姓名一致，缺少机构/共同作者/标识符证据，按规则不合并）：\n")
        for item in reviews:
            lines.append(f"- `{item['entity_id']}`：来源 {', '.join(item['record_ids'])}；"
                         f"候选姓名 {item['canonical_name']}；机构证据为空。")

    rejected = [item for item in entities if item["status"] == "distinct"]
    lines.append(f"\n另有 **{len(rejected)}** 个同名候选被判定为不同人（未合并）。判定依据：无共享机构与研究主题、"
                 "无共同作者重叠，且 ORCID 与目标学者不同。示例：\n")
    lines.append(_md_table(
        ["候选", "机构", "为什么不是同一人"],
        [[item["canonical_name"], "、".join(item["institutions"][:2]) or "—",
          item["evidence"][0] if item["evidence"] else "无目标学者的 ORCID / OpenAlex ID / 主页，且机构与研究方向均不重合"]
         for item in rejected[:8]],
    ))
    if len(rejected) > 8:
        lines.append(f"\n_其余 {len(rejected) - 8} 条同名候选见 scholar_identity.json 的 entities 字段。_\n")

    lines.append("\n## 3. 合并决策明细（可回查）\n")
    edge_rows = []
    for edge in edges:
        if edge["decision"] == "distinct":
            continue
        signals = "；".join(
            f"{key}={_fmt(value.get('score'), 2)}({', '.join(map(str, value.get('detail', [])[:3]))})"
            for key, value in edge["signals"].items()
        )
        edge_rows.append([
            edge["right"], {"merge": "合并", "review": "待复核"}.get(edge["decision"], edge["decision"]),
            _fmt(edge["score"], 3),
            "；".join(edge["anchors"]) or "—", signals or "—", "；".join(edge["conflicts"]) or "—",
        ])
    lines.append(_md_table(["观测记录", "决策", "得分", "确定性锚点", "支持信号", "冲突"], edge_rows))
    rejected_edges = [edge for edge in edges if edge["decision"] == "distinct"]
    if rejected_edges:
        with_conflict = len([edge for edge in rejected_edges if edge["conflicts"]])
        lines.append(f"\n另有 {len(rejected_edges)} 条同名观测被判为不同人，其中 {with_conflict} 条带有明确标识符冲突"
                     f"（ORCID 或 OpenAlex ID 与目标不一致），其余为无共享机构/研究主题/共同作者。明细见 JSON。\n")

    lines.append("\n> 判定规则：命中锚点（ORCID / OpenAlex ID / 个人主页）即合并；否则需得分 ≥ 0.62 且至少两项非姓名信号一致；"
                 "姓名相似度权重上限 0.10，单独不足以合并；存在硬冲突时一律不合并。\n")

    lines.append("\n## 4. 职位、荣誉与服务任职\n")
    for category, label in (
        ("current_position", "当前职位"),
        ("historical_position", "历史职位"),
        ("honor", "学术荣誉"),
        ("award", "学术奖项"),
        ("service_role", "学术组织职务"),
        ("education", "教育经历"),
    ):
        subset = [row for row in positions if row["category"] == category]
        lines.append(f"\n### {label}（{len(subset)} 条）\n")
        if not subset:
            lines.append("_未检索到可核验记录。_\n")
            continue
        lines.append(_md_table(
            ["职位/称谓", "机构", "状态", "起", "止", "来源", "置信度", "证据原文"],
            [[
                row["title"], row["institution"] or "—",
                {"current": "现任", "former": "历任", "unverified": "未载明"}.get(row["status"], row["status"]),
                row["start_year"] or "—", row["end_year"] or "—",
                row["source_url"], _fmt(row["confidence"], 2), row["evidence_quote"],
            ] for row in subset],
        ))

    lines.append("\n## 5. 职位冲突检测\n")
    if conflicts:
        for item in conflicts:
            lines.append(f"- **{item['type']}**：{item['detail']}")
            for record in item.get("records", [])[:3]:
                lines.append(f"  - 证据：{record}")
    else:
        lines.append("_未检测到职位状态或类别冲突。_")

    lines.append("\n## 6. 影响力分级依据\n")
    lines.append(f"分级结果：**{tier['tier']} 级 — {tier['label']}**\n")
    if tier.get("evidence"):
        lines.append(_md_table(
            ["规则", "证据原文", "来源"],
            [[item["rule"], item["evidence"], item["source"]] for item in tier["evidence"]],
        ))
    else:
        lines.append(f"_{tier.get('note', '未检索到荣誉证据')}_\n")
    lines.append("\n> 分级只使用荣誉与职位表述，不使用引用量或 h-index。"
                 "S=国际顶级奖项；A=院士/重要国际学术组织 Fellow；B=领域知名教授或重要团队负责人；C=其他研究人员。\n")

    lines.append("\n## 7. 数据源状态\n")
    lines.append(_md_table(
        ["数据源", "状态", "说明"],
        [[item["source"], "可用" if item.get("ok") else "降级", item.get("detail", "")] for item in payload["source_status"]],
    ))

    lines.append("\n## 8. 方法与局限\n")
    for note in payload.get("notes", []):
        lines.append(f"- {note}")
    lines.append("- 本报告不包含任何未经来源支持的推断；标注「未载明」的条目表示来源未给出时效或年份，未做推算。")
    lines.append("- 个人主页为学者自述来源，机构页为第三方佐证；两者冲突时以机构页为准并计入冲突数。\n")
    return "\n".join(lines)


def render_selection_report(result: dict) -> str:
    lines: list[str] = []
    summary = result["summary"]
    lines.append("# 代表作筛选与多维评价报告\n")
    lines.append(f"- 生成时间：{result['generated_at']}")
    lines.append(f"- 目标学者：**{result['target']['canonical_name']}**（OpenAlex {result['target']['openalex_id']}）")
    lines.append(f"- 数据来源：OpenAlex 作品库（{summary['raw_works']} 条原始记录）")
    lines.append(f"- 去重后作品：**{summary['unique_works']}** 篇（合并 {summary['merged_records']} 条重复/版本记录）")
    lines.append(f"- 候选池：**{summary['pool_size']}** 篇（6 条候选路径并集；仅纳入被引 ≥15 的论文，避免新论文凭归一化百分位虚高入选）")
    lines.append(f"- 最终代表作：**{summary['selected_count']}** 篇，覆盖 **{summary['distinct_subfields']}** 个研究方向\n")

    lines.append("## 1. 评价体系与计分方式\n")
    lines.append(_md_table(
        ["维度", "权重", "计分依据", "证据类型"],
        [
            ["学术影响力", "25%", "领域归一化引用百分位（60%）+ 池内年均引用分位（40%）；三项引用指标强相关，故合并为单一复合指标", "OpenAlex 计量数据"],
            ["原创性与创新性", "20%", "正文贡献陈述句、新颖性表述、数据集/模型/工具产出表述", "开放获取 PDF 原文引用"],
            ["后续研究影响", "20%", "施引文献用途分布（方法采用/实验比较/背景综述）+ 近三年被引占比", "Baseline 施引正文证据"],
            ["学术认可度", "15%", "发表venue层级、被引是否进入全球前 1%/10%、署名角色", "OpenAlex + venue 目录"],
            ["研究贡献", "10%", "数据集/模型产出、被施引文献采用的证据、综述性贡献", "PDF 原文 + 施引证据"],
            ["持续影响力", "10%", "有引用记录年份占比、近三年被引占比、近一年是否仍被引用", "OpenAlex counts_by_year"],
        ],
    ))
    lines.append("\n> 证据不足的维度标记 N/A，不补分；总分按可用维度权重重新归一化，并记录覆盖率与置信度。"
                 "引用量、年均引用、归一化引用不重复累计。\n")

    lines.append("\n## 2. 候选池构成\n")
    route_rows = []
    for route, label in result["pool"]["route_definitions"].items():
        route_rows.append([route, label, len(result["pool"]["routes"].get(route, []))])
    lines.append(_md_table(["路径", "定义", "入选篇数"], route_rows))
    lines.append("\n候选池论文（按综合评分排序）：\n")
    pool_rows = []
    for index, item in enumerate(result["candidate_rows"], start=1):
        pool_rows.append([
            index, item["title"], item["year"], item["venue_tier"], item["cites"],
            _fmt(item["cites_per_year"], 1), _fmt(item["percentile"], 3),
            "、".join(item["routes"]), _fmt(item["total"], 1),
        ])
    lines.append(_md_table(
        ["#", "论文", "年份", "venue 层级", "被引", "年均被引", "归一化百分位", "候选路径", "综合分"],
        pool_rows,
    ))

    lines.append("\n## 3. 最终代表作\n")
    for index, paper in enumerate(result["selected"], start=1):
        lines.append(f"\n### {index}. {paper['title']}（{paper['year']}）\n")
        lines.append(f"- **综合评分**：{paper['total']} / 100"
                     f"（质量分 {paper.get('quality_score', 'N/A')}，证据覆盖率 {paper['coverage'] * 100:.0f}%，"
                     f"置信度 {paper['confidence']}）")
        lines.append(f"- **研究领域**：{paper['subfield']}（OpenAlex 主题：{paper['topic']}）")
        lines.append(f"- **发表信息**：{paper['venue'] or '未标注'}；被引 {paper['cites']} 次，年均 {paper['cites_per_year']}；"
                     f"领域归一化百分位 {_fmt(paper['percentile'], 3)}")
        lines.append(f"- **作者角色**：{_role_label(paper['role'])}")
        lines.append(f"- **为什么入选**：{paper['reason_selected']}")
        lines.append(f"- **核心研究贡献**：{paper['contribution']}")
        lines.append(f"- **学术影响力表现**：{paper['impact_note']}")
        lines.append(f"- **后续研究如何使用**：{paper['usage_note']}")
        lines.append(f"- **为什么比其他候选更有代表性**：{paper['comparison_note']}")
        if paper.get("evidence_quotes"):
            lines.append("- **原文证据**：")
            for quote in paper["evidence_quotes"][:2]:
                lines.append(f"  > {quote}")
        lines.append(f"- **数据来源**：{', '.join(paper['sources'])}")

    lines.append("\n## 4. 领域覆盖\n")
    lines.append(_md_table(
        ["研究方向", "候选池篇数", "入选篇数", "入选论文"],
        [[area, pool_count, selected_count, "；".join(titles)]
         for area, pool_count, selected_count, titles in result["coverage"]],
    ))

    lines.append("\n## 5. 去重记录\n")
    if result["dedup_log"]:
        lines.append(_md_table(
            ["类型", "处理结果", "说明"],
            [[item.get("type"), item.get("reason") or item.get("detail", ""),
              "；".join(item.get("merged") or item.get("titles") or [])] for item in result["dedup_log"]],
        ))
    else:
        lines.append("_本轮未发现重复/版本记录。_\n")

    lines.append("\n## 6. 局限\n")
    for item in result["limitations"]:
        lines.append(f"- {item}")
    lines.append("")
    return "\n".join(lines)


def _role_label(role: str) -> str:
    return {
        "first": "第一作者", "last": "末位作者（通常为通讯/负责人）", "senior": "末位区作者（倒数第二/第三，通常为资深作者）",
        "corresponding": "通讯作者", "middle": "合作作者", "not_listed": "未在作者列表定位", "unknown": "未知",
    }.get(role, role)


def dump_json(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)
