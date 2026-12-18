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
from . import scholar_tiers
from .academic_registry import AcademicRegistry, bare, norm
from .pipeline_adapter import PipelineAdapter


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


def select(records, rows, enabled, registry=None):
    registry = registry or AcademicRegistry()
    threshold = RulesLoader().get("scholar_tiers")["pre_filter"]["h_index_threshold"]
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
            direct = any(m["match_method"] in ("name", "orcid", "openalex_id", "s2_id") for m in matches)
            h = max(int(t[0].get("h_index") or 0) for t in group)
            reasons = []
            if direct and level:
                reasons.append("名录直接匹配")
            if level >= 2 and h >= threshold:
                reasons.append(f"h-index ≥ {threshold}")
            if not reasons:
                continue
            candidate = {k: a.get(k) for k in ("name", "affiliation", "openalex_id", "s2_id", "orcid", "country")}
            candidate["affiliations"] = list(dict.fromkeys(
                str(t[0].get("affiliation") or "").strip() for t in group
                if str(t[0].get("affiliation") or "").strip()))
            fingerprint = json.dumps([key, norm(a.get("affiliation")), bare(a.get("orcid"))], ensure_ascii=False)
            candidate.update(key=hashlib.sha256(fingerprint.encode()).hexdigest(), h_index=h,
                             paper=row["Paper_Title"], priority=level, matches=matches, reasons=reasons,
                             relations=list(dict.fromkeys(t[1]["Citation_Relation_ID"] for t in group)))
            selected.append(candidate)
    return sorted(selected, key=lambda c: (-c["priority"], -c["h_index"], c["name"]))


def _reputed_affiliation(author):
    country = norm(author.get("country"))
    if country in {"cn", "china", "prchina", "peoples republic of china", "中国"}:
        return True
    return scholar_tiers.is_reputed_institution(author.get("affiliation") or "")


def select_expansion(records, rows, exclude_keys, enabled, limit=12, min_h=20):
    """扩展候选池：未被调查、非弱影响、h-index 达标，且来自中国机构或顶级机构。
    """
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
    extra = []
    seen_keys = set()
    for key, entries in groups.items():
        for group in compatible_groups(entries):
            a, row, level = max(group, key=lambda t: (t[2], bool(t[0].get("orcid")),
                                                      bool(t[0].get("affiliation"))))
            if level < 2:
                continue
            h = max(int(t[0].get("h_index") or 0) for t in group)
            if h < min_h or not _reputed_affiliation(a):
                continue
            fingerprint = json.dumps([key, norm(a.get("affiliation")), bare(a.get("orcid"))], ensure_ascii=False)
            candidate_key = hashlib.sha256(fingerprint.encode()).hexdigest()
            if candidate_key in exclude_keys or candidate_key in seen_keys:
                continue
            seen_keys.add(candidate_key)
            candidate = {k: a.get(k) for k in ("name", "affiliation", "openalex_id", "s2_id", "orcid", "country")}
            candidate["affiliations"] = list(dict.fromkeys(
                str(t[0].get("affiliation") or "").strip() for t in group
                if str(t[0].get("affiliation") or "").strip()))
            candidate.update(key=candidate_key, h_index=h, paper=row["Paper_Title"], priority=level,
                             matches=[], reasons=["结构补查候选"],
                             relations=list(dict.fromkeys(t[1]["Citation_Relation_ID"] for t in group)))
            extra.append(candidate)
    # 结构补查优先高校/科研院所作者：院士、国家级人才、大学领导层主要出现在学术机构。
    extra.sort(key=lambda c: (0 if scholar_tiers.institution_kind(c.get("affiliation")) == "academic" else 1,
                              -c["h_index"], c["name"]))
    return extra[:limit]


def _extract_citing_works(data):
    """兼容缓存中的施引作品结构：page dict / paper_dict / 单条作品列表。"""
    works = []
    if isinstance(data, dict):
        if isinstance(data.get("paper_dict"), dict):
            works.extend(data["paper_dict"].values())
        elif data.get("metadata") or data.get("paper_title") or data.get("title"):
            works.append(data)
        else:
            for value in data.values():
                works.extend(_extract_citing_works(value))
    elif isinstance(data, list):
        for value in data:
            works.extend(_extract_citing_works(value))
    return works


