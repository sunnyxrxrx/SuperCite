"""Build one evidence inventory for live reports and read-only historical rebuilds."""
from collections import Counter, defaultdict
import re

from citationclaw.core.investigation import work_key
from citationclaw.core.scholar_rank import scholar_category
from .state import STOP_LABELS
from .scholar_evidence import SUBSTANTIVE_USES
from citationclaw.core.citation_impact import has_explicit_evaluation
from .supervisor import load


def read_if(path, default=None):
    return load(path) if path.is_file() else default


def participants(t):
    known = {c["key"]: c["relations"] for c in t.candidates()}
    return {
        k: dict(name=p["name"], relations=known[k], identity_evidence=p["identity_evidence"],
                category=scholar_category(p), standing=p.get("standing", {}),
                title=participant_title(p), field_reason=p.get("field_reason", ""), h_index=p.get("h_index"),
                citation_count=p.get("citation_count"),
                **({"field_verified":p["field_verified"]} if "field_verified" in p else {}),
                honors=[h for h in p["honors"] if h["status"] == "verified" and h.get("evidence")])
        for k, p in t.profiles.items()
        if k in known and p.get("verification_status") == "verified"
        and p.get("identity_verified") and p.get("identity_evidence")
    }


def participant_title(profile):
    title = profile.get("title") or ""
    if re.fullmatch(r"(?:Automatic )?Speech Recognition Group\s*负责人", title, re.I):
        evidence = " ".join((source.get("snippet") or "") for source in (profile.get("standing") or {}).values())
        if re.search(r"Aalto University", evidence, re.I) and re.search(r"speech recognition group", evidence, re.I):
            return "阿尔托大学自动语音识别研究组负责人"
        return "语音识别研究组负责人"
    return title or "、".join(
        h["title"] for h in profile.get("honors", []) if h["status"] == "verified" and h.get("evidence")
    )


def scholar_links(previous):
    """A participant may have signed other papers. Only use case-specific links."""
    people = previous.get("verified_participants", {})
    links = defaultdict(list)
    for wid, case in previous.get("renowned_citation_cases", {}).items():
        for paper in case["papers"]:
            for key in paper.get("scholars", []):
                p = people.get(key, {})
                rid = paper["relation"]
                if rid not in p.get("relations", []) or not p.get("identity_evidence"):
                    continue
                if scholar_category(p):
                    links[wid, rid].append((key, set(paper["refs"])))
    return links


def passage(row, pos, judgment, ref, short, rid):
    text = pos.get("text")
    if pos.get("context_expanded") or not text or text == pos["sentence"]:
        text = pos.get("expanded_text") or text
    source = pos.get("source") or row.get("Fulltext_Source") or ("pdf" if row.get("PDF_Download") else "")
    url = pos.get("source_url") or row.get("Fulltext_URL") or ""
    version = pos.get("source_version") or ""
    if not version and (m := re.search(r"arxiv\.org/(?:html|pdf|abs)/[\d.]+(v\d+)\b", url)):
        version = m[1]
    purpose = judgment.get("purpose")
    if purpose in SUBSTANTIVE_USES and judgment.get("impact") in (None, "未知"):
        purpose = "其他"
    return dict(id=ref, short=short, relation=rid, title=row["Paper_Title"],
                quote=pos["sentence"], context=text if text != pos["sentence"] else "",
                page=pos.get("page"), section=pos.get("section"), citation_key=pos.get("citation_key"),
                purpose=purpose, impact=judgment.get("impact"),
                sentiment=judgment.get("sentiment"), summary=judgment.get("summary"),
                contribution=judgment.get("contribution"), source=source, source_url=url,
                source_locator=pos.get("source_locator") or {}, version=version,
                verification=(pos.get("verification") or {}).get("status"))


def issue(row):
    states = {x.get("analysis_status") for x in row.get("Citation_Evidence") or []}
    states.update("verification_" + str((x.get("verification") or {}).get("status"))
                  for x in row.get("Citation_Evidence") or [])
    states.add(row.get("analysis_status"))
    if "verification_pending" in states:
        return "待独立核验"
    if "verification_rejected" in states:
        return "引用核验未通过"
    if row.get("location_status") == "pdf_unavailable" or not (
            row.get("PDF_Download") or row.get("Fulltext_Source") or row.get("Citation_Evidence")):
        return "未取得全文"
    if row.get("location_status") == "reference_not_found":
        return "参考文献表未匹配到目标作"
    if not any(x.get("sentence") for x in row.get("Citation_Evidence") or []):
        return "未定位到引文"
    return "判读证据不足"


