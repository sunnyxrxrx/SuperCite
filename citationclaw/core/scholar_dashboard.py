"""Self-contained report for structured scholar investigations."""
from collections import Counter, defaultdict
from html import escape
import json
from pathlib import Path
import re

from .citation_identity import document_key, relation_key
from . import scholar_tiers
from .verification_report import text, links


def unique(rows):
    return list({document_key(r): r for r in rows}.values())


def verified(row):
    return [s for s in row.get("Formated Renowned Scholar") or []
            if s.get("match_status") == "verified" and not row.get("Is_Self_Citation")]


def honors(s):
    return [re.sub(r" \(\d{4}\)$", "", t) for t in s["titles"].split(" / ") if t]


def extension_scholar(profile):
    """结构补查扩展作者 → 看板学者卡片数据。"""
    verified_honors = [h for h in profile.get("honors") or [] if h.get("status") == "verified"]
    if not verified_honors or not profile.get("name"):
        return None
    titles = " / ".join(h["title"] + (f" ({h['year']})" if h.get("year") else "")
                        for h in verified_honors)
    return dict(name=profile["name"], institution=profile.get("affiliation") or "",
                country=profile.get("country") or "", match_status="verified",
                key=profile["key"], titles=titles,
                tier=scholar_tiers.classify_titles([h["title"] for h in verified_honors]),
                identity_reason=profile.get("identity_reason") or "",
                identity_urls=list(dict.fromkeys(s.get("url") for s in profile.get("identity_evidence") or []
                                                 if s.get("url"))),
                source_urls=" / ".join(dict.fromkeys(s.get("url") for h in verified_honors
                                                     for s in h.get("evidence") or [] if s.get("url"))),
                extension=True, citing_paper=profile.get("paper") or "")


def impact(r):
    return (r.get("Citation_Impact") or {}).get("impact") or "未知"


def short(title):
    name = title.split(":")[0]
    return text(name[:46] + ("…" if len(name) > 46 else ""))


def tag(label):
    return f'<span class="tag">{text(label)}</span>'


def detail(e, context):
    page = f"第 {e['page']} 页" if e.get("page") else ""
    location = " · ".join(str(x) for x in [page, e.get("section"), e.get("citation_key")] if x)
    labels = "".join(tag(e.get(k)) for k in ("purpose", "impact", "sentiment") if e.get(k))
    verification = e.get("verification") or {}
    if verification.get("status") == "verified":
        labels += tag("已复核")
    elif verification.get("status") == "revised":
        labels += tag("复核修正")
    elif verification.get("status") == "unverified":
        labels += tag("待复核")
    extra = context.get("expanded_text") or context.get("text")
    more = ""
    if extra and extra != e.get("sentence"):
        more = f'<details><summary>前后文</summary><p lang="en">{text(extra)}</p></details>'
    sentence = f'<blockquote lang="en">{text(e["sentence"])}</blockquote>' if e.get("sentence") else ""
    return f'<article>{labels} {text(location)}<p>{text(e.get("summary"))}</p>{sentence}{more}</article>'


