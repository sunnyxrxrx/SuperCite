"""Cluster candidate author signatures, guide with identity clues, or confirm a reviewed subset."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from html import escape
import json
from pathlib import Path
import sys
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from citationclaw.core.author_disambiguation import confirm_result, write_json


def write_cluster_review(directory: Path) -> Path:
    result = json.loads((directory / "result.json").read_text(encoding="utf-8"))
    coverage = result.get("feature_coverage") or {}
    records = {record["signature_id"]: record for record in result["records"]}
    modeled = sum(len(ids) for ids in result["clusters"].values())
    candidate_count = coverage.get("candidate_papers", len({r["paper_id"] for r in records.values()}))
    usable_count = coverage.get("usable_papers", len({records[key]["paper_id"] for ids in result["clusters"].values() for key in ids}))
    rate_limited = coverage.get("rate_limited_papers", 0)
    name = result.get("profile", {}).get("name") or result["source"].get("name") or "目标学者"
    groups = []
    index = []
    for number, summary in enumerate(result["summaries"], 1):
        group_id = summary["cluster_id"]
        members = {records[key]["paper_id"]: records[key]["paper"] for key in result["clusters"][group_id]}
        papers = sorted(members.items(), key=lambda item: (
            -(item[1].get("cited_by_count") or 0), item[1]["title"].casefold(), item[0],
        ))
        coauthors = "、".join(f"{escape(author)}（{count}）" for author, count in summary.get("coauthors", [])[:5] if author)
        index.append(f'<li><a href="#group-{number}"><code>{escape(group_id)}</code></a> · {len(papers)} 篇'
                     f' · {escape(papers[0][1]["title"])}</li>')
        items = []
        for paper_id, paper in papers:
            href = "https://www.semanticscholar.org/paper/" + quote(paper_id, safe="")
            year = paper.get("year") or "年份未知"
            citations = paper.get("cited_by_count")
            citation_text = f"被引 {citations} 次" if citations is not None else "被引数未知"
            authors = "、".join(escape(a["name"]) for a in paper.get("authors", []) if a.get("name"))
            items.append(f'<li><a href="{href}">{escape(paper["title"])}</a> · {year} · {citation_text}'
                         f'<div class="meta">{authors}</div></li>')
        groups.append(f'<section id="group-{number}"><h2><code>{escape(group_id)}</code> · {len(papers)} 篇</h2>'
                      f'<p class="meta">常见合作者：{coauthors or "未记录"}</p><ol>{"".join(items)}</ol>'
                      '<p><a href="#groups">返回组目录</a></p></section>')
    report = directory / "cluster_review.html"
    report.write_text(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>作者分组核对</title><style>body{font:16px/1.6 system-ui,sans-serif;max-width:960px;'
        'margin:2rem auto;padding:0 1rem;color:#222}section{border-top:1px solid #ccc;margin-top:1.5rem}'
        'li{margin:.4rem 0}.meta{color:#555;font-size:.9em}code{background:#eee;padding:.15em .35em}'
        '</style><main>'
        f'<h1>{escape(name)}的候选论文分组</h1>'
        f'<p>覆盖 {usable_count}/{candidate_count} 篇候选论文，{modeled} 条署名记录分为 {len(groups)} 组。'
        + (f'另有 {rate_limited} 篇因限流未进入分组。' if rate_limited else '')
        + '</p><p>根据论文标题和合作者核对归属，确认后复制组标题中的完整 ID（含空格）。'
        '组内论文按被引数排序，每组列出全部纳入分组的论文。</p>'
        f'<nav id="groups"><h2>组目录</h2><ul>{"".join(index)}</ul></nav>{"".join(groups)}</main></html>',
        encoding="utf-8",
    )
    print(f"分组完成：{usable_count}/{candidate_count} 篇候选论文参与分组，共 {len(groups)} 组。", flush=True)
    print(f"打开分组清单核对论文与组 ID：{report}", flush=True)
    return report


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for mode in ("cluster", "guided"):
        child = sub.add_parser(mode)
        source = child.add_mutually_exclusive_group(required=True)
        source.add_argument("--candidate-file", type=Path)
        source.add_argument("--author-id")
        child.add_argument("--focus-author-id")
        child.add_argument("--name-variants", nargs="+", default=[])
        if mode == "guided":
            child.add_argument("--profile-file", type=Path, required=True)
        child.add_argument("--limit", type=int, default=100, help="0 means all candidate signatures")
        child.add_argument("--output-dir", type=Path)
        child.add_argument("--worker-timeout", type=int, default=900)
        child.add_argument("--prepare-only", action="store_true", help="Fetch and validate features without model inference")
        child.add_argument("--json", action="store_true", help="Print the machine-readable run summary")
    review = sub.add_parser("review", help="Build a readable review page from an existing grouping result")
    review.add_argument("--result-dir", type=Path, required=True)
    confirm = sub.add_parser("confirm")
    confirm.add_argument("--result-dir", type=Path, required=True)
    review_source = confirm.add_mutually_exclusive_group(required=True)
    review_source.add_argument("--review-file", type=Path)
    review_source.add_argument("--cluster-id", action="append",
                               help="Confirm a cluster from this run (repeatable)")
    confirm.add_argument("--top-n", type=int, default=5)
    return parser


async def run(args):
    from citationclaw.app.config_manager import ConfigManager, DATA_DIR
    from citationclaw.skills.runtime import SkillsRuntime
    from scripts.setup_deepseek import redact

    if args.command == "confirm":
        result = json.loads((args.result_dir / "result.json").read_text(encoding="utf-8"))
        review = (
            json.loads(args.review_file.read_text(encoding="utf-8")) if args.review_file else
            {"run_fingerprint": result["run_fingerprint"], "accepted_cluster_ids": args.cluster_id}
        )
        selection, decisions = confirm_result(result, review, args.top_n)
        write_json(args.result_dir / "review.applied.json", review)
        write_json(args.result_dir / "attribution_decisions.json", decisions)
        confirmed_ids = {d["signature_id"] for d in decisions if d["decision"] == "confirmed"}
        write_json(args.result_dir / "confirmed_publications.json", list({
            r["paper_id"]: r["paper"] for r in result["records"] if r["signature_id"] in confirmed_ids
        }.values()))
        write_json(args.result_dir / "selected_publications.json", selection)
        manifest_path = args.result_dir / "run_manifest.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest.update(
                status="review_applied", confirmed_paper_count=selection["disambiguation"]["confirmed_paper_count"],
                review_file=str((args.result_dir / "review.applied.json").resolve()),
            )
            write_json(manifest_path, manifest)
        print(json.dumps({
            "selection_file": str(args.result_dir / "selected_publications.json"),
            "selected_count": len(selection["selected_publications"]),
            "confirmed_count": selection["disambiguation"]["confirmed_paper_count"],
        }, ensure_ascii=False))
        return 0
    config = ConfigManager().get()
    secrets = [
        value for key, value in config.model_dump().items()
        if ("key" in key or "token" in key) and isinstance(value, str) and value
    ]
    output = args.output_dir or DATA_DIR / ("disambiguation-" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    profile = (
        json.loads(args.profile_file.read_text(encoding="utf-8")) if args.command == "guided" else {}
    )
    print(f"Result directory: {output}", flush=True)
    result = await SkillsRuntime().run(
        "phase0_author_disambiguate", config=config,
        log=lambda message: print(redact(str(message), *secrets), flush=True),
        mode=args.command, output_dir=output, candidate_file=args.candidate_file,
        author_id=args.author_id, focus_author_id=args.focus_author_id,
        name_variants=args.name_variants, profile=profile,
        limit=args.limit, worker_timeout=args.worker_timeout,
        prepare_only=args.prepare_only,
    )
    if not args.prepare_only:
        write_cluster_review(output)
    if args.json:
        print(json.dumps(result, ensure_ascii=False), flush=True)
    elif args.prepare_only:
        print(f"特征准备完成：{output / 'model_input.json'}", flush=True)
    return 0


def main():
    from scripts.cli_stdio import configure_stdio
    configure_stdio()

    parser = build_parser()
    args = parser.parse_args()
    if args.command in ("cluster", "guided") and (args.limit < 0 or args.worker_timeout < 1):
        parser.error("limit must be >= 0 and worker-timeout must be positive")
    if args.command == "confirm" and args.top_n < 1:
        parser.error("top-n must be positive")
    try:
        if args.command == "review":
            write_cluster_review(args.result_dir)
            return
        raise SystemExit(asyncio.run(run(args)))
    except Exception as error:
        print(f"Disambiguation failed: {error}", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
