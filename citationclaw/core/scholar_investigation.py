"""Join by citation relationship, choose authors once and reuse verified evidence."""
import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unicodedata

from citationclaw.config.rules_loader import RulesLoader
from .academic_registry import AcademicRegistry, bare, norm
from .pipeline_adapter import PipelineAdapter
from .scholar_rank import diversity_verdict, tier_of, scholar_category


VERIFIED_AUTHOR_CACHE = "verified_authors_v17"


def rules_fingerprint():
    folder = Path(__file__).resolve().parents[1] / "config" / "rules"
    digest = hashlib.sha256()
    for name in ("scholar_tiers.yaml", "institutions.yaml"):
        digest.update((folder / name).read_bytes())
    return digest.hexdigest()[:16]


def base_rows(records):
    adapter = PipelineAdapter()
    rows = []
    for i, r in enumerate(records, 1):
        entry = adapter.to_legacy_record(
            paper=r["paper"], metadata=r["metadata"], self_citation=r["self_citation"],
            renowned_scholars=None, citing_paper=r["canonical_title"], record_index=i,
            api_authors_snapshot=r.get("api_authors_snapshot", []),
            pdf_authors_snapshot=r.get("pdf_authors_snapshot", []),
            pdf_downloaded=bool(r.get("pdf_path")), pdf_path=r.get("pdf_path") or "")
        row = entry[str(i)]
        if row["Citation_Relation_ID"] != r["relation_id"]:
            raise ValueError("Phase 2 changed citation-relation order.")
        rows.append(row)
    return rows


def priority(row, enabled):
    if not enabled:
        return 2
    impact = row.get("Citation_Impact") or {}
    if impact.get("impact") == "强":
        return 3
    if (impact.get("impact") == "中" or impact.get("positive_evidence_ids")
            or impact.get("negative_evidence_ids") or any(
                d.get("purpose") == "局限讨论" and d.get("impact") not in (None, "未知")
                for d in row.get("Citation_Descriptions", []))):
        return 2
    return int(impact.get("impact") == "弱")





def identity_name(text):
    if "," in text:
        last, first = text.split(",", 1)
        text = first + " " + last
    return norm("".join(c for c in unicodedata.normalize("NFKD", text.replace("ı", "i"))
                        if not unicodedata.combining(c)))


def same_org(left, right):
    if left == right:
        return True
    skip = set("university of and the department school computer science technology china usa uk group "
               "lab team research institute international united states national college speech".split())
    if left and right and (left in right or right in left):
        return True
    return bool((set(left.split()) & set(right.split())) - skip)


def compatible_groups(entries):
    clusters = []
    for item in entries:
        author = item[0]
        org, oid = norm(author.get("affiliation")), bare(author.get("orcid"))
        for cluster in clusters:
            if all((not oid or not t[0].get("orcid") or oid == bare(t[0]["orcid"]))
                   and same_org(org, norm(t[0].get("affiliation"))) for t in cluster):
                cluster.append(item)
                break
        else:
            clusters.append([item])
    return clusters


def author_key(a, rid, index):
    name = identity_name(a["name"])
    inst = norm(a.get("affiliation"))
    for key in ("openalex_id", "s2_id", "orcid"):
        if a.get(key):
            return key + ":" + bare(str(a[key])) + ":" + name
    return f"{name}@{inst}" if inst else f"{rid}#{index}"


def select(records, rows, enabled, registry=None, *, screened=False):
    registry = registry or AcademicRegistry()
    pre_filter = RulesLoader().get("scholar_tiers")["pre_filter"]
    threshold = pre_filter["h_index_threshold"]
    citation_threshold = pre_filter.get("citation_threshold", 3000)
    groups = defaultdict(list)
    for r, row in zip(records, rows, strict=True):
        rid = r["relation_id"]
        if rid != row["Citation_Relation_ID"]:
            raise ValueError("Phase 3 changed citation-relation order.")
        if r["self_citation"].get("is_self_citation"):
            continue
        for i, a in enumerate((r["metadata"] or {}).get("authors") or []):
            if not (a.get("name") or "").strip():
                continue
            groups[author_key(a, rid, i)].append((a, row, priority(row, enabled)))
    selected = []
    for key, entries in groups.items():
        # Avoid transferring a verified profile to a conflicting byline.
        for group in compatible_groups(entries):
            a, row, level = max(group, key=lambda t: (t[2], bool(t[0].get("orcid")), bool(t[0].get("affiliation"))))
            matches = registry.match_author(a)
            h = max(int(t[0].get("h_index") or 0) for t in group)
            citations = max(int(t[0].get("citation_count") or 0) for t in group)
            reasons = []
            # Only the Agent has already screened the citation passages.
            # Preserve the existing gates for legacy callers with raw rows.
            direct = any(m["match_method"] in ("name", "orcid", "openalex_id", "s2_id") for m in matches)
            if direct and (screened or level):
                reasons.append("名录直接匹配")
            elif screened and any(m["match_method"] == "pinyin" for m in matches):
                reasons.append("名录拼音匹配")
            if (screened or level >= 2) and h >= threshold:
                reasons.append(f"h-index ≥ {threshold}")
            if screened and citations >= citation_threshold:
                reasons.append(f"引用 ≥ {citation_threshold}")
            if not reasons:
                continue
            candidate = {k: a.get(k) for k in ("name", "affiliation", "openalex_id", "s2_id", "orcid", "country")}
            candidate["affiliations"] = list(dict.fromkeys(
                affiliation for author, _, _ in group
                if (affiliation := (author.get("affiliation") or "").strip())
            ))
            fingerprint = json.dumps([key, norm(a.get("affiliation")), bare(a.get("orcid"))], ensure_ascii=False)
            candidate.update(key=hashlib.sha256(fingerprint.encode()).hexdigest(), h_index=h,
                             citation_count=citations, paper=row["Paper_Title"], priority=level,
                             matches=matches, reasons=reasons,
                             relations=list(dict.fromkeys(t[1]["Citation_Relation_ID"] for t in group)))
            selected.append(candidate)
    return sorted(selected, key=lambda c: (-c["priority"], -c["h_index"], c["name"]))


