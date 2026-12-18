"""Standalone academic reader shared by new investigations and historical rebuilds."""
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

from .report_data import inventory, read_if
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


def render_report(dest, data, root):
    prefix = "" if dest == root else "../"
    files = {prefix+k: v for k,v in EXPORTS.items() if (root/k).exists() or (not prefix and k=="token_usage.json")}
    files["report_evidence.json"] = "报告证据索引"
    numbers = {wid:f"{i:02}" for i,wid in enumerate(data["works"],1)}
    uses, bylines, praise = defaultdict(set), defaultdict(list), {}
    for wid,w in data["works"].items():
        for p in w["papers"]:
            for tag in p["tags"]:
                uses[tag].add(p["id"])
            for k in p["scholars"]:
                bylines[k].append((numbers[wid],p))
            for ref in p["refs"]:
                e = data["evidence"][ref]
                if e["sentiment"] == "正面" and e["summary"]:
                    praise.setdefault(wid, ref)
    data["unique_by_tag"] = {k:len(v) for k,v in uses.items()}
    env = Environment(loader=FileSystemLoader(Path(__file__).parents[1]/"templates"), autoescape=True)
    env.filters["external"] = external
    page = env.get_template("investigation_reader.html").render(
        **data, numbers=numbers, files=files, bylines=bylines, praise=praise, rebuilt=bool(prefix))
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