def _citing_work_authors(directory):
    """从已抓取的施引作品缓存里读取第一/末位作者；用于扩大结构补查候选池。"""
    authors = {}
    for path in sorted(Path(directory).glob("paper*_citing.jsonl")):
        try:
            text = path.read_text(encoding="utf8")
        except OSError:
            continue
        try:
            payload = json.loads(text)
            records = _extract_citing_works(payload)
        except ValueError:
            records = []
            for line in text.splitlines():
                if line.strip():
                    try:
                        records.extend(_extract_citing_works(json.loads(line)))
                    except ValueError:
                        continue
        for work in records:
            if not isinstance(work, dict):
                continue
            meta = work.get("metadata") or work
            title = meta.get("title") or work.get("paper_title") or ""
            entries = meta.get("authors") or []
            for index, author in enumerate(entries):
                if not isinstance(author, dict) or not (author.get("name") or "").strip():
                    continue
                oid = bare(author.get("openalex_id"))
                if not oid:
                    continue
                position = author.get("author_position") or (
                    "first" if index == 0 else "last" if index == len(entries) - 1 else "middle")
                if position not in ("first", "last"):
                    continue
                affiliation = (author.get("affiliation") or "").strip()
                institutions = author.get("institutions") or []
                if not affiliation and institutions:
                    affiliation = (institutions[0] or {}).get("display_name") or ""
                record = authors.setdefault(oid, {
                    "name": author["name"].strip(), "openalex_id": author.get("openalex_id"),
                    "orcid": author.get("orcid"), "affiliation": "", "country": author.get("country") or "",
                    "paper": title, "works": 0,
                })
                record["works"] += 1
                if affiliation and not record["affiliation"]:
                    record["affiliation"] = affiliation
                if not record.get("orcid") and author.get("orcid"):
                    record["orcid"] = author.get("orcid")
                if not record.get("paper") and title:
                    record["paper"] = title
    return authors


async def select_citing_works_expansion(directory, exclude_ids=(), exclude_names=(), limit=12,
                                        min_h=20, api_key=None, client=None):
    """结构补查的扩展来源：已抓取施引作品的第一/末位作者，按 OpenAlex h-index 过滤。

    仅在已精读关系的候选池补不出人时兜底，避免「只精读了几篇 → 候选池只剩 Fellow」。
    """
    directory = Path(directory)
    authors = _citing_work_authors(directory)
    if not authors:
        return []
    excluded_ids = {str(x).strip().casefold() for x in exclude_ids if str(x or "").strip()}
    excluded_names = {str(x).strip() for x in exclude_names if str(x or "").strip()}
    pending = []
    for oid, info in authors.items():
        if oid in excluded_ids or bare(info.get("orcid")) in excluded_ids:
            continue
        if identity_name(info["name"]) in excluded_names:
            continue
        pending.append(info)
    if not pending:
        return []
    created = None
    if client is None:
        from .openalex_client import OpenAlexClient
        created = client = OpenAlexClient(api_key=api_key)
    try:
        metas = await client.get_authors_by_ids([info["openalex_id"] for info in pending])
    finally:
        if created is not None:
            await created.close()
    by_id = {bare(m.get("openalex_id")): m for m in metas}
    extra = []
    for info in pending:
        meta = by_id.get(bare(info.get("openalex_id")))
        if not meta:
            continue
        h = int(meta.get("h_index") or 0)
        if h < min_h:
            continue
        affiliation = (info.get("affiliation") or meta.get("affiliation") or "").strip()
        country = (info.get("country") or meta.get("country") or "").strip()
        if not affiliation or not _reputed_affiliation({"country": country, "affiliation": affiliation}):
            continue
        orcid = meta.get("orcid") or info.get("orcid")
        if bare(orcid) in excluded_ids:
            continue
        name = info["name"]
        author_id = meta.get("openalex_id") or info.get("openalex_id")
        author_key_value = "openalex_id:" + bare(author_id) + ":" + identity_name(name)
        fingerprint = json.dumps([author_key_value, norm(affiliation), bare(orcid)], ensure_ascii=False)
        candidate = {
            "name": name, "affiliation": affiliation, "affiliations": [affiliation],
            "openalex_id": author_id, "s2_id": None, "orcid": orcid, "country": country,
            "key": hashlib.sha256(fingerprint.encode()).hexdigest(),
            "h_index": h, "paper": info.get("paper") or "",
            "priority": 2, "matches": [], "reasons": ["结构补查候选 · 施引作品作者"],
            "relations": [], "source": "citing_works",
        }
        extra.append(candidate)
    extra.sort(key=lambda c: (0 if scholar_tiers.institution_kind(c.get("affiliation")) == "academic" else 1,
                              0 if norm(c.get("country")) in {"cn", "hk", "mo", "tw"} else 1,
                              -c["h_index"], c["name"]))
    return extra[:limit]