def dump_lines(path, rows):
    with path.open("w", encoding="utf8") as f:
        for row in rows:
            print(json.dumps(row, ensure_ascii=False), file=f)


def read_cached(c, directory):
    path = directory / (c["key"] + ".json")
    if not path.is_file():
        return None
    try:
        result = json.loads(path.read_text(encoding="utf8"))
        if (result.get("rules") == rules_fingerprint()
                and result["verification_status"] == "verified" and result["key"] == c["key"]
                and result["identity_verified"] and result["identity_evidence"]
                and scholar_category(result)):
            return {**result, **c, "cached": True}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_cached(profile, directory):
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=directory, delete=False) as f:
        json.dump(dict(profile, rules=rules_fingerprint()), f, ensure_ascii=False)
    Path(f.name).replace(directory / (profile["key"] + ".json"))


def write_review(out, profiles, stats):
    lines = ["# 学者调查核验", "", f"候选 {len(profiles)} · 缓存 {stats['cached']} · 联网请求 {stats['requests']}",
             "", "仅身份和荣誉均获确认的作者进入正式名单。论文署名不代表个人评价。", ""]
    for p in profiles:
        lines += [f"## {p['name']} · {p['verification_status']}", "",
                  f"{p['paper']} · {p.get('affiliation') or '机构未知'}", "",
                  "、".join(p["reasons"]), "", p["identity_reason"], ""]
        for s in p.get("identity_evidence", []):
            lines.append(f"- [身份来源]({s['url']}) {s['title']}")
        if p.get("title"):
            lines.append(f"- 头衔或荣誉 · {p['title']}")
        if p.get("field_reason"):
            lines.append(f"- 领域判断 · {p['field_reason']}")
        for kind, src in p.get("standing", {}).items():
            lines.append(f"- [{kind}]({src['url']}) {src['snippet']}")
        for h in p["honors"]:
            lines.append(f"- {h['title']} {h.get('year') or ''} · {h['status']} · {h['reason']}")
            for s in h["evidence"]:
                lines.append(f"  - [荣誉来源]({s['url']}) {s['title']}")
        lines.append("")
    (out / "verification_review.md").write_text("\n".join(lines), encoding="utf8")


async def investigate(candidates, ctx, out, cache):
    from openai import AsyncOpenAI
    from .http_utils import make_async_client
    from .scholar_verification import verify

    cfg = ctx.config
    out.mkdir(parents=True, exist_ok=True)
    dump_lines(out / "candidates.jsonl", candidates)
    start = time.monotonic()
    audit = []
    limit = asyncio.Semaphore(max(1, cfg.parallel_author_search))
    client = None
    allowed = RulesLoader().get("scholar_tiers")["verification"]["accepted_titles"]
    if cfg.openai_api_key and candidates:
        client = AsyncOpenAI(api_key=cfg.openai_api_key, base_url=cfg.openai_base_url.rstrip("/")+"/",
                             http_client=make_async_client(timeout=120), max_retries=0)

    async def one(c):
        async with limit:
            if ctx.cancel_check and ctx.cancel_check():
                return None
            cached = read_cached(c, cache)
            if cached:
                return cached
            direct = [m for m in c["matches"] if m["match_status"] == "verified"
                      and m["honor"] in allowed and m.get("source_url")]
            if direct:
                evidence = [dict(title=m["name"], snippet=m["honor"], url=m["source_url"]) for m in direct]
                decision = dict(verification_status="verified", identity_verified=True,
                                identity_evidence=evidence, identity_reason="已核实名录标识匹配",
                                honors=[dict(title=m["honor"], status="verified", reason="名录标识匹配",
                                             year=m.get("year"), evidence=[source])
                                        for m, source in zip(direct, evidence)])
            elif client:
                decision = await verify(c, client, cfg, audit)
            else:
                decision = dict(verification_status="search_failed", identity_reason="未配置模型", honors=[])
            profile = dict(c, **decision, cached=False, verified_at=datetime.now(timezone.utc).isoformat())
            if profile["verification_status"] == "verified":
                profile["category"] = scholar_category(profile)
                if profile["category"] == "权威荣誉学者":
                    profile["title"] = "、".join(h["title"] for h in profile["honors"] if h["status"] == "verified")
                save_cached(profile, cache)
            ctx.log(f"[学者核验] {c['name']} · {profile['verification_status']}")
            return profile

    try:
        profiles = [p for p in await asyncio.gather(*(one(c) for c in candidates)) if p]
    finally:
        if client:
            await client.close()
        dump_lines(out / "search_evidence.jsonl", audit)
    stats = save_results(out, candidates, profiles, audit, time.monotonic()-start)
    ctx.log(f"[学者核验] {stats}")
    return profiles, stats


