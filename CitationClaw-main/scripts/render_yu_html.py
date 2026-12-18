"""Offline reader for yu_study. Only writes HTML. Python 3.9+, standard library."""

import argparse
from collections import Counter
from html import escape
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


def h(value):
    return escape(str(value if value is not None else "未记录"))


def link(url, label):
    try:
        parts = urlsplit(url or "")
        if parts.scheme in ("http", "https") and parts.hostname:
            return f'<a href="{h(url)}" target="_blank" rel="noopener noreferrer">{h(label)} ↗</a>'
    except ValueError:
        pass
    return h(label)


def read(path, default=None):
    if default is not None and not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def files(folder, entries):
    return "　".join(
        f'<a href="{h(name)}">{h(title)}</a>' for name, title in entries if (folder / name).is_file()
    )


def ref(e):
    key = h(e["evidence_id"])
    return f'<a class="ref" href="#ev-{key}">[{key}]</a>'


TOPICS = {
    "W2515753980": "噪声环境下的语音识别",
    "W3010925296": "说话人验证中的间隔损失",
    "W4412945617": "F5-TTS 与语音合成",
}
KINDS = {
    "baseline_comparison": "基准比较",
    "background": "背景引用",
    "method_adoption": "方法采用",
    "unknown": "作用待定",
}
# Notes explain the scope of specific excerpts. Never change the archived judgments.
NOTES = {
    "W2605138598": (
        "speech recognition [11]",
        "文中把语音识别列为 CNN 成功应用的例子。肯定针对一类技术，无法据此认定作者认可了该论文的具体网络设计。",
    ),
    "W4372340947": (
        "AAM-softmax [25]",
        "WeSpeaker 列出支持的多种损失函数，其中 AM-softmax 和 AAM-softmax 分别标注 [24] 和 [25]。这能说明工具支持该选项，无法证明具体实验采用了它。",
    ),
    "W4415035377": (
        "Compared to CosyVoice 3",
        "在中英跨语言克隆任务中，CosyVoice 3 团队报告 F5-TTS 的词错率表现落后于其系统，但说话人相似度优于 Spark-TTS。两项指标的比较对象不同，不能据此给出综合排名。",
    ),
}
IDENTITY = {
    "W2618099328": "Björn Schuller",
    "W2963917611": "Mari Ostendorf",
    "W4388579618": "Yanmin Qian",
    "W7225150314": "Mitesh M. Khapra",
}


def excerpt(e):
    """Prefer complete sentences from a cropped PDF window. Keep the verbatim window accessible."""
    raw = e["quote"]
    if e.get("origin") != "本轮 PDF":
        return h(raw)
    # This sentence starts before the saved window. Quote only the intact clause.
    if "convolutional neural networks (CNN)" in raw and "speech recognition [11]" in raw:
        start = raw.index("convolutional neural networks (CNN)")
        end = raw.index("speech recognition [11]") + len("speech recognition [11]")
        return "… " + h(raw[start:end]) + " …"
    matches = list(re.finditer(r"(?<!\S)[A-Z][^.!?]*[.!?](?=\s|$)", raw))
    focus = [
        s.group() for s in matches if re.search(r"\[\d+\]|F5-TTS|reinforcement|integration of RL", s.group())
    ]
    if not focus:
        return h(raw)
    text = " … ".join(focus).removeprefix("Methodology ")
    return h(text)