def relation(i, row, work, people, group):
    analysis = row.get("Citation_Impact") or {}
    authors = verified(row)
    items = sorted(row.get("Citation_Descriptions") or [],
                   key=lambda e: e.get("evidence_id") != analysis.get("strongest_evidence_id"))
    contexts = {e["evidence_id"]: e for e in row.get("Citation_Evidence") or [] if e.get("evidence_id")}
    content = "".join(detail(e, contexts.get(e.get("evidence_id"), {})) for e in items)
    if not content:
        rejected = any(
            (c.get("verification") or {}).get("status") == "rejected"
            or c.get("analysis_status") == "verification_rejected"
            for c in row.get("Citation_Evidence") or []
        )
        reason = (
            "引用证据未通过独立复核"
            if rejected
            else "未取得 PDF" if not row.get("PDF_Download") else "暂无已判读的正文引用"
        )
        content = f"<p>{reason}，无法确定引用用途与态度。</p>"
    author_links = " · ".join(f'<a href="#person-{people[s["key"]]}">{text(s["name"])}</a>' for s in authors)
    pending = "、".join(map(text, row.get("Pending_Scholars") or []))
    if pending:
        content += f"<p>待核验（未计入知名学者） · {pending}</p>"
    filters = {
        "work": [group], "person": [str(people[s["key"]]) for s in authors],
        "honor": [t for s in authors for t in honors(s)],
        "scope": ["自引" if row.get("Is_Self_Citation") else "非自引"],
        "impact": [impact(row)], "tone": [analysis.get("sentiment") or "未决"],
        "purpose": [analysis.get("primary_purpose") or "未知"],
    }
    badges = "".join(tag(filters[k][0]) for k in ("purpose", "impact", "tone"))
    if row.get("Is_Self_Citation"):
        badges += tag("自引")
    source = links([row.get("Paper_Link") or ""], "论文").replace("论文1<", "论文<")
    pdf = links([row.get("pdf_url") or ""], "PDF").replace("PDF1<", "PDF<")
    return filters, f"""
    <details class="relation" id="r-{i}" data-paper="{text(document_key(row))}" data-values="{text(json.dumps(filters, ensure_ascii=False))}">
    <summary><div>{badges} <small>{len(items)} 处正文</small></div>
    <h3>{text(row.get('Paper_Title'))}</h3>引用了 {short(work)} · {text(row.get('Paper_Year'))}
    {(' · ' + '、'.join(text(s['name']) for s in authors)) if authors else ''}</summary>
    <p>目标作品 · {text(work)}</p><p>{text(row.get('Venue'))}　{source} {pdf}　{author_links}</p>
    {content}</details>"""


def bars(title, values, order=False):
    counts = Counter(str(x or "未知") for x in values)
    if isinstance(order, (list, tuple)):
        pairs = [(k, counts[k]) for k in order if counts[k]]
        pairs += sorted((k, v) for k, v in counts.items() if k not in order)
    else:
        pairs = sorted(counts.items()) if order else counts.most_common()
    peak = max(counts.values(), default=1)
    entries = "".join(f'<div class="bar"><span>{text(k)}</span><meter max="{peak}" value="{v}"></meter><b>{v}</b></div>'
                      for k, v in pairs)
    return f'<section class="box"><h3>{title}</h3>{entries or "暂无记录"}</section>'


def findings(rows, profiles, by_person):
    cards = []
    seen = set()

    def example(label, candidates):
        for i, r in candidates:
            if i in seen or not r.get("Citation_Descriptions"):
                continue
            items = r["Citation_Descriptions"]
            best = (r.get("Citation_Impact") or {}).get("strongest_evidence_id")
            e = next((x for x in items if x.get("evidence_id") == best), items[0])
            if not e.get("sentence") or not e.get("summary"):
                continue
            seen.add(i)
            names = "、".join(text(s["name"]) for s in verified(r))
            cards.append(f"""<a class="box finding" href="#r-{i}"><b>{label} · {text(e.get('purpose'))}</b>
            <h3>{short(r['Paper_Title'])} → {short(r['Citing_Paper'])}</h3>
            <p>{text(e['summary'])}</p><small>{'共同署名 · ' + names if names else ''}</small>
            <strong>查看原句 ↗</strong></a>""")
            break

    external = [(i, r) for i, r in enumerate(rows) if not r.get("Is_Self_Citation")]
    example("研究依赖", [(i, r) for i, r in external if impact(r) in ("强", "中")])
    example("学者参与", sorted([(i, r) for i, r in external if verified(r)],
                            key=lambda item: -len(verified(item[1]))))
    if profiles:
        key = max(profiles, key=lambda k: (len({r["Citing_Paper"] for r in by_person[k]}),
                                           len(unique(by_person[k]))))
        papers = by_person[key]
        works = list(dict.fromkeys(r["Citing_Paper"] for r in papers))
        if len(works) > 1:
            cards.append(f"""<a class="box finding" href="#person-{list(profiles).index(key)}">
            <b>跨作品引用</b><h3>{text(profiles[key]['name'])}</h3>
            <p>参与的 {len(unique(papers))} 篇施引论文涉及 {len(works)} 篇代表作。</p>
            <small>{'、'.join(map(short, works[:3]))}</small><strong>查看核验来源 ↗</strong></a>""")
    if len(cards) < 3:
        example("正文实例", external)
    return "".join(cards) or "<p>暂无可展示的非自引正文证据。</p>"