def save_results(out, candidates, profiles, audit, elapsed):
    dump_lines(out / "search_evidence.jsonl", audit)
    dump_lines(out / "scholar_profiles.jsonl", profiles)
    counts = Counter(p["verification_status"] for p in profiles)
    verified = [p for p in profiles if p["verification_status"] == "verified"]
    tiers = [tier_of(" / ".join(h["title"] for h in p["honors"] if h["status"] == "verified")
                     or scholar_category(p)) for p in verified]
    stats = dict(candidates=len(candidates),
                 selection_reasons=dict(Counter(reason for c in candidates for reason in c["reasons"])), cached=sum(p["cached"] for p in profiles),
                 requests=len(audit), statuses=dict(counts), elapsed_seconds=round(elapsed,2),
                 verified_fraction=counts["verified"]/len(profiles) if profiles else 0,
                 diversity=diversity_verdict(tiers), categories=dict(Counter(map(scholar_category, verified))),
                 tokens=sum((r.get("usage") or {}).get("total_tokens",0) for r in audit))
    (out / "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf8")
    write_review(out, profiles, stats)
    return stats


def attach(rows, records, profiles):
    index = defaultdict(list)
    for p in profiles:
        for rid in p["relations"]:
            index[rid].append(p)
    for row, record in zip(rows, records, strict=True):
        rid = row["Citation_Relation_ID"]
        self_cite = record["self_citation"].get("is_self_citation")
        candidates = [] if self_cite else index[rid]
        scholars, pending = [], []
        for p in candidates:
            if p["verification_status"] == "pending":
                pending.append(p["name"])
            if p["verification_status"] != "verified":
                continue
            a = next((a for a in record["metadata"]["authors"] if a.get("name") and
                      author_key(a, rid, 0) == author_key(p, rid, 0) and
                      same_org(norm(a.get("affiliation")), norm(p["affiliation"]))), p)
            honors = [h for h in p["honors"] if h["status"] == "verified"]
            titles = " / ".join(h["title"] + (f" ({h['year']})" if h.get("year") else "") for h in honors)
            category = scholar_category(p)
            sources = [s for h in honors for s in h["evidence"]] or list(p.get("standing", {}).values())
            scholars.append(dict(name=p["name"], institution=a.get("affiliation") or "",
                                 country=a.get("country") or "", match_status="verified", key=p["key"],
                                 title=p.get("title") or titles,
                                 titles=titles or p.get("title") or category,
                                 tier=tier_of(titles or category), category=category,
                                 identity_reason=p["identity_reason"],
                                 identity_urls=list(dict.fromkeys(s["url"] for s in p["identity_evidence"])),
                                 source_urls=" / ".join(dict.fromkeys(s["url"] for s in sources))))
        row["Formated Renowned Scholar"] = scholars
        row["Renowned Scholar"] = "\n".join(f"{s['name']} ({s['titles']})" for s in scholars)
        row["Pending_Scholars"] = pending
        row["scholar_search_status"] = ("self_citation" if self_cite else "verified" if scholars else
                                        "pending" if pending else "search_failed" if any(
            p["verification_status"]=="search_failed" for p in candidates) else
            "not_found" if candidates else "not_searched")


async def run_assessment(records, output, descriptions, ctx, cache):
    if descriptions:
        rows = [json.loads(line) for line in Path(descriptions).read_text(encoding="utf8").splitlines() if line.strip()]
    else:
        ctx.log("未启用引用分析，非自引论文按学者初筛规则调查")
        rows = base_rows(records)
    candidates = select(records, rows, bool(descriptions))
    ctx.log(f"[学者初筛] {len(candidates)} 个候选，按作者核验")
    profiles, stats = await investigate(candidates, ctx, output.parent / "phase4", cache)
    if ctx.cancel_check and ctx.cancel_check():
        return dict(cancelled=True, total=0, relation_ids=[], output_file=str(output))
    attach(rows, records, profiles)
    dump_lines(output, ({str(i): row} for i,row in enumerate(rows, 1)))
    if descriptions:
        dump_lines(descriptions, rows)
    return dict(output_file=str(output), total=len(rows), relation_ids=[r["Citation_Relation_ID"] for r in rows],
                scholars_found=stats["statuses"].get("verified",0), candidates_searched=len(candidates),
                cancelled=bool(ctx.cancel_check and ctx.cancel_check()), verification=stats)