def decision_example(folder, history):
    # Prefer an actual response to evidence over an initial allocation.
    options = []
    for prev, cur in zip(history, history[1:]):
        if prev["tool"] != "investigate_papers" or cur["status"] not in ("ok", "partial"):
            continue
        step = read_if(folder / f"turn-{cur['turn']}.json", {})
        args = step.get("args", {})
        reason = args.get("reason") or cur.get("reason")
        if not reason:
            continue
        before = prev.get("progress") or {}
        observation = args.get("observation") or (
            f"第 {prev['turn']} 轮新增 {before['positions']} 处引文。" if "positions" in before else "")
        progress = cur.get("progress") or {}
        result = {"verify_scholars": "核验署名", "start_work": "切换代表作",
                  "investigate_papers": "追加精读", "finish_investigation": "结束调查",
                  "close_work": "结束本篇"}.get(cur["tool"], cur["tool"])
        if cur["tool"] == "verify_scholars":
            result += f" · 本批处理 {len(step.get('result') or {})} 人"
        elif progress.get("positions") is not None:
            result += f" · 新增 {progress['positions']} 个原文位置"
        elif progress.get("edges") is not None:
            result += f" · 新增 {progress['edges']} 条关系"
        score = (bool(observation), cur["tool"] == "verify_scholars", cur["tool"] != "start_work")
        options.append((score, dict(before=prev["turn"], turn=cur["turn"], observation=observation,
                                    reason=reason, result=result, tool=cur["tool"])))
    return max(options, key=lambda x: x[0])[1] if options else None


