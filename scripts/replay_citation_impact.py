"""Replay localized Phase 4 evidence against Phase 1.5 profiles, without touching the pipeline."""
import argparse
import asyncio
from collections import Counter, defaultdict
import json
import re
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citationclaw.core.citation_impact import (
    IMPACT, TONES, aggregate, check_attribution, judge, numeric_array,
)


def readlines(path):
    with path.open(encoding="utf8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def prepare(source, run):
    profiles = json.loads((run / "phase1_5/profiles.json").read_text(encoding="utf8"))
    abstracts = {}
    phase2 = run / "phase2_pdf_authors.jsonl"
    if phase2.exists():
        abstracts = {r["relation_id"]: r["metadata"].get("abstract") for r in readlines(phase2)}
    groups = defaultdict(list)
    for r in readlines(source):
        rid = r["Citation_Relation_ID"]
        target = r["Target_Paper_ID"]
        profile = profiles.get(target.split(":")[-1], {}).get("profile") or {
            "summary": (r.get("Target_Metadata") or {}).get("contribution_summary"), "contributions": []}
        old = {d["evidence_id"]: d for d in r["Citation_Descriptions"]}
        seen = set()
        for x in r["Citation_Evidence"]:
            if not x.get("sentence") or x.get("reference_match") != "confirmed":
                continue
            eid = x["evidence_id"]
            if eid in seen:
                raise ValueError(f"Duplicate evidence {rid}/{eid}")
            seen.add(eid)
            if eid not in old and x.get("analysis_status") != "insufficient_context":
                continue
            cohort = "main" if eid in old else "retry"
            groups[rid, cohort].append(dict(
                relation_id=rid, target_id=target, citing_id=r["Citing_Paper_ID"], cohort=cohort,
                target=r["Citing_Paper"], citing=r["Paper_Title"], profile=profile,
                evidence_id=eid, evidence=x, old=old.get(eid), attempts=[], new=None))
        if not old.keys() <= seen or len(old) != len(r["Citation_Descriptions"]):
            raise ValueError(f"Unmatched baseline {rid}")
    return groups, abstracts


def label(d):
    return " / ".join(d.get(k, "—") for k in ("purpose", "impact", "sentiment")) if d else "未决"


def review(r):
    new, old = r["new"] or {}, r["old"] or {}
    return (not new or new["impact"] in ("强", "未知") or new["sentiment"] in ("正面", "未决")
            or any(new[k] != old.get(k) for k in ("purpose", "sentiment")))


def report(rows, out):
    groups = defaultdict(list)
    for r in rows:
        groups[r["relation_id"], r["cohort"]].append(r)
    rels = [aggregate(group) for group in groups.values()]
    with (out / "relations.jsonl").open("w", encoding="utf8") as f:
        for rel in rels:
            print(json.dumps(rel, ensure_ascii=False), file=f)
    main = [r for r in rows if r["cohort"] == "main"]
    retry = [r for r in rows if r["cohort"] == "retry"]
    primary = [r for r in rels if r["cohort"] == "main"]
    good = [r["new"] for r in main if r["new"]]
    summary = ["# 引用影响分析", "",
               f"主样本 {len(main)} 处，返回有效结构 {len(good)} 处，失败 {len(main)-len(good)} 处。"
               f"共 {len(primary)} 条关系，{len({r['citing_id'] for r in primary})} 篇独立施引论文。",
               f"另有 {len(retry)} 处单独补判，未计入主统计。", ""]
    dependent = {r["citing_id"] for r in primary if r["impact"] in ("强", "中")}
    summary += [f"有强或中依赖证据的独立施引论文 {len(dependent)} 篇。", ""]
    for title, data, keys in [("位置", good, ("purpose", "impact", "sentiment")),
                              ("关系", primary, ("impact", "sentiment"))]:
        summary += [f"## {title}统计", ""]
        for key in keys:
            summary.append("- " + "，".join(f"{k} {n}" for k,n in Counter(r[key] for r in data).most_common()))
        tones = TONES + (["混合"] if title == "关系" else [])
        summary += ["", "|影响|" + "|".join(tones) + "|", "|---" * (1+len(tones)) + "|"]
        for grade in reversed(IMPACT):
            summary.append("|" + grade + "|" + "|".join(str(sum(
                r["impact"] == grade and r["sentiment"] == tone for r in data)) for tone in tones) + "|")
        summary.append("")
    for title, key in [("实际依赖", "impact"), ("明确肯定", "正面"), ("局限或负面评价", "负面")]:
        summary += ["## " + title, ""]
        start = len(summary)
        for rel in sorted(primary, key=lambda x: -IMPACT.index(x["impact"])):
            for r in groups[rel["relation_id"], "main"]:
                d = r["new"]
                if d and ((key == "impact" and rel["impact"] in ("强", "中") and r["evidence_id"] == rel["strongest"])
                          or d["sentiment"] == key or (key == "负面" and d["purpose"] == "局限讨论")):
                    summary.append(f"- **{r['citing']}** → {r['target']}（第 {r['evidence'].get('page')} 页，"
                                   f"{r['evidence_id']}，{label(d)}）{d['summary']}")
        if len(summary) == start:
            summary.append("本次未识别到符合条件的证据。")
        summary.append("")
    summary += ["## 单独补判（不计入主统计）", ""]
    for r in retry:
        summary.append(f"- {r['citing']} → {r['target']} · {r['evidence_id']} · {label(r['new'])} · "
                       + ((r["new"] or {}).get("summary") or r["attempts"][-1]["reason"]))
    comparison = ["# 逐条对照", "", "标签依次为用途、研究依赖、态度。★ 表示重点复核。", ""]
    for i,r in enumerate(rows, 1):
        d, x = r["new"] or {}, r["evidence"]
        comparison += [f"## {i}. {'★ ' if review(r) else ''}{r['citing']} → {r['target']}", "",
                       f"{r['cohort']} · {r['evidence_id']} · 第 {x.get('page')} 页 · {x['section']}", "",
                       "> " + re.sub(r"[\x00-\x1f]", " ", x["sentence"]), "", f"- 旧 {label(r['old'])}　{(r['old'] or {}).get('summary','')}",
                       f"- 新 {label(d)}　{d.get('summary','')}　{r['attempts'][-1]['reason'] or ''}", ""]
    summary += ["## 一致性检查", ""]
    for i, r in enumerate(rows, 1):
        if "raw_answer" in r:
            summary.append(f"- 对照第 {i} 条 · {label(r['raw_answer'])} → {label(r['new'])} · {r['new']['reason']}")
    for name, lines in [("comparison", comparison), ("summary", summary)]:
        (out / (name+".md")).write_text("\n".join(lines), encoding="utf8")
    print("\n".join(summary[:19]))


async def run(args):
    from openai import AsyncOpenAI
    from citationclaw.app.config_manager import ConfigManager
    from citationclaw.app.token_meter import install, METER
    from citationclaw.core.http_utils import deepseek_request_options, make_async_client

    groups, abstracts = prepare(args.source, args.run)
    print(Counter(r["cohort"] for group in groups.values() for r in group))
    if args.check:
        return
    cfg = ConfigManager().get()
    model = cfg.dashboard_model or cfg.openai_model
    url = cfg.effective_light_base_url().rstrip("/")
    out = Path(tempfile.mkdtemp(prefix="phase4-impact-", dir=args.source.parent.parent))
    print(out, flush=True)
    install()
    limit = asyncio.Semaphore(6)
    async with AsyncOpenAI(api_key=cfg.effective_light_api_key(), base_url=url+"/",
                           http_client=make_async_client(timeout=180.0)) as client:
        async def ask(prompt):
            async with limit:
                result = await client.chat.completions.create(
                    model=model, temperature=0, response_format={"type": "json_object"},
                    messages=[{"role":"user","content":prompt}], **deepseek_request_options(url, model))
                return json.loads(result.choices[0].message.content)

        with (out / "evidence.jsonl").open("w", encoding="utf8") as f:
            async def process(rid, group):
                await judge(group, abstracts.get(rid), ask)
                return group
            for cohort in ("main", "retry"):
                jobs = [process(rid, group) for (rid, c), group in groups.items() if cohort == c]
                for job in asyncio.as_completed(jobs):
                    for row in await job:
                        check_attribution(row)
                        print(json.dumps(row, ensure_ascii=False), file=f)
                    f.flush()
    METER.write_json(out / "token_usage.json")
    print(METER.summary()["totals"])
    report(list(readlines(out / "evidence.jsonl")), out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Phase 4 results JSONL")
    parser.add_argument("--run", type=Path, required=True, help="Original survey directory")
    parser.add_argument("--check", action="store_true", help="Validate joins without model calls")
    asyncio.run(run(parser.parse_args()))