def _identity_of(candidate):
    return (bare(candidate.get("openalex_id")) or bare(candidate.get("orcid"))
            or identity_name(candidate.get("name") or ""))


def merge_expansion_candidates(*pools, limit=12):
    """按身份去重合并多个扩展候选池（先出现的优先），并截断到 limit。"""
    merged, seen = [], set()
    for pool in pools:
        for candidate in pool or []:
            ident = _identity_of(candidate)
            if not ident or ident in seen:
                continue
            seen.add(ident)
            merged.append(candidate)
            if len(merged) >= limit:
                return merged
    return merged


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
        if (result["verification_status"] == "verified" and result["key"] == c["key"]
                and result.get("rules_fingerprint") == scholar_tiers.rules_fingerprint()
                and result["identity_verified"] and result["identity_evidence"]
                and any(h["status"] == "verified" and h["evidence"] for h in result["honors"])):
            return {**result, **c, "cached": True}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_cached(profile, directory):
    directory.mkdir(parents=True, exist_ok=True)
    payload = {**profile, "rules_fingerprint": scholar_tiers.rules_fingerprint()}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=directory, delete=False) as f:
        json.dump(payload, f, ensure_ascii=False)
    Path(f.name).replace(directory / (profile["key"] + ".json"))


def write_review(out, profiles, stats):
    lines = ["# 学者调查核验", "", f"候选 {len(profiles)} · 缓存 {stats['cached']} · 联网请求 {stats['requests']}",
             "", "仅身份和荣誉均获确认的作者进入正式名单。论文署名不代表个人评价。", ""]
    diversity = stats.get("diversity") or {}
    if diversity.get("total"):
        tiers = "、".join(f"{k} {v}" for k, v in (stats.get("tiers") or {}).items())
        lines += [f"层级结构：{tiers} · {diversity.get('verdict')}（最高层 {diversity.get('dominant')} "
                  f"{diversity.get('dominant_share', 0):.0%}）", ""]
    if stats.get("honor_tiers"):
        honor_line = "、".join(f"{k} {v}" for k, v in stats["honor_tiers"].items())
        lines += [f"荣誉层级覆盖（含同一人多头衔）：{honor_line}", ""]
    expansion = stats.get("diversity_expansion") or {}
    if expansion.get("triggered"):
        lines += [f"结构补查：新增候选 {expansion.get('added_candidates', 0)} 位，"
                  f"新增已核验 {expansion.get('added_verified', 0)} 位，"
                  f"补充层级 {'、'.join(expansion.get('tiers_added') or []) or '无'}", ""]
    for p in profiles:
        lines += [f"## {p['name']} · {p['verification_status']}", "",
                  f"{p['paper']} · {p.get('affiliation') or '机构未知'}", "",
                  "、".join(p["reasons"]), "", p["identity_reason"], ""]
        for s in p.get("identity_evidence", []):
            lines.append(f"- [身份来源]({s['url']}) {s['title']}")
        for h in p["honors"]:
            tier = h.get("tier") or scholar_tiers.tier_of(h.get("title"))
            lines.append(f"- {h['title']} {h.get('year') or ''} · {h['status']} · {tier or ''} · {h['reason']}")
            for s in h["evidence"]:
                lines.append(f"  - [荣誉来源]({s['url']}) {s['title']}")
        lines.append("")
    (out / "verification_review.md").write_text("\n".join(lines), encoding="utf8")


