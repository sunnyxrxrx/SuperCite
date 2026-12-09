"""Refresh a completed scholar report with explicit evidence states and a review summary."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from citationclaw.core.author_disambiguation import write_json
from citationclaw.core.citation_identity import document_key, relation_key
from scripts.run_scholar_pipeline import add_scope_to_report


def review_summary(selection, manifest, rows):
    states = Counter(row.get("citing_desc_source") or "unknown" for row in rows)
    lines = [
        "# 俞凯候选作品施引调查结果",
        "",
        f"- 目标作品：{len(selection['selected_publications'])} 篇候选作品。",
        f"- 每篇最多查询 {manifest['per_paper_max']} 篇施引论文，按 S2 返回顺序采样。",
        f"- 引用关系：{len(rows)} 条；独立施引论文：{len({document_key(row) for row in rows})} 篇。",
        "- 作品归属按候选组处理，未逐篇完成身份确认；正文失败不计为有效引用描述。",
        "",
        "## 正文分析状态",
        "",
        "| 状态 | 引用关系数 |",
        "| --- | ---: |",
    ]
    lines.extend(f"| {state} | {count} |" for state, count in sorted(states.items()))
    lines += [
        "",
        "## 每篇候选作品",
        "",
        "| 候选作品 | 施引关系 | 正文或缓存描述 |",
        "| --- | ---: | ---: |",
    ]
    for paper in selection["selected_publications"]:
        related = [
            row for row in rows
            if row.get("Target_Paper_ID") == paper["s2_id"] or row.get("Citing_Paper") == paper["title"]
        ]
        valid = sum(row.get("citing_desc_source") in ("pdf", "cache") for row in related)
        lines.append(f"| {paper['title'].replace('|', '/')} | {len(related)} | {valid} |")
    lines += [
        "",
        "## 文件",
        "",
        "- [HTML 调查报告](scholar_dashboard.html)",
        "- [逐条结果 Excel](scholar_results_with_citing_desc.xlsx)",
        "- [引用定位与正文证据](scholar_citing_desc.evidence.jsonl)",
        "- [逐条结果 JSON](scholar_results.json)",
        "- [报告综合分析 JSON](scholar_dashboard.analysis.json)",
        "- [运行清单](run_manifest.json)",
        "",
        "报告中的引用用途归纳来自模型对有效描述的综合分析；"
        "引用关系数、独立论文数和正文状态数来自逐条记录。"
        "样本不是全量施引，引用趋势预测不代表目标学者的全量引用趋势。",
    ]
    return "\n".join(lines) + "\n"


async def run(directory):
    import pandas as pd
    from citationclaw.app.config_manager import ConfigManager
    from citationclaw.skills.runtime import SkillsRuntime
    from scripts.setup_deepseek import redact

    manifest_path = directory / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["status"] not in ("complete", "partial"):
        raise ValueError("Only finalize a completed or partial run.")
    selection = json.loads((directory / "selected_publications.json").read_text(encoding="utf-8"))
    rows = json.loads((directory / "scholar_results.json").read_text(encoding="utf-8"))
    lookup = {relation_key(row): row for row in rows}
    if len(lookup) != len(rows):
        raise ValueError("Duplicate citation relation IDs in the final results.")
    excel = directory / "scholar_results_with_citing_desc.xlsx"
    frame = pd.read_excel(excel)
    keys = [relation_key(row) for row in frame.to_dict("records")]
    if set(keys) != set(lookup) or len(keys) != len(rows):
        raise ValueError("Excel and JSON citation relations do not match.")
    frame["citing_desc_source"] = [lookup[key].get("citing_desc_source", "") for key in keys]
    frame.to_excel(excel, index=False)
    config = ConfigManager().get().model_copy(update={"test_mode": False})
    secrets = [
        value for key, value in config.model_dump().items()
        if ("key" in key or "token" in key) and isinstance(value, str) and value
    ]

    def log(message):
        text = redact(str(message), *secrets)
        print(text, flush=True)
        with (directory / "report_finalization.log").open("a", encoding="utf-8") as stream:
            stream.write(text + "\n")

    report = directory / "scholar_dashboard.html"
    all_scholars = directory / "scholar_results_all_renowned_scholar.xlsx"
    top_scholars = directory / "scholar_results_top-tier_scholar.xlsx"
    await SkillsRuntime().run(
        "phase5_report_generate", config=config, log=log,
        citing_desc_excel=excel, renowned_all_xlsx=all_scholars,
        renowned_top_xlsx=top_scholars, output_html=report,
        canonical_titles=[paper["title"] for paper in selection["selected_publications"]],
        download_filenames={
            "excel": str(excel), "all_renowned": str(all_scholars), "top_renowned": str(top_scholars),
        },
        skip_citing_analysis=False,
        skip_predictions=manifest.get("run_mode") == "existing_pdfs_only",
    )
    add_scope_to_report(report, selection, manifest)
    counts = dict(Counter(row.get("citing_desc_source") or "unknown" for row in rows))
    manifest["report_finalization"] = {
        "status": "complete", "evidence_state_counts": counts,
        "candidate_identity_status": selection["author"].get("identity_status"),
        "report_analysis": str(report.with_suffix(".analysis.json")),
    }
    manifest["outputs"]["summary"] = str(directory / "RESULTS_ZH.md")
    manifest["outputs"]["report_analysis"] = str(report.with_suffix(".analysis.json"))
    write_json(manifest_path, manifest)
    (directory / "RESULTS_ZH.md").write_text(
        review_summary(selection, manifest, rows), encoding="utf-8",
    )
    print(json.dumps({"report": str(report), "evidence_state_counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result-dir", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.result_dir.resolve()))