def inventory(facts, state, task, selected, publications, previous, folder):
    """Use the same work and relation keys as the investigation checkpoint."""
    plans = (facts.get("schedule") or {}).get("plans", {})
    by_work = {work_key(w): w for w in publications}
    links = scholar_links(previous)
    evidence, works, people = {}, {}, {}
    docs, effective = set(), set()
    refs = {}
    rows = defaultdict(list)
    for rid, row in facts["rows"].items():
        rows[row["Target_Paper_ID"].removeprefix("openalex:")].append((rid, row))
    for wid in selected:
        plan = plans.get(wid, {})
        card = facts["cards"].get(wid, {})
        profile = (facts.get("features", {}).get(wid) or {}).get("profile") or {}
        src = facts["sources"].get(wid, {})
        w = {**facts["works"].get(wid, {}), **src.get("target_metadata", {}), **by_work.get(wid, {})}
        authors = w.get("authors") or []
        index = w.get("target_author_index")
        if index is None and task.get("author_id"):
            index = next((i for i, a in enumerate(authors) if task["author_id"] in
                          [str(a.get(k, "")).split("/")[-1] for k in ("openalex_id", "s2_id")]), None)
        ordinal = index + 1 if isinstance(index, int) and 0 <= index < len(authors) else None
        papers = {}
        for rid, row in rows[wid]:
            doc = row["Citing_Paper_ID"].removeprefix("openalex:")
            docs.add(doc)
            paper = papers.setdefault(doc, dict(id=doc, title=row["Paper_Title"], year=row.get("Paper_Year"),
                url=row.get("Paper_Link"), refs=[], scholars=[], scholar_refs={}, issues=[], relations=[], self_cite=False))
            paper["relations"].append(rid)
            if row.get("Is_Self_Citation"):
                paper["self_cite"] = True
                continue
            judgments = {d["evidence_id"]: d for d in row.get("Citation_Descriptions") or [] if d.get("evidence_id")}
            found = False
            for pos in row.get("Citation_Evidence") or []:
                eid = pos.get("evidence_id")
                j = judgments.get(eid)
                audit = pos.get("verification") or {}
                if (not j or (j.get("impact") in (None, "未知") and not has_explicit_evaluation(j))
                        or not (pos.get("sentence") or "").strip()
                        or pos.get("reference_match") != "confirmed" or pos.get("analysis_status") != "completed"
                        or (audit and audit.get("status") not in ("verified", "revised"))):
                    continue
                found = True
                ref = f"{rid}@{facts['versions'][rid]}:{eid}"
                if ref in evidence:
                    continue
                short = f"E{len(evidence)+1:03d}"
                evidence[ref] = passage(row, pos, j, ref, short, rid)
                refs[short] = ref
                paper["refs"].append(ref)
                effective.add(doc)
                for key, allowed in links[wid, rid]:
                    if ref in allowed:
                        person = previous["verified_participants"][key]
                        people[key] = dict(person, category=scholar_category(person), title=participant_title(person))
                        paper["scholar_refs"].setdefault(key, []).append(ref)
                        if key not in paper["scholars"]:
                            paper["scholars"].append(key)
            if not found:
                paper["issues"].append(issue(row))
        counts = Counter()
        for paper in papers.values():
            entries = [evidence[r] for r in paper["refs"]]
            uses = {e["purpose"] for e in entries if e["purpose"]}
            praised = any(e["sentiment"] == "正面" for e in entries)
            if praised:
                uses.add("明确正评")
            if paper["scholars"]:
                uses.add("知名学者署名")
            counts.update(uses)
            paper["tags"] = sorted(uses)
            paper["group"] = ("自引" if paper["self_cite"] else "用途未知" if not entries else
                "重点" if praised or paper["scholars"] or any(
                    e["sentiment"] == "中性" and e["purpose"] in SUBSTANTIVE_USES
                    for e in entries) else "其他已核查")
        works[wid] = dict(title=w["title"], year=w.get("year"), venue=w.get("venue"),
            cited=w.get("cited_by_count"), url=w.get("url") or ("https://doi.org/"+w["doi"] if w.get("doi") else ""),
            ordinal=ordinal, total_authors=None if w.get("is_authors_truncated") else len(authors),
            corresponding=card.get("corresponding"), summary=w.get("contribution_summary") or profile.get("summary") or card.get("summary"),
            contributions=w.get("contributions") or profile.get("contributions"), topics=plan.get("topics", []),
            byline=w.get("raw_author_name"), match=w.get("topic_match"),
            reason=plan.get("reason") or w.get("selection_reason") or facts["reasons"].get(wid),
            collected=src.get("collected"), collection_stop=src.get("collection_stop"),
            scholar_candidates=previous.get("renowned_citation_cases", {}).get(wid, {}).get("scholar_candidates", []),
            papers=sorted(papers.values(), key=lambda p: (p["group"] != "重点", not p["scholars"], "明确正评" not in p["tags"])),
            counts=dict(counts), effective=sum(bool(p["refs"]) for p in papers.values()),
            unknown=sum(p["group"] == "用途未知" for p in papers.values()))
    collected = [w["collected"] for w in works.values()]
    stats = dict(candidates=len(facts["works"]), selected=len(works),
                 collected=sum(collected) if all(isinstance(x,int) for x in collected) else None,
                 relations=sum(len(rows[k]) for k in works), documents=len(docs),
                 attempts=len(set(facts["attempts"])), effective=len(effective), passages=len(evidence),
                 scholars=len(people), categories=dict(Counter(p["category"] for p in people.values())),
                 unknown=len(docs-effective-{p["id"] for w in works.values()
                     for p in w["papers"] if p["self_cite"]}))
    author = facts.get("author", {})
    return dict(schema=2, task=task, works=works, stats=stats, refs=refs, evidence=evidence,
                scholars=people, decision=decision_example(folder, state.get("history", [])),
                stop=STOP_LABELS.get((state.get("finish") or {}).get("stop_reason")) or {
                    "round_limit":"决策轮次用尽","request_limit":"请求额度用尽","token_limit":"Token 额度用尽"
                }.get(state.get("stop"), "调查已结束"),
                warning=author.get("identity_warning"), fields=author.get("direction_fields") or task.get("identity_fields") or [],
                identity=author.get("identity_status"), institution_id=author.get("institution_id"),
                skipped=(facts.get("schedule") or {}).get("skipped", {}),
                uncovered=(state.get("work_scope") or {}).get("uncovered", []),
                gaps=[task["goals"][i-1] for i in range(1,len(task["goals"])+1)
                      if (state.get("goal_evidence") or {}).get(f"G{i}",{}).get("status")=="open"],
                filters=dict(Counter(x.get("reason", "other") for x in facts.get("filters", []))),
                unprocessed=(state.get("reading_coverage") or {}).get("unprocessed_relations"))


def inheritance_groups(work, evidence):
    """Collect verified uses before sampling, scoped to paper, purpose and contribution."""
    groups = {}
    for paper in work["papers"]:
        for ref in paper["refs"]:
            entry = evidence[ref]
            if entry["purpose"] not in {"方法采用", "方法扩展", "资源复用", "评测协议"}:
                continue
            contribution = entry.get("contribution") or ""
            key = (paper["id"], entry["purpose"], str(contribution).strip().casefold() or ref)
            group = groups.setdefault(key, dict(
                paper=paper["title"], purpose=entry["purpose"], contribution=contribution,
                judgment=entry["summary"] or entry["quote"], refs=[]))
            group["refs"].append(entry["short"])
    return list(groups.values())