def card(e, authors):
    cid = e["citing_work_id"]
    location = e.get("location", "")
    page = re.search(r"(?:pdf_page:|PDF p\.)(\d+)", location)
    url = e.get("source_url", "")
    if page and url:
        url = url.partition("#")[0] + "#page=" + page[1]
    shared = e.get("overlap")
    overlap = (
        "共同作者信息缺失"
        if shared is None
        else ("共同作者　" + "、".join(authors.get(k, k) for k in shared) if shared else "未见共同作者")
    )
    source = e.get("author_identity_source")
    identity = link(source, IDENTITY.get(cid, "合著者") + " · 身份来源") if source else ""
    token, note = NOTES.get(cid, ("", ""))
    note = note if token and token in e["quote"] else ""
    reason = h(e.get("reason"))
    analysis = h(note) if note else reason
    original = f"<p>原表判读　{reason}</p>" if note else ""
    focus = excerpt(e)
    raw = h(e["quote"])
    window = f"<p>采集窗口原文（首尾可能截断）</p><blockquote>{raw}</blockquote>" if focus != raw else ""
    version = e.get("version", "未记录")
    kind = e.get("citation_type")
    label = h(e["decision"])
    state = e.get("verification_status")
    status = "历史记录标注已核对全文" if state == "fulltext_checked" else state or "未单列核验状态"
    if re.fullmatch("[0-9a-f]{64}", version or ""):
        version = "SHA-256 " + version
    return f"""<article id="ev-{h(e["evidence_id"])}" data-decision="{label}" data-overlap="{int(shared != [])}">
    <div class="meta"><b>[{h(e["evidence_id"])}]　{h(KINDS.get(kind, kind))}</b>　{label}　·　{h(e.get("origin"))}　·　{h(overlap)}</div>
    <h3>{link("https://openalex.org/" + cid, e["citing_title"])}</h3>
    <p>{analysis}</p>
    <details><summary>核对原文　·　{h(location)}</summary>
    <blockquote>{focus}</blockquote>
    <p>{link(url, "原文来源")}　{identity}</p>
    <p>施引作者　{h("、".join(e.get("authors") or []) or "未记录")}</p>
    <small>{h(status)}　·　{h(version)}</small>{original}{window}
    </details></article>"""


def number(value):
    return f"{value:,}" if isinstance(value, int) else "缺测"


def tiles(pairs):
    return (
        '<div class="stats">'
        + "".join(f"<div><strong>{number(n)}</strong>{h(label)}</div>" for n, label in pairs)
        + "</div>"
    )


def audit(folder, rows):
    result = []
    runs = read(folder / "agent_runs.json", [])
    for run in runs:
        cov = run.get("coverage", {})
        batch = run["batch"]
        result.append(
            f"""<p><b>{h(batch)}</b>　{h(run.get("ranking"))} · {number(cov.get("rounds"))} 轮 · 尝试 {number(cov.get("attempted"))} 篇 · 有效阅读 {number(cov.get("effective_reads"))} 篇 · 核查 {number(cov.get("reviewed_citation_paragraphs"))} 个段落</p>"""
        )
        for step in run.get("steps", []):
            for item in step.get("readings", []):
                if item.get("location") != "pdf_unavailable":
                    continue
                for e in rows:
                    if (
                        e["origin"] == "本轮 PDF"
                        and item["relation"]
                        == f"openalex:{e['target_work_id']}::openalex:{e['citing_work_id']}"
                    ):
                        result.append(
                            f"<p>第 {h(step['turn'])} 轮未取得《{h(item['title'])}》全文。独立采集随后取得可定位片段 {ref(e)}，该条归入补查，智能体的失败记录保留。</p>"
                        )
        if re.fullmatch("yu_agent[0-9]+", batch):
            result.append(decision_trace(folder, run))
            result.append(
                files(
                    folder,
                    [
                        (f"../{batch}/investigation.html", "逐轮调查"),
                        (f"../{batch}/scholar_dashboard.html", "原始看板"),
                    ],
                )
            )
    return "".join(result)


def ecosystem(folder):
    eco = read(folder / "../network_yu/ecosystem.json", {})
    s = eco.get("summary")
    if not s:
        return ""
    projects = "　".join(
        link(p.get("repository_url"), p["repository"])
        for p in eco.get("projects", [])
        if p.get("relation") == "curated_project"
    )
    return f"""<section id="eco"><small>并行调查　/　GitHub × Hugging Face</small><h2>开源生态</h2>
    {tiles([(s.get("curated_repositories"), "关联项目"), (s.get("measured_projects"), "取得指标的项目"), (s.get("derivative_models"), "衍生模型样本"), (s.get("language_tags"), "语言标签")])}
    <p>{projects}</p><p>活动采集状态为 {h(s.get("activity_status"))}。论文署名无法证明个人维护职责，模型下载量也无法证明学术评价。独立样本不计入施引证据。</p>
    {files(folder, [("../network_yu/index.html", "开源生态报告"), ("../network_yu/ecosystem.json", "开源证据 JSON")])}</section>"""


