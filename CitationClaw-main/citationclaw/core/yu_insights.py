"""Pure, deterministic analysis of saved Hub observations. No network or model calls."""

import csv
from collections import Counter


from citationclaw.core.ecosystem_activity import BASE, HUB, count, valid_repo
from citationclaw.core.community_report import safe_cell

TYPES = {
    "finetune": "微调",
    "adapter": "适配器",
    "quantized": "量化",
    "merge": "合并",
    "unspecified": "未分类",
}
LANG = dict(
    en="英语",
    vi="越南语",
    th="泰语",
    es="西班牙语",
    ru="俄语",
    ar="阿拉伯语",
    de="德语",
    zh="中文",
    ami="阿美语",
    pt="葡萄牙语",
    fr="法语",
    it="意大利语",
    id="印尼语",
    ms="马来语",
    hi="印地语",
    ja="日语",
    uk="乌克兰语",
    pl="波兰语",
    ta="泰米尔语",
    tr="土耳其语",
)


def analyze(hub):
    unique = {}
    for row in (hub or {}).get("derivatives", []):
        name = row.get("model")
        if (
            not valid_repo(name)
            or name.lower() == BASE.lower()
            or name.lower() in unique
            or str(row.get("base", "")).lower() != BASE.lower()
        ):
            continue
        tags = row.get("languages") or []
        if isinstance(tags, str):
            tags = [tags]
        tags = sorted({s.strip().lower() for s in tags if isinstance(s, str) and s.strip()})
        kind = row.get("relation")
        unique[name.lower()] = dict(
            model=name,
            url=HUB + "/" + name,
            relation=kind if kind in TYPES else "unspecified",
            languages=tags,
            downloads=count(row.get("downloads_30d")),
            license=row.get("license"),
        )
    rows = sorted(
        unique.values(), key=lambda r: (r["downloads"] is None, -(r["downloads"] or 0), r["model"].lower())
    )
    measured = [m for m in rows if m["downloads"] is not None]
    total = sum(m["downloads"] for m in measured)
    positive = [m for m in measured if m["downloads"] > 0]
    languages = Counter(tag for m in rows for tag in m["languages"])
    types = Counter(m["relation"] for m in rows)
    for i, row in enumerate(rows):
        row.update(
            rank=i + 1 if row["downloads"] is not None else None,
            kind=TYPES[row["relation"]],
            language_names=[LANG.get(tag, tag) for tag in row["languages"]],
        )
    top = positive[:3]
    shares = sum(m["downloads"] for m in top)
    return dict(
        quant_case=next((r for r in positive if r["relation"] == "quantized"), None),
        rows=rows,
        n=len(rows),
        measured=len(measured),
        zero=len(measured) - len(positive),
        missing=len(rows) - len(measured),
        total=total if measured else None,
        multilingual=sum(len(m["languages"]) > 1 for m in rows),
        untagged=sum(not m["languages"] for m in rows),
        tag_count=len(languages),
        top=top,
        top_sum=shares,
        top_share=round(100 * shares / total, 1) if total else None,
        peak=positive[0]["downloads"] if positive else 0,
        types=[
            dict(key=t, name=TYPES[t], n=n, pct=round(n * 100 / len(rows), 1)) for t, n in types.most_common()
        ],
        languages=[
            dict(tag=t, name=LANG.get(t, t), n=n)
            for t, n in sorted(languages.items(), key=lambda v: (-v[1], v[0]))
        ],
    )


def enrich(data, followups=None):
    report = analyze(data["activity"].get("hub"))
    data["analytics"] = report
    data["summary"].update(
        derivative_models=report["n"],
        language_tags=report["tag_count"],
        sample_downloads_30d=report["total"],
        top3_share=report["top_share"],
    )
    matches = data["discovery"]["matches"]
    curated = {r["repository"].lower() for r in data["projects"]}
    data["discovery"]["outside_list"] = sorted(
        {r["repository"] for r in matches if r["repository"].lower() not in curated}
    )
    if followups:
        data["followups"] = dict(checked_on=followups["checked_on"], usage=followups["usage"])
        for row in matches:
            row.pop("manual_link", None)
            for evidence in followups["project"]:
                v = row["verification"]
                if (
                    row["paper_id"] == evidence["paper_id"]
                    and row["repository"] == evidence["repository"]
                    and row["github"].get("github_id") == evidence["github_id"]
                    and v.get("title_match")
                    and v.get("identifier_match") == row["paper_id"]
                ):
                    row["manual_link"] = evidence
    return data


def export_tables(folder, data):
    def write(name, columns, rows):
        with (folder / name).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(columns)
            for fields in rows:
                w.writerow([safe_cell(v) for v in fields])

    result = data["analytics"]
    write(
        "derivatives.csv",
        ["rank", "model", "relation", "languages", "downloads_30d", "license", "base", "url"],
        (
            (
                r["rank"],
                r["model"],
                r["relation"],
                " | ".join(r["languages"]),
                r["downloads"],
                r["license"],
                BASE,
                r["url"],
            )
            for r in result["rows"]
        ),
    )
    write(
        "languages.csv",
        ["language_tag", "label", "model_count"],
        ((r["tag"], r["name"], r["n"]) for r in result["languages"]),
    )
    write(
        "project_links.csv",
        [
            "paper_id",
            "title",
            "repository",
            "status",
            "identifier",
            "reason",
            "url",
            "manual_paper_url",
            "manual_previous_url",
        ],
        (
            (
                r["paper_id"],
                r["title"],
                r["repository"],
                r["verification"]["status"],
                r["verification"].get("identifier_match"),
                r["verification"]["reason"],
                r["repository_url"],
                r.get("manual_link", {}).get("paper_url"),
                r.get("manual_link", {}).get("old_url"),
            )
            for r in data["discovery"]["matches"]
        ),
    )
    hub = data["activity"].get("hub") or {}
    write(
        "code_usage.csv",
        ["source", "space", "revision", "file", "status", "lines", "url"],
        [
            ("reviewed", r["space"], r["revision"], "app.py", "manual_evidence", "", r["url"])
            for r in data["reviewed_pages"]["usage"]
        ]
        + [
            (
                "separate_manual_review",
                r["space"],
                r["revision"],
                "app.py",
                "manual_evidence",
                ",".join(map(str, r["lines"])),
                r["url"],
            )
            for r in data.get("followups", {}).get("usage", [])
        ]
        + [
            (
                "static",
                r["space"],
                r.get("revision"),
                r.get("file"),
                r["status"],
                ",".join(map(str, r.get("lines") or [])),
                r.get("url"),
            )
            for r in hub.get("scans", [])
        ],
    )
