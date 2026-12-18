"""Compact evidence summaries and scope-checked options for the supervisor."""
from collections import Counter

from .investigation_tools import pair


def build_context(tools, tried, remaining_rounds, history):
    summaries = {t: dict(title=tools.pool[0][0][t]["title"][:160], read=0, covered=0,
                         impacts=Counter(), missing=Counter()) for t in tools.selected}
    repairs = []
    for rid, row in tools.rows.items():
        target, citing = pair(row)
        summary = summaries[target]
        summary["read"] += 1
        if tools.records[rid]["self_citation"].get("is_self_citation"):
            continue
        if row.get("Citation_Descriptions"):
            summary["covered"] += 1
            summary["impacts"][row["Citation_Impact"]["impact"]] += 1
        else:
            summary["missing"][row.get("location_status", "unknown")] += 1
            meta = tools.records[rid]["metadata"]
            if ((meta.get("openalex_id") or (meta.get("oa_pdf_url") and meta["oa_pdf_url"] != meta.get("pdf_url")))
                    and ("alternate", citing) not in tried):
                repairs.append(dict(tool="alternate", relation=rid, citing=citing, title=row["Paper_Title"][:130]))
        for x in row.get("Citation_Evidence") or []:
            eid = x.get("evidence_id")
            if (eid and x.get("expanded_text") and x.get("reference_match") == "confirmed"
                    and x.get("analysis_status") in ("analysis_failed", "insufficient_context")
                    and ("review", rid, eid) not in tried):
                repairs.append(dict(tool="review", relation=rid, evidence=eid,
                                    sentence=x.get("sentence", "")[:200]))

    menu = []
    left = tools.cfg.budget - tools.spent
    if left:
        for t, s in summaries.items():
            if not s["covered"] and ("focus", t) not in tried and tools.select_papers(1, t):
                menu.append(dict(tool="focus", target=t, count=1))
        if tools.select_papers(left):
            menu.append(dict(tool="read", count=min(left, max(5, tools.cfg.budget // 5))))
        for t, source in tools.sources.items():
            if (not source["complete"] and source["collected"] < tools.config.max_citing_papers
                    and ("fetch", t) not in tried):
                menu.append(dict(tool="fetch", target=t))
    repairs.sort(key=lambda r: (r["tool"] != "review", bool(summaries[pair(tools.rows[r["relation"]])[0]]["covered"])))
    menu.extend(repairs[:8])
    pending = [c for c in tools.candidates() if c["key"] not in tools.profiles]
    for c in pending[:3]:
        menu.append(dict(tool="verify", key=c["key"], name=c["name"], reasons=c["reasons"]))
    menu.append(dict(tool="finish"))
    return dict(targets=summaries, remaining_papers=left, remaining_rounds=remaining_rounds,
                scholars=Counter(p["verification_status"] for p in tools.profiles.values()),
                pending_scholars=len(pending), recent=history[-3:], menu=menu)