async def _run_wave(candidates, ctx, cache, focus=None):
    """核验一批候选：缓存优先，未命中才联网。返回 (profiles, audit, elapsed)。"""
    from openai import AsyncOpenAI
    from .http_utils import make_async_client
    from .scholar_verification import verify

    cfg = ctx.config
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
                cached["honors"] = scholar_tiers.enrich_honors(cached.get("honors"))
                return cached
            direct = [m for m in c["matches"] if m["match_status"] == "verified"
                      and m["honor"] in allowed and m.get("source_url")]
            if direct:
                evidence = [dict(title=m["name"], snippet=m["honor"], url=m["source_url"]) for m in direct]
                decision = dict(verification_status="verified", identity_verified=True,
                                identity_evidence=evidence, identity_reason="已核实名录标识匹配",
                                honors=[dict(title=m["honor"], tier=scholar_tiers.tier_of(m["honor"]),
                                             status="verified", reason="名录标识匹配",
                                             year=m.get("year"), evidence=[source])
                                        for m, source in zip(direct, evidence)])
            elif client:
                decision = await verify(c, client, cfg, audit, focus=focus)
            else:
                decision = dict(verification_status="search_failed", identity_reason="未配置模型", honors=[])
            profile = dict(c, **decision, cached=False, verified_at=datetime.now(timezone.utc).isoformat())
            if profile["verification_status"] == "verified":
                save_cached(profile, cache)
            ctx.log(f"[学者核验] {c['name']} · {profile['verification_status']}")
            return profile

    try:
        profiles = [p for p in await asyncio.gather(*(one(c) for c in candidates)) if p]
    finally:
        if client:
            await client.close()
    return profiles, audit, time.monotonic() - start


def audit_profiles(profiles):
    """回扫：verified 学者必须至少有一条带证据、层级可判定的已核验荣誉，否则降级 pending。"""
    checked = downgraded = 0
    for p in profiles:
        if p["verification_status"] != "verified":
            continue
        checked += 1
        ok = any(h.get("status") == "verified" and h.get("evidence")
                 and (h.get("tier") or scholar_tiers.tier_of(h.get("title")))
                 for h in p.get("honors") or [])
        if not ok:
            p["verification_status"] = "pending"
            p["identity_reason"] = "审计未通过：缺少可核对的荣誉证据，降级待核验。"
            downgraded += 1
    return {"checked": checked, "downgraded": downgraded}


def summarize(candidates, profiles, audit, elapsed):
    counts = Counter(p["verification_status"] for p in profiles)
    verified = [p for p in profiles if p["verification_status"] == "verified"]
    report = scholar_tiers.diversity([scholar_tiers.profile_tier(p) for p in verified],
                                     scholar_tiers.diversity_rules()["dominance_threshold"])
    honor_tier_list = []
    for p in verified:
        for h in p.get("honors") or []:
            if h.get("status") != "verified":
                continue
            tier = h.get("tier") or scholar_tiers.tier_of(h.get("title"))
            if tier:
                honor_tier_list.append(tier)
    return dict(candidates=len(candidates),
                selection_reasons=dict(Counter(reason for c in candidates for reason in c["reasons"])),
                cached=sum(p["cached"] for p in profiles),
                requests=len(audit), statuses=dict(counts), elapsed_seconds=round(elapsed, 2),
                verified_fraction=counts["verified"] / len(profiles) if profiles else 0,
                tokens=sum((r.get("usage") or {}).get("total_tokens", 0) for r in audit),
                tiers=report["counts"], honor_tiers=scholar_tiers.counts(honor_tier_list),
                diversity=report)


def _write_outputs(out, candidates, profiles, audit, elapsed, expansion=None):
    audit_stats = audit_profiles(profiles)
    dump_lines(out / "candidates.jsonl", candidates)
    dump_lines(out / "search_evidence.jsonl", audit)
    dump_lines(out / "scholar_profiles.jsonl", profiles)
    stats = summarize(candidates, profiles, audit, elapsed)
    stats["audit"] = audit_stats
    if expansion is not None:
        stats["diversity_expansion"] = expansion
    (out / "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf8")
    write_review(out, profiles, stats)
    return stats


def save_results(out, candidates, profiles, audit, elapsed, expansion=None):
    """Compatibility wrapper kept for callers that persist an existing wave."""
    return _write_outputs(out, candidates, profiles, audit, elapsed, expansion)


