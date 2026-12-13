"""Run a known-author, bounded citation investigation through CitationClaw."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from citationclaw.core.scholar_selection import (
    collect_publications, parse_author_id, select_publications, selection_citation_source, validate_selection,
)
from citationclaw.core.citation_identity import document_key, index_work_id
from citationclaw.core.investigation_planner import PlannerConfig
from citationclaw.core.openalex_client import parse_openalex_author_id
from scripts.setup_deepseek import redact


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def add_scope_to_report(path, selection, manifest):
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    if soup.body is None:
        raise ValueError("Generated report has no HTML body.")
    section = soup.new_tag("section", id="scholar-sample-scope")
    section["style"] = "padding:16px 24px;border-bottom:1px solid #ccc;overflow-wrap:anywhere"
    heading = soup.new_tag("h2")
    heading.string = "调查范围与代表作选择"
    section.append(heading)
    paragraph = soup.new_tag("p")
    using_openalex = manifest.get("citation_source") == "openalex"
    sampling = "OpenAlex 被引量降序" if using_openalex else "S2 返回顺序"
    paragraph.string = (
        f"目标学者：{selection['author'].get('name') or selection['author']['authorId']}。"
        f"调查 {len(selection['selected_publications'])} 篇所选作品；"
        f"每篇最多取得 {manifest['per_paper_max']} 条按{sampling}选取的施引样本（包含自引）。"
        f"共 {manifest['unique_citing_papers']} 篇独立施引论文、"
        f"{manifest['citation_relations']} 条引用关系。"
        "本报告不是全量引用调查；选择依据保存在代表作清单中。"
    )
    if manifest.get("planning"):
        paragraph.string = (
            f"目标学者：{selection['author'].get('name') or selection['author']['authorId']}。"
            f"从 {manifest['candidate_count']} 篇候选中选取 {manifest['selected_count']} 篇作品。"
            f"每篇按{sampling}采集至多 {manifest['per_paper_max']} 条候选，过滤目标作者 ID 明确匹配的自引后，"
            f"按调查计划分析 {manifest['unique_citing_papers']} 篇独立施引论文、{manifest['citation_relations']} 条关系。"
        )
    section.append(paragraph)
    if using_openalex:
        source = soup.new_tag("p")
        source.string = "候选代表作和施引记录均来自 OpenAlex。作品归属的核验范围由本轮选作清单决定。"
        section.append(source)
    feature_coverage = (selection.get("disambiguation") or {}).get("feature_coverage") or {}
    if feature_coverage.get("rate_limited_papers"):
        feature_scope = soup.new_tag("p")
        feature_scope.string = (
            f"作者消歧仅对 {feature_coverage['usable_papers']}/{feature_coverage['candidate_papers']} 篇候选论文分组。"
            f"其中 {feature_coverage['rate_limited_papers']} 篇因特征查询限流未进入分组。"
        )
        section.append(feature_scope)
    if "reviewed_citation_paragraphs" in manifest:
        coverage = soup.new_tag("p")
        coverage.string = f"正文引用：{manifest['reviewed_citation_paragraphs']} 个通过复核的段落。"
        section.append(coverage)
    if selection["author"].get("identity_status") == "candidate_group_for_investigation":
        identity = soup.new_tag("p")
        identity.string = (
            "本轮调查用户指定的 S2AND 候选作品组，作品归属尚未逐篇确认。"
            "分组和引用分析结果不等同于这些作品都已确认为目标学者所作。"
        )
        section.append(identity)
    if manifest.get("run_mode") == "existing_pdfs_only":
        mode = soup.new_tag("p")
        mode.string = (
            "本轮仅复用已有 PDF、元数据和 PDF 作者缓存，未继续补抓 PDF，"
            "未开展施引作者荣誉与额外作者资料查询。知名学者指标未调查，不能把空记录解读为没有知名学者。"
        )
        section.append(mode)
    scope = soup.find(id="investigation-scope")
    if scope is not None:
        author = selection["author"]
        name = author.get("name") or author.get("authorId") or "学者"
        institution = author.get("institution_name") or author.get("affiliation")
        institution_id = str(author.get("institution_id") or "").split("/")[-1]
        if not institution and institution_id:
            institution = next((
                inst.get("display_name") for work in selection["selected_publications"]
                for a in work.get("authors") or [] for inst in a.get("institutions") or []
                if isinstance(inst, dict) and str(inst.get("id")).split("/")[-1] == institution_id
            ), institution_id)
        soup.title.string = f"{name} · 引用调查"
        soup.find(id="identity").string = name
        soup.find(id="profile").string = " · ".join(str(v) for v in (institution, author.get("direction")) if v)
        warnings = []
        if author.get("identity_status") in ("candidate_group_for_investigation", "byline_candidates"):
            warnings.append("候选作品归属尚未逐篇确认")
        if manifest.get("run_mode") == "existing_pdfs_only":
            warnings.append("仅复用已有 PDF，未开展学者核验")
        if manifest.get("status") == "partial":
            warnings.append("部分数据未采集完成")
        soup.find(id="warnings").string = " · ".join(warnings)
        scope.append(section)
        path.write_text(str(soup), encoding="utf-8")
        return
    table = soup.new_tag("table")
    table["style"] = "width:100%;border-collapse:collapse"
    for paper in selection["selected_publications"]:
        row = soup.new_tag("tr")
        for text in (paper["title"], paper.get("selection_reason") or "Manually selected"):
            cell = soup.new_tag("td")
            cell["style"] = "padding:6px;vertical-align:top;border-bottom:1px solid #ddd"
            cell.string = str(text)
            row.append(cell)
        table.append(row)
    if soup.find(id="work-citation-analyses"):
        details = soup.new_tag("details")
        summary = soup.new_tag("summary")
        summary.string = "查看完整作品选择清单"
        details.append(summary)
        details.append(table)
        section.append(details)
    else:
        section.append(table)
    soup.body.insert(0, section)
    path.write_text(str(soup), encoding="utf-8")


def empty_outputs(output, selection, collections):
    import pandas as pd
    from citationclaw.core.work_citation_report import build_topic_analyses, build_work_analyses
    from citationclaw.core.scholar_dashboard import render_report

    columns = [
        "Citation_Relation_ID", "Target_Paper_ID", "Citing_Paper_ID",
        "Citing_Paper", "Paper_Title", "Citing_Description", "PDF_Download",
    ]
    pd.DataFrame(columns=columns).to_excel(output / "scholar_results_with_citing_desc.xlsx", index=False)
    write_json(output / "scholar_results.json", [])
    (output / "scholar_citing_desc.jsonl").write_text("", encoding="utf-8")
    (output / "scholar_citing_desc.evidence.jsonl").write_text("", encoding="utf-8")
    works = build_work_analyses([], [], selection["selected_publications"], collections)
    topics = build_topic_analyses(works)
    write_json(output / "scholar_dashboard.analysis.json", {"work_analyses": works, "topic_analyses": topics})
    (output / "scholar_dashboard.html").write_text(
        render_report([], works),
        encoding="utf-8",
    )


async def run(args):
    from citationclaw.app.config_manager import ConfigManager, DATA_DIR
    from citationclaw.app.log_manager import LogManager
    from citationclaw.app.task_executor import TaskExecutor
    from citationclaw.app.token_meter import METER, installed as meter_installed, install as install_meter
    from citationclaw.core.s2_client import S2Client

    # 计量 chat.completions 的 usage；不改变请求与返回，只累加统计。
    METER.reset()
    install_meter()

    manager = ConfigManager()
    config = manager.get().model_copy(update={
        "citation_source": "semantic_scholar",
        "max_citing_papers": args.per_paper_max,
        "scraper_api_keys": [],
        "service_tier": "full",
        "enable_citing_description": True,
        "enable_dashboard": True,
        "dashboard_skip_citing_analysis": False,
        "pdf_parser_backend": "pymupdf",
        "test_mode": False,
    })
    secrets = [
        str(value) for key, value in config.model_dump().items()
        if any(word in key for word in ("key", "token")) and isinstance(value, str) and value
    ]
    output = args.output_dir.resolve() if args.output_dir else (
        DATA_DIR / ("scholar-result-" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    )
    output.mkdir(parents=True)
    manifest = {
        "schema_version": 1,
        "status": "started",
        "result_dir": str(output),
        "scope": "High-citation selected works and bounded citation samples",
        "per_paper_max": args.per_paper_max,
        "model": config.openai_model,
        "light_model": config.dashboard_model or config.openai_model,
        "pdf_parser_backend": config.pdf_parser_backend,
        "select_only": args.select_only,
        "fresh_cache": args.fresh_cache,
        "scraper_requests": 0,
    }

    def log(message, echo=True):
        message = redact(str(message), *secrets)
        if echo:
            print(message, flush=True)
        with (output / "run.log").open("a", encoding="utf-8") as stream:
            stream.write(message + "\n")

    phase0_usage = None
    report = None
    write_json(output / "run_manifest.json", manifest)
    try:
        if args.selection_file:
            selection = validate_selection(json.loads(args.selection_file.read_text(encoding="utf-8")))
            if selection["author"].get("identity_status") == "byline_candidates":
                usage_file = args.selection_file.with_name("phase0_token_usage.json")
                if usage_file.is_file():
                    try:
                        prior = json.loads(usage_file.read_text(encoding="utf-8"))
                        METER.summary(prior)
                        phase0_usage = prior
                        manifest["phase0_token_usage_source"] = str(usage_file.resolve())
                    except (OSError, ValueError, TypeError, KeyError, AttributeError):
                        log("无法读取选作 Token 明细，本次仅统计当前流水线。")
            source = selection_citation_source(selection)
            if source == "openalex":
                selection["selected_publications"] = [
                    {**paper, "citation_index": source}
                    for paper in selection["selected_publications"]
                ]
            publications = selection["selected_publications"]
            manifest["selection_source"] = str(args.selection_file.resolve())
        else:
            author_id = parse_author_id(args.author_id or args.author_url)
            client = S2Client(api_key=config.s2_api_key or None)
            try:
                author, publications = await collect_publications(client, author_id, log)
            finally:
                await client.close()
            selection = {
                "schema_version": 1,
                "author": author,
                "filters": {
                    "year_from": args.year_from, "year_to": args.year_to,
                    "publication_types": args.publication_types, "top_n": args.top_n,
                },
                "selected_publications": select_publications(
                    publications, args.top_n, args.year_from, args.year_to, args.publication_types,
                ),
            }
            if not selection["selected_publications"]:
                write_json(output / "publications.json", publications)
                raise ValueError("No publications remain after selection.")
            validate_selection(selection)
        source = selection_citation_source(selection)
        selection["citation_source"] = source
        config = config.model_copy(update={"citation_source": source})
        write_json(output / "publications.json", publications)
        write_json(output / "selected_publications.json", selection)
        manifest.update({
            "author": selection["author"],
            "selection_filters": selection.get("filters"),
            "publications_count": len(publications),
            "selected_count": len(selection["selected_publications"]),
            "citation_source": source,
        })
        if args.select_only:
            manifest["status"] = "selection_complete"
            return 0
        if not config.openai_api_key or (not args.plan_only and not config.effective_light_api_key()):
            raise ValueError("请在项目配置中填写模型 API Key，供贡献提取和正文分析使用。")

        planner_config = None
        if not args.skip_planning:
            author_id = selection["author"].get("authorId")
            if source == "openalex":
                author_id = parse_openalex_author_id(author_id) if author_id else None
            else:
                author_id = parse_author_id(str(author_id))
            planner_config = PlannerConfig(
                author_id=author_id,
                target_count=args.target_count, budget=args.budget, downstream_top_k=args.downstream_top_k,
                direct_top_n=args.direct_top_n, max_per_target=args.max_per_target, year=datetime.now().year,
            )
            manifest.update(planning=True, candidate_count=len(selection["selected_publications"]),
                            scope="Phase 1.5 joint selection after indexed self-citation filtering")
            write_json(output / "candidate_publications.json", selection)
        logger = LogManager()
        original_log = logger._log
        events = []

        def pipeline_log(level, message):
            safe = redact(str(message), *secrets)
            original_log(level, safe)
            log(f"[{level}] {safe}", echo=False)

        async def broadcast(event):
            events.append(event)

        logger._log = pipeline_log
        logger._broadcast = broadcast
        executor = TaskExecutor(logger, manager)
        executor.is_running = True
        await executor.execute_for_titles(
            paper_groups=[
                {
                    "title": paper["title"], "aliases": [], "paper_id": index_work_id(paper),
                    "target_metadata": paper,
                }
                for paper in selection["selected_publications"]
            ],
            config=config, output_prefix="scholar", result_dir=output, allow_partial=True,
            fresh_cache=args.fresh_cache, planner_config=planner_config, plan_only=args.plan_only,
        )
        collections = []
        for index, paper in enumerate(selection["selected_publications"], 1):
            suffix = "openalex" if source == "openalex" else "s2"
            summary_file = output / f"paper{index}_citing.{suffix}.json"
            if not summary_file.exists():
                collections.append({"target_id": index_work_id(paper), "error": "Collection did not finish"})
                continue
            summary = json.loads(summary_file.read_text(encoding="utf-8"))
            collections.append({key: value for key, value in summary.items() if key != "raw_pages"})
        partial = any(item.get("error") for item in collections)
        if planner_config is not None:
            folder = output / "phase1_5"
            manifest["candidate_collections"] = collections
            collections = json.loads((folder / "collections.json").read_text(encoding="utf8"))
            selection = {**selection, "selected_publications": [c["target_metadata"] for c in collections]}
            write_json(output / "selected_publications.json", selection)
            manifest.update(selected_count=len(collections), plan=str(folder / "investigation_plan.json"),
                            review=str(folder / "investigation_review.md"))
            planned = json.loads((folder / "investigation_plan.json").read_text(encoding="utf8"))
            manifest.update(planned_citing=planned["selected_citing_papers"],
                            planned_relations=len(planned["relations"]))
        manifest["source_collections"] = collections
        if args.plan_only:
            manifest["status"] = "partial" if partial else "plan_complete"
            return 2 if partial else 0
        descriptions_file = output / "scholar_citing_desc.jsonl"
        rows = [
            json.loads(line) for line in descriptions_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ] if descriptions_file.exists() else []
        verification_stats = output / "phase4/stats.json"
        if verification_stats.is_file():
            manifest["scholar_verification"] = json.loads(verification_stats.read_text(encoding="utf8"))
        manifest.update({
            "impact_counts": dict(Counter((row.get("Citation_Impact") or {}).get("impact", "未知") for row in rows)),
            "citation_relations": len(rows),
            "location_statuses": dict(Counter(row.get("location_status", "unknown") for row in rows)),
            "analysis_statuses": dict(Counter(row.get("analysis_status", "unknown") for row in rows)),
            "reviewed_citation_paragraphs": sum(len(row.get("Citation_Descriptions") or []) for row in rows),
            "unique_citing_papers": len({document_key(row) for row in rows}),
            "pdf_relations": sum(bool(row.get("PDF_Download")) for row in rows),
            "unique_pdfs": len({row.get("PDF_Path") for row in rows if row.get("PDF_Path")}),
            "pdf_description_relations": sum(row.get("citing_desc_source") == "pdf" for row in rows),
            "cached_description_relations": sum(row.get("citing_desc_source") == "cache" for row in rows),
            "missing_pdf_relations": sum(row.get("citing_desc_source") == "unavailable" for row in rows),
            "no_context_relations": sum(row.get("citing_desc_source") == "pdf_no_context" for row in rows),
            "model_failure_relations": sum(row.get("citing_desc_source") == "llm_failed" for row in rows),
            "parse_failure_relations": sum(row.get("citing_desc_source") == "pdf_parse_failed" for row in rows),
        })
        if not rows and all(not item.get("collected", 0) for item in collections):
            empty_outputs(output, selection, collections)
        elif not any(event.get("type") == "all_done" for event in events):
            raise RuntimeError("Pipeline did not finish; inspect run.log.")
        report = output / "scholar_dashboard.html"
        if not report.is_file():
            raise RuntimeError("Pipeline did not produce an HTML report.")
        if planner_config is not None:
            expected = {(item["target_id"], item["citing_id"]) for item in planned["relations"]}
            actual = {(str(row["Target_Paper_ID"]).removeprefix("openalex:"),
                       str(row["Citing_Paper_ID"]).removeprefix("openalex:")) for row in rows}
            if expected != actual or len(rows) != len(expected):
                raise RuntimeError("报告引用关系与 Phase 1.5 计划不一致，请检查阶段输出。")
        manifest["status"] = "partial" if partial else "complete"
        add_scope_to_report(report, selection, manifest)
        manifest["outputs"] = {
            "selection": str(output / "selected_publications.json"),
            "json": str(output / "scholar_results.json"),
            "excel": str(output / "scholar_results_with_citing_desc.xlsx"),
            "evidence": str(output / "scholar_citing_desc.evidence.jsonl"),
            "html": str(report),
        }
        analysis_file = report.with_suffix(".analysis.json")
        if analysis_file.is_file():
            manifest["outputs"]["report_analysis"] = str(analysis_file)
        log(f"Report: {report}")
        return 2 if manifest["status"] == "partial" else 0
    except asyncio.CancelledError:
        manifest["status"] = "cancelled"
        raise
    except Exception as error:
        manifest.update(status="failed", error=redact(str(error), *secrets))
        log(f"Failed: {manifest['error']}")
        return 2
    finally:
        if meter_installed():
            try:
                current = METER.summary()
                totals = METER.summary(phase0_usage) if phase0_usage is not None else current
                totals["current_run_totals"] = current["totals"]
                manifest["current_run_token_usage"] = current["totals"]
                if phase0_usage is not None:
                    totals["phase0_totals"] = phase0_usage["totals"]
                    manifest["phase0_token_usage"] = phase0_usage["totals"]
                manifest["token_usage"] = totals["totals"]
                write_json(output / "token_usage.json", totals)
                if totals["totals"]["calls"]:
                    log(METER.render_terminal(summary=totals))
                    log(f"Token 明细：{output / 'token_usage.json'}")
            except Exception as error:
                print(f"Token 用量写入失败：{error}", flush=True)
            else:
                if (report and manifest.get("outputs", {}).get("html")
                        and not getattr(args, "no_token_panel", False) and totals["totals"]["calls"]):
                    try:
                        from citationclaw.app.token_panel import inject as inject_token_panel
                        inject_token_panel(report, totals)
                        manifest["outputs"]["token_panel"] = str(report)
                    except Exception as error:
                        manifest["token_panel_error"] = redact(str(error), *secrets)
                        log(f"[token] 板块注入未完成：{manifest['token_panel_error']}")
        write_json(output / "run_manifest.json", manifest)
        # Keep the CLI machine readable without printing every abstract and author.
        summary = {k: v for k, v in manifest.items() if k not in ("source_collections", "candidate_collections")}
        print(json.dumps(summary, ensure_ascii=False), flush=True)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--author-id")
    source.add_argument("--author-url")
    source.add_argument("--selection-file", type=Path)
    parser.add_argument("--top-n", type=int, default=30)
    parser.add_argument("--per-paper-max", type=int, default=100)
    planning = parser.add_mutually_exclusive_group()
    planning.add_argument("--skip-planning", action="store_true", help="Send unfiltered Phase 1 files to Phase 2")
    planning.add_argument("--plan-only", action="store_true", help="Stop before PDF analysis")
    parser.add_argument("--target-count", type=int, default=10)
    parser.add_argument("--budget", type=int, default=50, help="Unique citing papers")
    parser.add_argument("--downstream-top-k", type=int, default=10)
    parser.add_argument("--direct-top-n", type=int, default=2)
    parser.add_argument("--max-per-target", type=int, default=10)
    parser.add_argument("--year-from", type=int)
    parser.add_argument("--year-to", type=int)
    parser.add_argument("--publication-types", nargs="+", default=[])
    parser.add_argument("--select-only", action="store_true")
    parser.add_argument("--output-dir", type=Path, help="New result directory (must not exist)")
    parser.add_argument("--fresh-cache", action="store_true", help="Keep downstream caches local to this run")
    parser.add_argument("--no-token-panel", action="store_true",
                        help="不往 scholar_dashboard.html 注入 Token 用量板块（仍写 token_usage.json 并在终端汇总）")
    return parser


def main():
    from scripts.cli_stdio import configure_stdio
    configure_stdio()

    parser = build_parser()
    args = parser.parse_args()
    if args.select_only and args.plan_only:
        parser.error("Choose either --select-only or --plan-only.")
    if min(args.target_count, args.budget, args.downstream_top_k, args.max_per_target) < 1 or args.direct_top_n < 0:
        parser.error("Planning counts must be positive and --direct-top-n nonnegative.")
    if args.top_n < 1 or args.per_paper_max < 1:
        parser.error("--top-n and --per-paper-max must be positive.")
    if args.year_from is not None and args.year_to is not None and args.year_from > args.year_to:
        parser.error("--year-from must not exceed --year-to.")
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
