"""Standalone academic reader shared by new investigations and historical rebuilds."""
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup, escape

from .report_data import inventory, participant_title, read_if
from .scholar_evidence import SUBSTANTIVE_USES
from .supervisor import load, save
from .synthesis import compose

EXPORTS = {
    "investigation.html": "调查时间线", "scholar_results.xlsx": "Excel 明细",
    "scholar_results_with_citing_desc.xlsx": "引文判读表",
    "scholar_results_all_renowned_scholar.xlsx": "学者明细",
    "scholar_results.json": "原始关系", "token_usage.json": "调查用量",
}


def external(url):
    try:
        parts = urlsplit(url or "")
        if parts.scheme in ("http", "https") and parts.hostname:
            return url
    except (ValueError, TypeError, AttributeError):
        pass
    return ""


def scholar_standing(person):
    if person.get("honors"):
        labels = [h["title"] + (f"（{h['year']} 年）" if h.get("year") else "") for h in person["honors"]]
        return "、".join(labels)
    return participant_title(person) or person.get("category", "")


def citation_description(entry):
    purpose = entry["purpose"]
    positive = entry["sentiment"] == "正面"
    if purpose == "背景综述":
        return "在背景综述中给出了明确正面评价" if positive else "在背景综述中提到该研究"
    action = {
        "方法采用": "采用了目标工作的研究方法",
        "方法扩展": "扩展了目标工作的研究方法",
        "资源复用": "复用了目标工作的研究资源",
        "实验比较": "与目标工作进行了实验比较",
        "评测协议": "沿用了目标工作的评测协议",
    }.get(purpose)
    if action:
        return action + ("，并给出了明确正面评价" if positive else "")
    return "给出了明确正面评价" if positive else f"进行了{purpose or '相关讨论'}"


def work_link_filter(works, numbers):
    """Link full titles and unambiguous short names, preserving the model's spelling."""
    aliases = defaultdict(set)
    for wid, work in works.items():
        title = work["title"].strip()
        if title:
            aliases[title.lower()].add(wid)
        prefix = re.split(r"[:：]", title, maxsplit=1)[0].strip()
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9._+-]{2,35}", prefix) and not prefix.islower():
            aliases[prefix.lower()].add(wid)
    names = {key: numbers[next(iter(ids))] for key, ids in aliases.items() if len(ids) == 1}
    if not names:
        return escape
    choices = "|".join(re.escape(key) for key in sorted(names, key=len, reverse=True))
    pattern = re.compile(r"(?<![a-zA-Z0-9_-])(" + choices + r")(?![a-zA-Z0-9_-])", re.I)

    def link(text):
        parts = pattern.split(text)
        for i in range(1, len(parts), 2):
            number = names.get(parts[i].lower())
            if number:
                parts[i] = Markup('<a class="target-work" href="#w{}"><strong>{}</strong></a>').format(
                    number, parts[i])
        return Markup("").join(parts)

    return link


def render_report(dest, data, root):
    prefix = "" if dest == root else "../"
    files = {prefix+k: v for k,v in EXPORTS.items() if (root/k).exists() or (not prefix and k=="token_usage.json")}
    files["report_evidence.json"] = "报告证据索引"
    numbers = {wid:f"{i:02}" for i,wid in enumerate(data["works"],1)}
    uses, bylines, praise = defaultdict(set), defaultdict(list), {}
    work_praise, work_scholar_papers = defaultdict(list), defaultdict(set)
    scholar_cards = defaultdict(dict)
    for wid,w in data["works"].items():
        for p in w["papers"]:
            for tag in p["tags"]:
                uses[tag].add(p["id"])
            for k in p["scholars"]:
                bylines[k].append((wid,p))
            positive = []
            for ref in p["refs"]:
                e = data["evidence"][ref]
                if e["sentiment"] == "正面":
                    positive.append(ref)
                    if e["summary"]:
                        praise.setdefault(wid, ref)
            if positive:
                work_praise[wid].append((p, positive))
            for key, refs in p.get("scholar_refs", {}).items():
                group = tuple(ref for ref in p["refs"] if ref in refs
                              and (ref in positive or data["evidence"][ref]["purpose"] in SUBSTANTIVE_USES))
                if group:
                    scholar_cards[wid].setdefault(key, []).append((p, group))
                    work_scholar_papers[wid].add(p["id"])
    scholar_roster = defaultdict(list)
    for key, person in data["scholars"].items():
        refs = dict.fromkeys(ref for _, paper in bylines[key] for ref in paper.get("scholar_refs", {}).get(key, ()))
        if refs:
            scholar_roster[person["category"]].append((person, list(refs)))
    data["unique_by_tag"] = {k:len(v) for k,v in uses.items()}
    env = Environment(loader=FileSystemLoader(Path(__file__).parents[1]/"templates"), autoescape=True)
    env.filters["work_links"] = work_link_filter(data["works"], numbers)
    env.filters["external"] = external
    env.filters["scholar_standing"] = scholar_standing
    env.filters["citation_description"] = citation_description
    page = env.get_template("investigation_reader.html").render(
        **data, numbers=numbers, files=files, bylines=bylines, praise=praise, substantive_uses=SUBSTANTIVE_USES,
        scholar_roster=scholar_roster, work_praise=work_praise, work_scholar_papers=work_scholar_papers, scholar_cards=scholar_cards, rebuilt=bool(prefix))
    save(dest/"report_evidence.json", data)
    report = dest/"scholar_dashboard.html"
    report.write_text(page, encoding="utf-8")
    return report


async def rebuild(root):
    from citationclaw.app.config_manager import ConfigManager
    from citationclaw.app.token_meter import install, METER
    from citationclaw.app.token_panel import inject
    from .decision import Model

    folder = root/"agent"
    previous = read_if(folder/"synthesis.json")
    if not previous or not (folder/"state.json").exists():
        raise ValueError("需要含 agent/state.json 和 agent/synthesis.json 的调查结果目录")
    checkpoint = load(folder/"state.json")
    facts = checkpoint["facts"]
    selected = list(facts["reasons"]) or list(previous["works"])
    data = inventory(facts, checkpoint["state"], load(folder/"task.json"), selected,
                     read_if(root/"selected_publications.json", {}).get("selected_publications", []),
                     previous, folder)
    config = ConfigManager().get()
    install()
    METER.reset()
    findings = await compose(data, Model(config) if config.openai_api_key else None)
    findings["renowned_citation_cases"] = previous.get("renowned_citation_cases", {})
    dest = root/datetime.now().strftime("report-%Y%m%d-%H%M%S-%f")
    dest.mkdir()
    save(dest/"synthesis.json", findings)
    totals = METER.summary()
    save(dest/"token_usage.json", totals)
    report = render_report(dest, data, root)
    inject(report, totals)
    if data["incomplete"]:
        print("部分综合未完成，已保留可核查证据。")
    return report