def render_report(records, works, downloads=None, extra_profiles=None):
    rank = {"强": 0, "中": 1, "弱": 2}
    rows = sorted({relation_key(r): r for r in records}.values(),
                  key=lambda r: (bool(r.get("Is_Self_Citation")), rank.get(impact(r), 3)))
    papers = unique(rows)
    external = [r for r in rows if not r.get("Is_Self_Citation")]
    located = [r for r in rows if r.get("Citation_Descriptions")]
    profiles, by_person, groups = {}, defaultdict(list), defaultdict(list)
    for r in rows:
        for s in verified(r):
            profiles[s["key"]] = s
            by_person[s["key"]].append(r)
        groups[r.get("Target_Paper_ID") or r["Citing_Paper"]].append(r)
    for profile in extra_profiles or []:
        scholar = extension_scholar(profile)
        if not scholar or scholar["key"] in profiles:
            continue
        profiles[scholar["key"]] = scholar
        by_person.setdefault(scholar["key"], [])
    people = {k: i for i, k in enumerate(profiles)}
    ids = {w["target_id"] or w["title"]: str(i) for i, w in enumerate(works)}
    work_names = {ids[w["target_id"] or w["title"]]: w["title"] for w in works}
    cards, edges = [], []
    for w in works:
        key = w["target_id"] or w["title"]
        group = ids[key]
        subset = groups[key]
        meta = (subset[0].get("Target_Metadata") or {}) if subset else {}
        reason = meta.get("selection_reason") or w.get("selection_reason")
        count = meta.get("cited_by_count", w.get("indexed_citation_count"))
        data = [meta.get("year") or w.get("year"), meta.get("venue"),
                f"累计被引 {count} 次" if count is not None else ""]
        summary = meta.get("contribution_summary") or (w.get("abstract") or "")[:320]
        others = [r for r in subset if not r.get("Is_Self_Citation")]
        distribution = Counter(map(impact, others))
        grades = "　".join(f"{k} {v}" for k, v in distribution.items())
        names = {s["key"]: s["name"] for r in others for s in verified(r)}
        author_links = "、".join(f'<a href="#person-{people[k]}">{text(v)}</a>' for k, v in names.items())
        use = Counter((r.get("Citation_Impact") or {}).get("primary_purpose") or "未知" for r in others)
        purpose = "　".join(f"{text(k)} {v}" for k, v in use.most_common())
        cards.append(f"""<details class="box"><summary><small>{' · '.join(text(x) for x in data if x)}</small>
        <h3>{text(w['title'])}</h3>{text(summary)}<p>{len(others)} 条非自引　{grades}</p></summary>
        <p>入选依据 · {text(reason) or '未记录'}</p><p>引用用途 · {purpose or '暂无'}</p>
        <p>已核验署名作者 · {author_links or '暂无'}</p><a href="#work-{group}">查看全部 {len(subset)} 条关系 →</a></details>""")
        if names:
            neighbors = " ".join(str(people[k]) for k in names)
            edges.append(f'<a data-neighbors="{neighbors}" href="#work-{group}">{short(w["title"])}</a>')
    graph = "暂无可展示的学者关联。"
    if edges:
        nodes = "".join(f'<a href="#person-{i}">{text(profiles[key]["name"])}</a>'
                        for key, i in people.items() if by_person[key])
        graph = (f'<div id="graph"><div>{"".join(edges)}</div>'
                 f'<svg aria-hidden="true"></svg><div>{nodes}</div></div>')
    scholars = []
    scholar_tiers_seen = []
    for key, s in profiles.items():
        subset = by_person[key]
        tier = s.get("tier") or scholar_tiers.classify_titles(honors(s))
        scholar_tiers_seen.append(tier)
        if subset:
            titles = "、".join(map(short, dict.fromkeys(r["Citing_Paper"] for r in subset)))
            meta = f"参与 {len(unique(subset))} 篇施引论文 · {titles}"
            related = f'<p><a href="#author-{people[key]}">查看相关引用 →</a></p>'
        else:
            paper = s.get("citing_paper") or ""
            meta = "施引作品作者" + (f" · 代表施引作品：{text(paper)}" if paper else "")
            related = ""
        scholars.append(f"""<details class="box" id="person-{people[key]}"><summary>
        <small>{text(tier)} · {text(s['titles'])}</small><h3>{text(s['name'])}</h3>{text(s.get('institution'))}
        <p>{meta}</p></summary>
        <p>{text(s.get('identity_reason'))}</p>{links(s.get('identity_urls') or [], '身份来源')}
        {links((s.get('source_urls') or '').split(' / '), '荣誉来源')}
        {related}</details>""")
    relations, options = [], defaultdict(set)
    for i, row in enumerate(rows):
        group = ids.get(row.get("Target_Paper_ID") or row["Citing_Paper"], "")
        filters, html = relation(i, row, row["Citing_Paper"], people, group)
        relations.append(html)
        for k, v in filters.items():
            options[k].update(v)
    selects = []
    for k, label in dict(work="代表作", person="学者", honor="荣誉", purpose="用途", impact="影响", tone="态度", scope="自引").items():
        values = {v: v for v in sorted(options[k])}
        if k == "work":
            values = work_names
        if k == "person":
            values = {str(i): profiles[key]["name"] for key, i in people.items()}
        choices = "".join(f'<option value="{text(v)}">{text(label_)}</option>' for v, label_ in values.items())
        selects.append(f'<select aria-label="{label}" id="{k}"><option value="">全部{label}</option>{choices}</select>')
    counts = [
        ("works", len(works), "代表作"), ("evidence", len(papers), "施引论文样本"),
        ("people", len(people), "已核验知名学者"),
        ("confirmed", len(unique([r for r in external if verified(r)])), "有知名学者署名的论文"),
    ]
    metrics = "".join(f'<a href="#{dest}"><strong>{n}</strong>{label}</a>' for dest, n, label in counts)
    strong = sum(impact(r) == "强" for r in external)
    medium = sum(impact(r) == "中" for r in external)
    unknown = sum(impact(r) == "未知" for r in external)
    charts = "".join([
        bars("发表年份 · 篇", [r.get("Paper_Year") for r in papers], True),
        bars("第一作者所在国家或地区 · 篇", [r.get("First_Author_Country") for r in papers]),
        bars("学者层级分布 · 人（按最高层级计）", scholar_tiers_seen, order=list(scholar_tiers.TIER_ORDER)),
        bars("学者荣誉 · 人（可重复计入不同荣誉）", [t for s in profiles.values() for t in set(honors(s))]),
        bars("第一作者机构 · 篇", [r.get("First_Author_Institution") for r in papers]),
    ])
    files = "".join(f'<a download href="./{escape(Path(path).name)}">{label}</a>'
                    for k, label in [("excel", "全部结果"), ("all_renowned", "学者清单"), ("top_renowned", "顶尖学者")]
                    if (path := (downloads or {}).get(k)))
    folder = Path(__file__).parents[1] / "templates" / "investigation"
    parts = dict(metrics=metrics, cards="".join(cards), scholars="".join(scholars) or "暂无已核验学者。",
                 findings=findings(rows, profiles, by_person), charts=charts, files=files,
                 edges=graph,
                 selects="".join(selects), relations="".join(relations),
                 summary=f"在 {len(external)} 条非自引关系中，{strong} 条为强影响，{medium} 条为中等影响，{len(external)-strong-medium-unknown} 条为弱影响，{unknown} 条影响未知。",
                 coverage=f"共 {len(rows)} 条引用关系，含 {len(rows)-len(external)} 条自引。"
                          f"{len(unique([r for r in rows if r.get('PDF_Download')]))} 篇取得 PDF，"
                          f"{len(unique(located))} 篇有正文判读，共 {sum(len(r['Citation_Descriptions']) for r in located)} 处。",
                 css=(folder / "report.css").read_text(encoding="utf8"),
                 js=(folder / "report.js").read_text(encoding="utf8"))
    if not rows:
        parts["summary"] = "本次未取得施引论文。"
    return (folder / "report.html").read_text(encoding="utf8").format_map(parts)