async def investigate(candidates, ctx, out, cache, focus=None):
    out.mkdir(parents=True, exist_ok=True)
    profiles, audit, elapsed = await _run_wave(candidates, ctx, cache, focus=focus)
    stats = _write_outputs(out, candidates, profiles, audit, elapsed)
    ctx.log(f"[学者核验] {stats}")
    return profiles, stats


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
            scholars.append(dict(name=p["name"], institution=a.get("affiliation") or "",
                                 country=a.get("country") or "", match_status="verified", key=p["key"],
                                 titles=titles, tier=scholar_tiers.classify_titles([h["title"] for h in honors]),
                                 identity_reason=p["identity_reason"],
                                 identity_urls=list(dict.fromkeys(s["url"] for s in p["identity_evidence"])),
                                 source_urls=" / ".join(dict.fromkeys(s["url"] for h in honors for s in h["evidence"]))))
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
    enabled = bool(descriptions)
    out = output.parent / "phase4"
    out.mkdir(parents=True, exist_ok=True)
    candidates = select(records, rows, enabled)
    ctx.log(f"[学者初筛] {len(candidates)} 个候选，按作者核验")
    profiles, audit, elapsed = await _run_wave(candidates, ctx, cache)

    # 结构多样性：首轮已核验层级集中在单一一层 / 被一层垄断时，对扩展候选池做一轮定向补查。
    rules = scholar_tiers.diversity_rules()
    report = scholar_tiers.diversity(
        [scholar_tiers.profile_tier(p) for p in profiles if p["verification_status"] == "verified"],
        rules["dominance_threshold"])
    expansion = {"triggered": False, "added_candidates": 0, "added_verified": 0, "tiers_added": []}
    if rules.get("enabled", True) and report["verdict"] in ("single_tier", "dominated", "insufficient"):
        limit = int(rules["max_extra_candidates"])
        extra = select_expansion(records, rows, {c["key"] for c in candidates}, enabled,
                                 limit=limit, min_h=int(rules["min_h_index"]))
        exclude_ids, exclude_names = set(), set()
        for person in [*candidates, *profiles]:
            for field in ("openalex_id", "orcid"):
                if person.get(field):
                    exclude_ids.add(bare(person[field]))
            if person.get("name"):
                exclude_names.add(identity_name(person["name"]))
        selection = output.parent / "selected_publications.json"
        if selection.is_file():
            try:
                data = json.loads(selection.read_text(encoding="utf8"))
                for work in data.get("selected_publications") or []:
                    for author in work.get("authors") or []:
                        if author.get("name"):
                            exclude_names.add(identity_name(author["name"]))
                        for field in ("openalex_id", "orcid"):
                            if author.get(field):
                                exclude_ids.add(bare(author[field]))
            except (OSError, ValueError, TypeError):
                pass
        source_note = "已精读关系"
        try:
            broad = await select_citing_works_expansion(
                output.parent, exclude_ids=exclude_ids, exclude_names=exclude_names,
                limit=limit, min_h=int(rules["min_h_index"]),
                api_key=getattr(getattr(ctx, "config", None), "openalex_api_key", None))
        except Exception as error:
            ctx.log(f"[学者核验] 施引作品候选扩展失败：{error}")
            broad = []
        if broad:
            extra = merge_expansion_candidates(broad, extra, limit=limit)
            source_note = "已抓取施引作品作者与已精读关系"
        if extra:
            before = set(report["counts"])
            ctx.log(f"[学者核验] 首轮层级结构 {report['verdict']}（最高层 {report['dominant']} "
                    f"{report['dominant_share']:.0%}），从{source_note}定向补查 {len(extra)} 位作者")
            more, audit_more, elapsed_more = await _run_wave(extra, ctx, cache,
                                                             focus=scholar_tiers.focus_hint(report))
            profiles += more
            audit += audit_more
            elapsed += elapsed_more
            candidates = candidates + extra
            after = {scholar_tiers.profile_tier(p) for p in profiles
                     if p["verification_status"] == "verified"}
            expansion.update(triggered=True, added_candidates=len(extra),
                             added_verified=sum(p["verification_status"] == "verified" for p in more),
                             tiers_added=sorted(after - before))
    stats = _write_outputs(out, candidates, profiles, audit, elapsed, expansion)
    ctx.log(f"[学者核验] {stats}")
    if ctx.cancel_check and ctx.cancel_check():
        return dict(cancelled=True, total=0, relation_ids=[], output_file=str(output))
    attach(rows, records, profiles)
    dump_lines(output, ({str(i): row} for i,row in enumerate(rows, 1)))
    if descriptions:
        dump_lines(descriptions, rows)
    return dict(output_file=str(output), total=len(rows), relation_ids=[r["Citation_Relation_ID"] for r in rows],
                scholars_found=stats["statuses"].get("verified",0), candidates_searched=len(candidates),
                cancelled=bool(ctx.cancel_check and ctx.cancel_check()), verification=stats)