def decision_trace(folder, run):
    batch = run["batch"]
    directory = folder.parent / batch / "agent"
    if not directory.is_dir():
        return ""
    turns = {int(p.stem[5:]): p for p in directory.glob("turn-*.json") if p.stem[5:].isdigit()}
    for step in reversed(run["steps"]):
        turn = step["turn"]
        if turn not in turns or step.get("tool") != "update_queue":
            continue
        record = read(turns[turn])
        added = record.get("progress", {}).get("queue_added", [])
        args = record.get("args", {})
        follow = [
            (s["turn"], item)
            for s in run["steps"]
            if s["turn"] > turn
            for item in s.get("readings", [])
            if item.get("relation") in added and item.get("summary")
        ]
        if follow and args.get("reason") and args.get("action"):
            results = "".join(
                f"<li>第 {h(n)} 轮 · {h(item['title'])}<br>{h(item['summary'][-1])}</li>"
                for n, item in follow
            )
            return f"<aside><b>第 {h(turn)} 轮为什么调整队列？</b><p>{h(args['reason'])}</p><p>{h(args['action'])}</p><ul>{results}</ul></aside>"
    return ""


def render(folder):
    sel = read(folder / "selection.json")
    works = sel["selected_publications"]
    rows = read(folder / "evidence.json")
    if sel["author"]["authorId"] != "A5043098653":
        raise ValueError("此模板仅适用于俞凯的 yu_study 结果。")
    ids = [w["openalex_id"] for w in works]
    if not ids or len(set(ids)) != len(ids) or not all(re.fullmatch(r"W[0-9]+", v) for v in ids):
        raise ValueError("选作编号为空、无效或重复")
    pool = {p["id"]: p for p in read(folder / "publications.json", [])}
    edges = {
        key: {c["id"] for c in read(folder / (key + ".json"))}
        for key in ids
        if (folder / (key + ".json")).exists()
    }
    seen = set()
    for e in rows:
        key = e["evidence_id"]
        target = e["target_work_id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", key) or key in seen:
            raise ValueError(f"无效或重复的证据编号 {key}")
        seen.add(key)
        if target not in ids or (target in edges and e["citing_work_id"] not in edges[target]):
            raise ValueError(f"{key} 与选作或施引清单不一致")
        if e.get("retracted") or not e["quote"].strip():
            raise ValueError(f"{key} 已撤稿或缺少摘录，请复核")
    pdf = [p for fn in ("pdf.json", "focused.json") for p in read(folder / fn, [])]
    docs = {p["sha256"] for p in pdf if p.get("pages") and p.get("sha256")}
    hits = {p["sha256"] for p in pdf if p.get("hits") and p.get("sha256") in docs}
    requests = read(folder / "requests.json", [])
    date = h(requests[0][0][:10]) if requests else "日期未记录"
    total = sum(map(len, edges.values())) if len(edges) == len(ids) else None
    n_citing = len(set().union(*edges.values())) if total is not None else None
    n_pdf = len(docs) if pdf else None
    counters = tiles(
        [
            (len(pool) or None, "作品记录"),
            (total, "施引关系"),
            (n_pdf, "独立抽样可解析 PDF"),
            (len(rows), "精选证据"),
        ]
    )
    links = []
    sections = []
    findings = []
    selected = [e for e in rows if e["decision"] == "主要发现"]
    for kind in ("局部采用", "method_adoption", "扩展"):
        group = [e for e in selected if e.get("citation_type") == kind]
        if group:
            findings.append(f"{h(KINDS.get(kind, kind))} {len(group)} 条 {ref(group[0])}")
    overview = "，".join(findings)
    if overview:
        overview = f"<p>在 {len(selected)} 条主要发现中，{overview}。各列举一条可回查的证据。</p>"

    for i, w in enumerate(works, 1):
        wid = w["openalex_id"]
        authors = {a["openalex_id"]: a["name"] for a in w.get("authors", [])}
        topic = h(TOPICS.get(wid, w["title"]))
        subset = [e for e in rows if e["target_work_id"] == wid]
        strong = [e for e in subset if e["decision"] == "主要发现"]
        independent = [e for e in strong if e.get("overlap") == []]
        links.append(
            f'<li><a href="#work-{wid}">{topic}</a>　{link(w.get("doi"), str(w["year"]) + " · 论文")}</li>'
        )
        count = w.get("cited_by_count")
        rank = (
            1 + sum((v.get("cited_by_count") or 0) > count for v in pool.values())
            if wid in pool and isinstance(count, int)
            else None
        )
        highlights = []
        for e in strong:
            who = (e.get("authors") or [""])[0]
            by = h(who) + " 等　" if who and who.split()[-1] not in e["reason"] else ""
            highlights.append(f"<li>{by}{h(e['reason'])} {ref(e)}</li>")
        identities = []
        for e in subset:
            name = IDENTITY.get(e["citing_work_id"])
            if name and e.get("author_identity_source"):
                identity = link(e["author_identity_source"], name)
                kind = e.get("citation_type")
                identities.append(f"{identity} 合著的论文涉及{h(KINDS.get(kind, kind))} {ref(e)}")
        people = "<p>" + "。".join(identities) + "。</p>" if identities else ""

        others = " ".join(ref(e) for e in subset if e not in strong)
        extra = f"<p>有限评价与对照材料　{others}</p>" if others else ""
        cards = "".join(card(e, authors) for e in sorted(subset, key=lambda e: e["decision"] != "主要发现"))
        sections.append(f"""<section id="work-{wid}"><small>研究 {i:02d}　/　{h(w["year"])}　·　作品池被引排名 {number(rank)}</small>
        <h2>{topic}</h2>{link("https://openalex.org/" + wid, w["title"])}
        <p>{h(w.get("selection_reason"))}。索引被引 {number(count)} 次，检索到 {number(len(edges[wid]) if wid in edges else None)} 篇施引论文。</p>
        <aside><b>精选 {len(subset)} 条　·　主要发现 {len(strong)} 条，其中 {len(independent)} 条未见共同作者</b>
        <ul>{"".join(highlights)}</ul>{people}{extra}</aside>{cards}</section>""")
    sources = "　/　".join(f"{h(k)} {v} 条" for k, v in Counter(e["origin"] for e in rows).items())
    evidence_files = files(
        folder,
        [
            ("evidence.json", "证据 JSON"),
            ("evidence.csv", "证据 CSV"),
            ("selection.json", "选作依据"),
            ("publications.json", "作品池"),
            ("agent_runs.json", "智能体过程"),
            ("requests.json", "请求日志"),
            ("pdf.json", "抽样片段"),
            ("focused.json", "定向补查"),
        ],
    )
    eco = ecosystem(folder)
    nav = '<a href="#eco">开源生态</a>' if eco else ""
    options = list(
        dict.fromkeys(
            ["全部", "主要发现", "有限评价", "对照或待定", "未见共同作者"] + [e["decision"] for e in rows]
        )
    )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>俞凯的语音研究如何被后续论文使用 · CitationClaw</title><style>{CSS}</style></head>
    <body><main id="top"><header><div class="mast">CitationClaw　 /　学术影响力调查 <span>OpenAlex　·　{date}</span></div>
    <h1>俞凯的语音研究<br>如何被后续论文使用？</h1>
    <p>俞凯是上海交通大学计算机学院特聘教授，研究方向包括语音处理、自然语言处理与交互式人工智能。
    {link("https://www.cs.sjtu.edu.cn/jiaoshiml/yukai.html", "学院简介")}　{link("https://x-lance.sjtu.edu.cn/~kaiyu/index_zh.html", "个人主页")}　{link("https://openalex.org/A5043098653", "作者档案")}</p>
    {counters}{overview}</header>
    <section><small>选作依据　/　按语音任务分组</small><h2>从代表作追到施引原文</h2>
    <p>依照保存的选作清单覆盖不同语音任务，再用作者记录核对被引排名。同名作者合并和预印本拆分都可能影响排名。点选论文可看原作，点击方括号编号可核对施引证据。</p>
    <ol>{"".join(links)}</ol>
    <p>{sources}</p>
    <p>主要发现包括方法采用、局部设计和扩展。共同署名表示团队存在交集。背景列举和基准对照无法证明学者本人作出正面评价。</p>
    <nav><a href="#audit">覆盖与过程</a>{nav}<a href="#data">证据表</a></nav></section>
    <div class="tools"><label>筛选明细 <select id="filter">{"".join("<option>" + h(k) + "</option>" for k in options)}</select></label>
    <button id="expand">展开全部原文</button><span id="count" aria-live="polite">{len(rows)} 条</span><a href="#top">回到顶部 ↑</a></div>
    {"".join(sections)}
    <section id="audit"><small>证据范围　/　阅读过程</small><h2>哪些材料经过了核查？</h2>
    <p>施引关系涉及 {number(n_citing)} 个不同的施引 ID。独立抽样按文件哈希去重，可解析 {number(n_pdf)} 份，其中 {number(len(hits) if pdf else None)} 份有检索命中。命中只用于定位。精选表覆盖 {len(set(e["citing_work_id"] for e in rows))} 篇论文，含留存复核与补读，不能用抽样 PDF 数计算采用比例。</p>
    <p>本轮优先抽取 arXiv、ACL Anthology 和 ISCA 上的高被引可用全文，并定向补查部分工作。这一策略更容易覆盖开放获取和较早发表的研究。索引被引量和实际返回数存在差异，原因未确认。</p>
    <p>报告沿用证据表中的人工判读和分组，另对部分片段补充阅读提示并保留原判读。未取得的全文、未核实的作者身份和未判定的关系均保持未知。作者交集按 OpenAlex 编号判断，名单可能截断。部分历史全文需要访问权限。</p>
    <h3>智能体批次分别统计，覆盖范围可能重叠</h3>{audit(folder, rows) or "未提供智能体过程记录。"}</section>
    {eco}<section id="data"><h2>证据表与过程文件</h2><nav>{evidence_files}</nav></section>
    </main><script>{JS}</script></body></html>"""


CSS = """
*{box-sizing:border-box}html{scroll-padding-top:92px}body{margin:0;color:#1c3537;background:#f3f4ef;font:16px/1.8 "Microsoft YaHei",sans-serif;overflow-wrap:anywhere}
main{max-width:1030px;margin:auto;padding:26px 22px 60px}
section,header{background:#fff;padding:34px 46px;border:1px solid #dee4dc;border-radius:15px;margin-bottom:18px}
header{background:#103c40;color:#f7fbf6;border:0}.mast,nav,.tools{display:flex;gap:12px 24px;flex-wrap:wrap;align-items:center}
.mast{justify-content:space-between;color:#c3e6d8;letter-spacing:1px;font-size:14px}
h1,h2{font-family:Georgia,"Songti SC",SimSun,serif;line-height:1.24}h1{font-size:clamp(32px,5vw,51px);margin:32px 0 18px}
h2{font-size:28px;margin:10px 0 14px}h3{line-height:1.55;margin:8px 0}p{margin:12px 0}
a,summary,b,small,.meta{color:#086863}a{text-underline-offset:4px}header a{color:#b5f1de}h3 a{text-decoration:none;color:#19373a}
a:hover,summary:hover{color:#bd682b;text-decoration:underline}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:24px 0 4px;border-top:1px solid #9ab7ac70;padding-top:20px;font-size:14px}
strong{display:block;font:600 34px/1.3 Georgia,serif;font-variant-numeric:tabular-nums}header strong{color:#fdd699}
aside{background:#edf6f1;padding:20px 24px;border-left:4px solid #307761;margin:20px 0 26px}
ol,ul{padding-left:22px;margin:10px 0}li+li{margin-top:9px}.ref{font:bold 15px monospace;white-space:nowrap}
article{border-top:1px solid #dde5df;padding:23px 0}article:target{background:#fff8e7;outline:8px solid #fff8e7}
.meta,small{font-size:14px}.meta{color:#586865}details{font-size:15px}summary{cursor:pointer}
blockquote{margin:14px 0;padding:16px 20px;background:#f7f6f1;font:17px/1.62 Georgia,serif;white-space:pre-wrap}
.tools{position:sticky;top:0;background:#f3f4ef;padding:12px 0;border-bottom:1px solid #ccd8cd;z-index:1}
.tools a{margin-left:auto}button,select{border:1px solid #b7c8bf;border-radius:6px;background:white;color:#174e4b;padding:8px;font-size:15px;cursor:pointer}
@media(max-width:650px){main{padding:10px}section,header{padding:21px 18px}.stats{grid-template-columns:1fr 1fr}h2{font-size:23px}
.tools{gap:6px;font-size:14px;position:static}.tools a{display:none}select,button{font-size:14px;padding:6px}aside,blockquote{padding:12px}html{scroll-padding-top:12px}}
@media print{.tools,nav{display:none}body,header,section,main{background:white;color:black;border:0;padding:0}header a,header strong,.mast{color:black}h2,h3,summary{break-after:avoid}blockquote{break-inside:avoid}article[hidden]{display:block}}
"""
JS = """
const rows=[...document.querySelectorAll('article')], filter=document.querySelector('#filter'),
button=document.querySelector('#expand'), details=rows.map(r=>r.querySelector('details'));
function syncLabel(){
  const all=details.every(d=>d.open || d.parentElement.hidden);
  button.textContent=all?'收起全部原文':'展开全部原文';
}
function apply(){
  for(const r of rows) r.hidden=!(filter.value==='全部'||r.dataset.decision===filter.value||
    (filter.value==='未见共同作者'&&r.dataset.overlap==='0'));
  const n=rows.filter(r=>!r.hidden).length;
  document.querySelector('#count').textContent=n+' 条';
  button.disabled=!n;
  syncLabel();
}
filter.onchange=apply;
button.onclick=()=>{
  const show=details.some(d=>!d.open&&!d.parentElement.hidden);
  for(const d of details) if(!d.parentElement.hidden) d.open=show;
  syncLabel();
};
for(const d of details)d.ontoggle=syncLabel;
function reveal(hash){
  const r=document.getElementById(hash.slice(1));
  if(!r||r.tagName!=='ARTICLE')return;
  if(r.hidden){filter.selectedIndex=0;apply()}
  r.querySelector('details').open=true;
  r.scrollIntoView();
}
for(const a of document.querySelectorAll('.ref'))a.onclick=()=>reveal(a.hash);
window.onhashchange=()=>reveal(location.hash);
let saved=[];
window.onbeforeprint=()=>{saved=details.map(d=>d.open);for(const d of details)d.open=true};
window.onafterprint=()=>details.forEach((d,i)=>d.open=saved[i]);
apply();reveal(location.hash);
"""


def main():
    parser = argparse.ArgumentParser(description="从现有 yu_study 结果离线渲染，不修改 JSON 或 CSV。")
    parser.add_argument(
        "directory", type=Path, nargs="?", default=Path(__file__).resolve().parents[1] / "data" / "yu_study"
    )
    parser.add_argument("--output", default="reader.html", help="同一目录内的 HTML 文件名，默认 reader.html")
    args = parser.parse_args()
    name = Path(args.output)
    if name.name != args.output or name.suffix.lower() != ".html" or ":" in args.output:
        parser.error("--output 仅接受 HTML 文件名")
    folder = args.directory.resolve()
    out = folder / name
    try:
        page = render(folder)
        if out.is_symlink() or (out.exists() and out.stat().st_nlink > 1):
            raise ValueError("输出文件是链接，请另选文件名")
        out.write_text(page, encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(f"请检查结果目录 {folder} 和数据字段，{exc}")
    print(f"HTML  {out}")


if __name__ == "__main__":
    main()
