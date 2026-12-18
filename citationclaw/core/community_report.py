"""Separate repository observations from academic citation counts and grades."""
import csv
import json
from html import escape
from pathlib import Path
from collections import Counter

from citationclaw.core.community_links import discover
from citationclaw.core.github_metrics import lookup, FIELDS
from citationclaw.core.community_verification import assess, LABELS
from citationclaw.core.document_schema import now

STATUS = {"ok": "已获取", "offline": "未联网", "budget_exhausted": "请求额度用尽", "no_snapshot": "快照无记录",
          "timeout": "超时", "network_error": "网络错误", "forbidden": "访问受限", "rate_limited": "限流",
          "not_found_or_private": "未找到或非公开", "moved": "仓库迁移待复核", "invalid_response": "响应无效",
          "repository_mismatch": "仓库身份不符", "http_error": "请求失败", "identity_unresolved": "论文身份未确定"}
ORIGIN = {"cache": "缓存", "snapshot": "快照", "live": "联网", "none": "未查询"}
RELATION = {"candidate": "检索候选", "mentioned": "正文提及", "curated_project": "项目仓库 · 人工核对"}


def esc(value):
    return escape(str(value) if value is not None else "—")


def number(value):
    return f"{value:,}" if type(value) is int else "—"


def merge_repositories(rows):
    """One relationship per paper and GitHub ID, retaining every original locator."""
    merged = {}
    for row in rows:
        g = row["github"]
        original = row["repository"]
        name = g.get("canonical_repository") or original
        ident = g.get("github_id")
        key = (row["paper_id"], ident if type(ident) is int and ident > 0 else original.lower())
        target = merged.setdefault(key, dict(row, repository=name, repository_url="https://github.com/" + name,
                                             evidence=[], original_names=[], migrations=[]))
        if row["relation"] == "curated_project":
            target["relation"] = row["relation"]
        if original not in target["original_names"]:
            target["original_names"].append(original)
        if g.get("moved_from"):
            target["migrations"].append(dict(previous_name=original, source=g["migration_source"]))
        else:
            # Prefer the direct observation for a repository also seen under an old name.
            target["github"] = g
            target["repository"] = name
            target["repository_url"] = "https://github.com/" + name
        for evidence in row["evidence"]:
            proof = dict(evidence, original_repository=original)
            if proof not in target["evidence"]:
                target["evidence"].append(proof)
    return list(merged.values())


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
nav{display:flex;flex-wrap:wrap;gap:10px;margin:22px 0;align-items:center}input,select{padding:10px 14px;background:white;
border-radius:8px;border:1px solid #c1d0cb;color:#192f34;font:inherit}input{flex:auto;min-width:180px}
[hidden]{display:none}nav span{font-size:14px}section small{overflow-wrap:anywhere}
</style><body><header><b>CITATIONCLAW　 /　 GITHUB</b><h1>论文与开源社区</h1>
<p>Stars 反映仓库关注度。正文提及可能涉及第三方工具，不能据此认定论文作者维护了仓库，也不能推断学术采用。</p>''']
    parts.append(f'<p>独立仓库 <b>{stats["repositories"]}</b>　取得指标 <b>{stats["measured"]}</b>　'
                 f'请求 <b>{stats["http_requests"]}</b>　缓存命中 <b>{stats["cache_hits"]}</b>　'
                 f'生成时间 {esc(stats["generated_at"])}</p></header>')
    if stats.get("verification_requested"):
        counts = stats["verification_counts"]
        parts.append(f'<p><b>项目归属核对（按关联计）</b>　仓库自称官方 {counts.get("official_claim", 0)}　'
                     f'论文与仓库互链 {counts.get("cross_linked", 0)}　'
                     f'待复核 {counts.get("review", 0)}　缺少材料 {counts.get("unavailable", 0)}　'
                     f'仅提及 {counts.get("mentioned", 0)}</p>')
        for search in stats.get("project_searches", []):
            state = {"missing_identifier":"缺少有效编号", "identity_unresolved":"论文身份未确定",
                     "ok":"完成"}.get(search["status"], STATUS.get(search["status"], search["status"]))
            origin = "仅在提供的快照中筛选" if search["origin"] == "snapshot" else ORIGIN[search["origin"]]
            parts.append(f'<p>目标论文 {esc(search["paper_id"])} · {origin} · '
                         f'{esc(state)} · {len(search["candidates"])} 个候选</p>')
    if rows:
        parts.append(f'<p>原始仓库地址 {stats["requested_names"]} 个，已解析迁移 {stats["resolved_moves"]} 个。'
                     f'去重后共 {len(rows)} 条论文与仓库关联。</p>')
        parts.append("""<nav aria-label="筛选仓库">
<input id="search" type="search" placeholder="搜索论文、仓库、原地址或 DOI" aria-label="搜索论文或仓库">
<select id="filter" aria-label="关联类型"><option value="">全部关联</option><option value="curated_project">人工核对项目</option>
<option value="official_claim">仓库自称官方</option><option value="cross_linked">论文与仓库互链</option>
<option value="review">待复核</option><option value="unavailable">缺少核验材料</option>
<option value="candidate">检索候选</option><option value="mentioned">仅正文提及</option><option value="moved">已迁移</option><option value="missing">暂无指标</option></select>
<select id="order" aria-label="排序"><option value="initial">默认排序</option><option value="stars">Stars 从高到低</option>
<option value="forks">Forks 从高到低</option></select><span id="count" aria-live="polite"></span></nav>""")
    parts.append("<main>")
    if not rows:
        parts.append("<p>本轮没有取得候选仓库。请查看检索状态和输入材料，不能据此认定没有开源代码。</p>")
    priority = {"official_claim": 0, "cross_linked": 1, "review": 2, "unavailable": 3}
    for r in sorted(rows, key=lambda row: (priority.get(row.get("verification", {}).get("status"), 4),
                                           row["relation"] != "curated_project",
                                           row["github"]["status"] != "ok", row["title"])):
        g = r["github"]
        v = r.get("verification", {})
        attrs = f'data-check="{esc(v.get("status", ""))}" data-relation="{r["relation"]}" data-moved="{int(bool(r["migrations"]))}" '
        attrs += f'data-stars="{g.get("stars", -1)}" data-forks="{g.get("forks", -1)}"'
        parts.append(f'<section {attrs}><small>{RELATION[r["relation"]]}　·　{esc(r["paper_id"])}</small>'
                     f'<h2><a href="{esc(r["repository_url"])}">{esc(r["repository"])}</a></h2>'
                     f'<p>{esc(r["title"])}</p><hr><div class="metrics">')
        for label, key in zip(("Stars", "Forks", "订阅人数", "未关闭 Issue 和 PR"), FIELDS):
            parts.append(f'<div>{label}<strong>{number(g.get(key))}</strong></div>')
        parts.append(f'</div><p>{ORIGIN[g["origin"]]} · {STATUS[g["status"]]}　观测时间 {esc(g.get("observed_at"))}　'
                     f'主语言 {esc(g.get("language"))}　仓库许可证 {esc(g.get("license"))}　'
                     f'<a href="{esc(g["api_url"])}">GitHub API</a></p>')
        if v:
            parts.append(f'<p><b>{LABELS[v["status"]]}</b>　{esc(v["reason"])}</p>')
            if v["readme_status"] == "ok":
                parts.append(f'<p><a href="{esc(v["source_url"])}">README</a> · {ORIGIN[v["origin"]]} · '
                             f'{esc(v["observed_at"])} · 论文中有链接 {"是" if v["paper_link"] else "否"} · '
                             f'标题匹配 {"是" if v["title_match"] else "否"} · '
                             f'匹配编号 {esc(v["identifier_match"])}</p>')
                if v.get("citation_key"):
                    parts.append(f'<p>README 中的 BibTeX 条目　<code>{esc(v["citation_key"])}</code></p>')
                if v.get("claim_excerpt"):
                    parts.append(f'<blockquote>{esc(v["claim_excerpt"])}</blockquote>')
            elif v["readme_status"] != "not_selected":
                parts.append(f'<p>核验材料 · {esc(STATUS.get(v["readme_status"], v["readme_status"]))}</p>')
        for migration in r["migrations"]:
            parts.append(f'<p><b>已迁移</b>　原地址 <a href="{esc(migration["source"])}">'
                         f'{esc(migration["previous_name"])}</a>　仓库 ID {esc(g.get("github_id"))}</p>')
        parts.append(f'<details><summary>关联依据与原文位置（{len(r["evidence"])}）</summary>')
        for ev in r["evidence"]:
            link = f'<a href="{esc(ev["source_url"])}">查看来源</a>' if ev["source_url"] else ""
            note = ev.get("basis") or json.dumps(ev.get("source_locator"), ensure_ascii=False)
            parts.append(f'<p>{link} · {esc(ev["original_repository"])} · {esc(note)}</p>')
        parts.append("</details></section>")
    parts.append("</main>")
    if rows:
        parts.append("""<script>
const q = id => document.getElementById(id);
const cards = Array.from(document.querySelectorAll("main section"));
const main = document.querySelector("main");
function applyFilter() {
  const term = q("search").value.toLowerCase().trim(), type = q("filter").value, key = q("order").value;
  let shown = 0;
  const ordered = cards.slice();
  if (key !== "initial") ordered.sort((a,b) => Number(b.dataset[key]) - Number(a.dataset[key]));
  for (const card of ordered) {
    const d = card.dataset;
    const matches = !type || type === d.check || (type === d.relation && (type !== "mentioned" || !d.check)) ||
      (type === "moved" && d.moved === "1") ||
      (type === "missing" && d.stars === "-1");
    card.hidden = !matches || !card.textContent.toLowerCase().includes(term);
    if (!card.hidden) shown++;
    main.appendChild(card);
  }
  q("count").textContent = shown + " / " + cards.length + " 条关联";
}
for (const id of ["search","filter","order"]) q(id).addEventListener("input", applyFilter);
applyFilter();
</script>""")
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
    rows = merge_repositories(rows)
    if options.get("verify_projects") or options.get("paper") or options.get("papers"):
        for row in rows:
            row["verification"] = assess(row, row.pop("_keys"), row.pop("_readme"))
        stats.update(verification_requested=True, verification_counts=dict(Counter(
            row["verification"]["status"] for row in rows)))
    distinct = {r["github"].get("github_id") or r["repository"].lower(): r["github"]["status"] for r in rows}
    stats.update(status_counts=dict(Counter(distinct.values())),
                 papers_with_links=len({r["paper_id"] for r in rows if any(
                     e["kind"] in {"text", "hyperlink"} for e in r["evidence"])}),
                 generated_at=now(), skipped_documents=skipped, paper_repository_pairs=len(rows),
                 curated_pairs=sum(r["relation"] == "curated_project" for r in rows))
    (output/"manifest.json").write_text(json.dumps(stats, indent=2), encoding="utf8")
    with (output/"repositories.jsonl").open("w", encoding="utf8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
    columns = ["paper_id", "title", "relation", "repository", "repository_url", "github_id", "original_names", *FIELDS,
               "language", "license", "archived", "fork", "pushed_at", "origin", "observed_at", "status",
               "api_url", "source_url", "basis", "project_status", "project_reason",
               "paper_link", "identifier_match", "readme_url", "readme_origin", "readme_status",
               "readme_observed_at", "citation_key", "readme_sha"]
    with (output/"repositories.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        for row in rows:
            first = row["evidence"][0]
            flat = {**row, **row["github"], **first}
            v = row.get("verification", {})
            flat.update(project_status=v.get("status"), project_reason=v.get("reason"),
                        paper_link=v.get("paper_link"), identifier_match=v.get("identifier_match"),
                        readme_url=v.get("source_url"), readme_origin=v.get("origin"), readme_status=v.get("readme_status"),
                        readme_observed_at=v.get("observed_at"), citation_key=v.get("citation_key"), readme_sha=v.get("sha"))
            flat["original_names"] = " | ".join(row["original_names"])
            if "basis" not in flat:
                flat["basis"] = json.dumps(first.get("source_locator"), ensure_ascii=False)
            writer.writerow([safe_cell(flat.get(key)) for key in columns])
    (output/"community.html").write_text(render(rows, stats), encoding="utf8")
    return stats
