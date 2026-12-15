"""Separate repository observations from academic citation counts and grades."""
import csv
import json
from html import escape
from pathlib import Path
from collections import Counter

from citationclaw.core.community_links import discover
from citationclaw.core.github_metrics import lookup, FIELDS
from citationclaw.core.document_schema import now

STATUS = {"ok": "已获取", "offline": "未联网", "budget_exhausted": "请求额度用尽", "no_snapshot": "快照无记录",
          "timeout": "超时", "network_error": "网络错误", "forbidden": "访问受限", "rate_limited": "限流",
          "not_found_or_private": "未找到或非公开", "moved": "仓库迁移待复核", "invalid_response": "响应无效",
          "repository_mismatch": "仓库身份不符", "http_error": "请求失败"}
ORIGIN = {"cache": "缓存", "snapshot": "快照", "live": "联网", "none": "未查询"}
RELATION = {"mentioned": "正文提及", "curated_project": "项目仓库 · 人工核对"}


def esc(value):
    return escape(str(value) if value is not None else "—")


def number(value):
    return f"{value:,}" if type(value) is int else "—"


def render(rows, stats):
    parts = ['''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>CitationClaw · 开源社区</title>
<style>
*{box-sizing:border-box}body{margin:auto;padding:4vw;max-width:1240px;background:#f6f7f3;color:#192f34;font:15px/1.65 system-ui}
header{border-top:5px solid #176454;padding-top:18px}h1{font-size:32px;margin:6px 0}small,b{color:#176454}
section{background:white;border:1px solid #d8e2df;border-radius:12px;padding:18px 22px;margin:18px 0}
a{color:#086453;text-underline-offset:4px}h2{margin:0;font-size:21px;overflow-wrap:anywhere}p{margin:6px 0}
.metrics{display:flex;gap:10px 32px;flex-wrap:wrap}.metrics strong{display:block;font-size:22px;font-variant-numeric:tabular-nums}
details{margin-top:12px;color:#465a61;overflow-wrap:anywhere}summary{cursor:pointer}hr{border:0;border-top:1px solid #e4e9e7}
</style><body><header><b>CITATIONCLAW　 /　 GITHUB</b><h1>论文与开源社区</h1>
<p>Stars 反映仓库关注度。正文提及可能涉及第三方工具，不能据此认定论文作者维护了仓库，也不能推断学术采用。</p>''']
    parts.append(f'<p>独立仓库 <b>{stats["repositories"]}</b>　取得指标 <b>{stats["measured"]}</b>　'
                 f'请求 <b>{stats["http_requests"]}</b>　缓存命中 <b>{stats["cache_hits"]}</b>　'
                 f'生成时间 {esc(stats["generated_at"])}</p></header>')
    if not rows:
        parts.append("<p>输入中没有可识别的 GitHub 仓库链接，不能据此认定没有开源代码。</p>")
    for r in sorted(rows, key=lambda row: (row["relation"] != "curated_project",
                                           row["github"]["status"] != "ok", row["title"])):
        g = r["github"]
        parts.append(f'<section><small>{RELATION[r["relation"]]}　·　{esc(r["paper_id"])}</small>'
                     f'<h2><a href="{esc(r["repository_url"])}">{esc(r["repository"])}</a></h2>'
                     f'<p>{esc(r["title"])}</p><hr><div class="metrics">')
        for label, key in zip(("Stars", "Forks", "订阅人数", "未关闭 Issue 和 PR"), FIELDS):
            parts.append(f'<div>{label}<strong>{number(g.get(key))}</strong></div>')
        parts.append(f'</div><p>{ORIGIN[g["origin"]]} · {STATUS[g["status"]]}　观测时间 {esc(g.get("observed_at"))}　'
                     f'主语言 {esc(g.get("language"))}　仓库许可证 {esc(g.get("license"))}　'
                     f'<a href="{esc(g["api_url"])}">GitHub API</a></p>')
        parts.append(f'<details><summary>关联依据与原文位置（{len(r["evidence"])}）</summary>')
        for ev in r["evidence"]:
            link = f'<a href="{esc(ev["source_url"])}">查看来源</a>' if ev["source_url"] else ""
            note = ev.get("basis") or json.dumps(ev.get("source_locator"), ensure_ascii=False)
            parts.append(f'<p>{link} {esc(note)}</p>')
        parts.append("</details></section>")
    return "".join(parts) + "</body></html>"


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def generate(documents, projects, output, cache, **options):
    rows, skipped = discover(documents, projects)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    stats = lookup(rows, cache, **options)
    distinct = {r["repository"].lower(): r["github"]["status"] for r in rows}
    stats.update(status_counts=dict(Counter(distinct.values())),
                 papers_with_links=len({r["paper_id"] for r in rows if any(
                     e["kind"] != "curated" for e in r["evidence"])}),
                 generated_at=now(), skipped_documents=skipped, paper_repository_pairs=len(rows),
                 curated_pairs=sum(r["relation"] == "curated_project" for r in rows))
    (output/"manifest.json").write_text(json.dumps(stats, indent=2), encoding="utf8")
    with (output/"repositories.jsonl").open("w", encoding="utf8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
    columns = ["paper_id", "title", "relation", "repository", "repository_url", *FIELDS,
               "language", "license", "archived", "fork", "pushed_at", "origin", "observed_at", "status",
               "api_url", "source_url", "basis"]
    with (output/"repositories.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        for row in rows:
            first = row["evidence"][0]
            flat = {**row, **row["github"], **first}
            if "basis" not in flat:
                flat["basis"] = json.dumps(first.get("source_locator"), ensure_ascii=False)
            writer.writerow([safe_cell(flat.get(key)) for key in columns])
    (output/"community.html").write_text(render(rows, stats), encoding="utf8")
    return stats
