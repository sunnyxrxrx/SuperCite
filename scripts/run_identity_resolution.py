"""TASK 1：学者身份消歧、职位/荣誉核验与影响力分级。

用法::

    python scripts/run_identity_resolution.py \
        --author-id A5043098653 \
        --name "Kai Yu" --name-zh "俞凯" \
        --orcid 0000-0002-7102-9826 \
        --homepage https://x-lance.sjtu.edu.cn/~kaiyu/ \
        --affiliation "Shanghai Jiao Tong University" \
        --affiliation "University of Cambridge" \
        --direction "speech recognition" --direction "speech synthesis" \
        --direction "spoken dialogue" --direction "natural language processing" \
        --out "D:/Area_Gurking/work_file/CitationClaw分析/output/identity"

只新增文件，不修改 ``citationclaw.core`` 与 ``citationclaw.skills``。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from citationclaw.enhance import identity as identity_lib
from citationclaw.enhance.identity import (
    IdentityRecord, TargetProfile, build_identity_payload, classify_tier, detect_position_conflicts,
    evaluate_pair, extract_positions, positions_from_orcid, resolve_identities, write_csv, write_json,
)
from citationclaw.enhance.net import FetchError, HttpCache, resolve_secret
from citationclaw.enhance.reports import render_identity_report
from citationclaw.enhance.sources import HomepageSource, OpenAlexSource, OrcidSource, SemanticScholarSource


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--author-id", required=True, help="OpenAlex 作者 ID，例如 A5043098653")
    parser.add_argument("--name", required=True, help="拉丁文姓名，例如 Kai Yu")
    parser.add_argument("--name-zh", default="", help="中文姓名，例如 俞凯")
    parser.add_argument("--orcid", default="", help="ORCID，例如 0000-0002-7102-9826")
    parser.add_argument("--homepage", default="", help="个人主页 URL")
    parser.add_argument("--affiliation", action="append", default=[], help="可核验的所属机构，可重复")
    parser.add_argument("--direction", action="append", default=[], help="研究方向关键词，可重复")
    parser.add_argument("--extra-source", action="append", default=[], help="额外权威页面（机构页/实验室页），可重复")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--cache", default="", help="HTTP 缓存目录，默认 <out>/cache")
    parser.add_argument("--api-file", default=str(ROOT / "api"), help="含 OPENALEX_API_KEY 的 api 文件")
    parser.add_argument("--max-candidates", type=int, default=40, help="同名候选检索上限")
    parser.add_argument("--skip-s2", action="store_true", help="跳过 Semantic Scholar（默认容错，失败自动降级）")
    return parser.parse_args()


def canonical_homepage(url: str) -> str:
    if not url:
        return ""
    url = re.sub(r"/index(?:_zh|_cn|_en)?\.html?$", "/", url.strip())
    return url.rstrip("/")


def build_target(args: argparse.Namespace) -> TargetProfile:
    names = [args.name]
    if args.name_zh:
        names.append(args.name_zh)
    return TargetProfile(
        canonical_name=args.name,
        name_variants=[n for n in names if n != args.name],
        orcid=args.orcid,
        openalex_id=args.author_id,
        homepage=canonical_homepage(args.homepage),
        affiliations=args.affiliation,
        research_directions=args.direction,
    )


def collect_records(args, target, openalex, orcid_source, homepage_source, s2, cache, log):
    records: list[IdentityRecord] = []
    source_status: list[dict] = []

    # 1) 目标作者的 OpenAlex 权威记录
    author = None
    try:
        author = openalex.get_author(args.author_id)
        records.append(IdentityRecord(
            record_id=f"openalex:{author['openalex_id']}",
            source="openalex",
            display_name=author["display_name"],
            source_id=author["openalex_id"],
            source_url=f"https://openalex.org/{author['openalex_id']}",
            aliases=author["aliases"],
            orcid=author["orcid"],
            openalex_id=author["openalex_id"],
            institutions=[a["institution"] for a in author["affiliations"]]
                         + [i for i in author["last_known_institutions"] if i],
            institution_years={a["institution"]: a["years"] for a in author["affiliations"]},
            topics=[f"{t['name']} ({t['subfield']})" if t.get("subfield") else t["name"] for t in author["topics"]],
            works_count=author["works_count"],
            cited_by_count=author["cited_by_count"],
            h_index=author["h_index"],
            raw=author,
        ))
        source_status.append({"source": "openalex.author", "ok": True,
                              "detail": f"{author['display_name']} / {author['works_count']} works"})
    except FetchError as error:
        source_status.append({"source": "openalex.author", "ok": False, "detail": str(error)})
        log(f"[warn] OpenAlex 作者记录获取失败：{error}")

    # 2) 目标作者的作品署名（直接来自 OpenAlex，用于中英文别名与共同作者证据）
    works: list[dict] = []
    try:
        works = openalex.iter_author_works(args.author_id, per_page=200, max_works=400)
        source_status.append({"source": "openalex.works", "ok": True, "detail": f"{len(works)} works"})
    except FetchError as error:
        source_status.append({"source": "openalex.works", "ok": False, "detail": str(error)})
        log(f"[warn] OpenAlex 作品列表获取失败：{error}")

    signature_maps: dict[str, dict] = {}
    coauthor_counter: dict[str, int] = {}
    for work in works:
        for author_entry in work.get("authors", []):
            if author_entry.get("openalex_id") == args.author_id.upper():
                raw_name = author_entry.get("raw_name") or author_entry.get("name") or ""
                if not raw_name:
                    continue
                bucket = signature_maps.setdefault(raw_name, {
                    "papers": 0, "institutions": set(), "topics": set(), "coauthors": set(),
                    "examples": [],
                })
                bucket["papers"] += 1
                bucket["institutions"].update(author_entry.get("institutions") or [])
                if work.get("topic", {}).get("name"):
                    bucket["topics"].add(work["topic"]["name"])
                for other in work.get("authors", []):
                    if other.get("openalex_id") != args.author_id.upper() and other.get("name"):
                        bucket["coauthors"].add(other["name"])
                        coauthor_counter[other["name"]] = coauthor_counter.get(other["name"], 0) + 1
                if len(bucket["examples"]) < 3:
                    bucket["examples"].append({"title": work.get("title"), "year": work.get("year"),
                                               "openalex_id": work.get("openalex_id")})

    for raw_name, bucket in sorted(signature_maps.items(), key=lambda kv: -kv[1]["papers"]):
        records.append(IdentityRecord(
            record_id=f"signature:{args.author_id}:{identity_lib.normalize_text(raw_name)}",
            source="paper_signature",
            display_name=raw_name,
            source_id=args.author_id,
            source_url=f"https://openalex.org/{args.author_id}",
            aliases=[],
            orcid=args.orcid,
            openalex_id=args.author_id.upper(),
            institutions=sorted(bucket["institutions"]),
            topics=sorted(bucket["topics"])[:10],
            coauthors=sorted(bucket["coauthors"])[:40],
            works_count=bucket["papers"],
            language="han" if identity_lib.is_han(raw_name) else "en",
            raw={"papers": bucket["papers"], "examples": bucket["examples"],
                 "signature_evidence": (
                     f"{bucket['papers']} 篇论文中该署名对应的 OpenAlex 作者 ID = {args.author_id}"
                 )},
        ))
        log(f"[signature] {raw_name!r}: {bucket['papers']} 篇")

    target_coauthors = [name for name, _ in sorted(coauthor_counter.items(), key=lambda kv: -kv[1])[:25]]
    if target_coauthors:
        target.known_coauthors = target_coauthors
        log(f"[coauthor] 目标学者高频共同作者 {len(target_coauthors)} 人（示例：{', '.join(target_coauthors[:5])}）")

    # 3) 同名候选（OpenAlex）
    names_to_search = [args.name] + ([args.name_zh] if args.name_zh else [])
    candidate_count = 0
    for name in names_to_search:
        try:
            candidates = openalex.search_authors(name, per_page=min(args.max_candidates, 50))
            source_status.append({"source": f"openalex.search:{name}", "ok": True,
                                  "detail": f"{len(candidates)} candidates"})
        except FetchError as error:
            source_status.append({"source": f"openalex.search:{name}", "ok": False, "detail": str(error)})
            log(f"[warn] 同名候选检索失败（{name}）：{error}")
            continue
        for item in candidates:
            if item["openalex_id"] == args.author_id.upper():
                continue
            if any(r.record_id == f"openalex:{item['openalex_id']}" for r in records):
                continue
            candidate_count += 1
            records.append(IdentityRecord(
                record_id=f"openalex:{item['openalex_id']}",
                source="openalex",
                display_name=item["display_name"],
                source_id=item["openalex_id"],
                source_url=f"https://openalex.org/{item['openalex_id']}",
                aliases=item["aliases"],
                orcid=item["orcid"],
                openalex_id=item["openalex_id"],
                institutions=[a["institution"] for a in item["affiliations"]]
                             + [i for i in item["last_known_institutions"] if i],
                institution_years={a["institution"]: a["years"] for a in item["affiliations"]},
                topics=[f"{t['name']} ({t['subfield']})" if t.get("subfield") else t["name"] for t in item["topics"]],
                works_count=item["works_count"],
                cited_by_count=item["cited_by_count"],
                h_index=item["h_index"],
                raw=item,
            ))
    log(f"[candidates] 同名候选 {candidate_count} 条（已排除目标 OpenAlex ID 本身）")

    # 4) ORCID
    employments: list = []
    if args.orcid:
        try:
            employments = orcid_source.employments(args.orcid)
            person = orcid_source.person(args.orcid)
            other_names = [str(name) for name in (person.get("other_names") or []) if name]
            records.append(IdentityRecord(
                record_id=f"orcid:{args.orcid.upper()}",
                source="orcid",
                display_name=" ".join(n for n in [person.get("given"), person.get("family")] if n) or args.name,
                source_id=args.orcid.upper(),
                source_url=f"https://orcid.org/{args.orcid.upper()}",
                aliases=other_names,
                orcid=args.orcid.upper(),
                institutions=[e.organization for e in employments if e.organization],
                institution_years={e.organization: [e.start_year] for e in employments if e.start_year},
                topics=[d for d in args.direction],
                language="en",
                raw={"employments": [e.__dict__ for e in employments]},
            ))
            source_status.append({"source": "orcid", "ok": True, "detail": f"{len(employments)} employments"})
        except FetchError as error:
            source_status.append({"source": "orcid", "ok": False, "detail": str(error)})
            log(f"[warn] ORCID 获取失败：{error}")

    # 5) 个人主页（英文 + 中文版本）
    homepage_texts: list[tuple[str, str, str]] = []
    if args.homepage:
        base = canonical_homepage(args.homepage)
        zh_url = base + "/index_zh.html"
        for url, language in ((base + "/", "en"), (zh_url, "zh")):
            snapshot = homepage_source.fetch(url)
            if snapshot.text:
                declared = args.name if language == "en" else (args.name_zh or args.name)
                aliases = [a for a in [args.name_zh, args.name] if a and a != declared]
                records.append(IdentityRecord(
                    record_id=f"homepage:{language}",
                    source="homepage",
                    display_name=declared,
                    source_id=url,
                    source_url=url,
                    aliases=aliases,
                    orcid=args.orcid.upper(),
                    openalex_id=args.author_id.upper(),
                    homepage=base,
                    institutions=args.affiliation,
                    topics=args.direction,
                    language=language,
                    raw={"length": len(snapshot.text)},
                ))
                homepage_texts.append((url, language, snapshot.text))
                source_status.append({"source": f"homepage.{language}", "ok": True, "detail": f"{len(snapshot.text)} chars"})
            else:
                source_status.append({"source": f"homepage.{language}", "ok": False,
                                      "detail": snapshot.error or f"HTTP {snapshot.status}"})
                log(f"[warn] 主页抓取失败（{url}）：{snapshot.error or snapshot.status}")

    extra_texts: list[tuple[str, str]] = []
    for url in args.extra_source:
        snapshot = homepage_source.fetch(url)
        if snapshot.text:
            extra_texts.append((url, snapshot.text))
            source_status.append({"source": f"page:{url}", "ok": True, "detail": f"{len(snapshot.text)} chars"})
        else:
            source_status.append({"source": f"page:{url}", "ok": False, "detail": snapshot.error or f"HTTP {snapshot.status}"})

    # 6) Semantic Scholar（可选，失败降级）
    if not args.skip_s2:
        try:
            candidates = s2.search_authors(args.name, limit=10)
            for item in candidates:
                records.append(IdentityRecord(
                    record_id=f"s2:{item['s2_id']}",
                    source="semantic_scholar",
                    display_name=item["display_name"],
                    source_id=item["s2_id"],
                    source_url=f"https://www.semanticscholar.org/author/{item['s2_id']}" if item["s2_id"] else "",
                    aliases=[],
                    orcid=item["orcid"],
                    s2_id=item["s2_id"],
                    homepage=canonical_homepage(item["homepage"]) if item["homepage"] else "",
                    institutions=item["affiliations"],
                    topics=[],
                    works_count=item["works_count"],
                    cited_by_count=item["cited_by_count"],
                    h_index=item["h_index"],
                    raw=item,
                ))
            source_status.append({"source": "semantic_scholar", "ok": True, "detail": f"{len(candidates)} candidates"})
        except FetchError as error:
            source_status.append({"source": "semantic_scholar", "ok": False, "detail": str(error)})
            log(f"[degrade] Semantic Scholar 不可用，跳过：{error}")

    return records, source_status, homepage_texts, extra_texts, employments


def enrich_ambiguous(records, target, openalex, log):
    """对"可能是同一人但证据不足"的候选补充共同作者证据。"""

    enriched = 0
    for record in records:
        if record.source != "openalex" or record.coauthors or not record.openalex_id:
            continue
        edge = evaluate_pair(record, target)
        if edge.decision != "review":
            continue
        try:
            works = openalex.iter_author_works(record.openalex_id, per_page=30, max_works=30)
        except FetchError as error:
            log(f"[degrade] 候选 {record.openalex_id} 共同作者补充失败：{error}")
            continue
        coauthors: set[str] = set()
        institutions: set[str] = set(record.institutions)
        topics: set[str] = set(record.topics)
        for work in works:
            for author_entry in work.get("authors", []):
                if author_entry.get("openalex_id") == record.openalex_id:
                    institutions.update(author_entry.get("institutions") or [])
                else:
                    coauthors.add(author_entry.get("name") or "")
            if work.get("topic", {}).get("name"):
                topics.add(work["topic"]["name"])
        record.coauthors = sorted(c for c in coauthors if c)[:60]
        record.institutions = sorted(i for i in institutions if i)
        record.topics = sorted(t for t in topics if t)[:15]
        enriched += 1
    if enriched:
        log(f"[verify] 对 {enriched} 条模糊候选补充了共同作者与机构证据")


def main() -> int:
    args = parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / "run_identity.log"
    log_lines: list[str] = []

    def log(message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        print(line, flush=True)
        log_lines.append(line)
        log_path.write_text("\n".join(log_lines) + "\n", encoding="utf-8")

    cache = HttpCache(Path(args.cache) if args.cache else out / "cache")
    openalex = OpenAlexSource(
        api_key=resolve_secret("OPENALEX_API_KEY", args.api_file), mailto="", cache=cache,
    )
    orcid_source = OrcidSource(cache=cache)
    homepage_source = HomepageSource(cache=cache)
    s2 = SemanticScholarSource(cache=cache)

    target = build_target(args)
    log(f"目标学者：{target.canonical_name} / OpenAlex {target.openalex_id} / ORCID {target.orcid or '未提供'}")

    records, source_status, homepage_texts, extra_texts, employments = collect_records(
        args, target, openalex, orcid_source, homepage_source, s2, cache, log,
    )
    enrich_ambiguous(records, target, openalex, log)

    entities, edges, stats = resolve_identities(records, target)
    log(f"[resolve] 合并前人物记录 {stats['persons_before']} → 合并后实体 {stats['persons_after']}"
        f"（合并 {stats['merged_records']} 条记录，待复核 {stats['unconfirmed']} 条，"
        f"同名不同人 {stats['homonyms_rejected']} 条）")

    # 职位与荣誉
    default_institution = args.affiliation[0] if args.affiliation else ""
    positions: list[dict] = []
    position_stats: dict = {}
    for url, language, text in homepage_texts:
        positions.extend(extract_positions(
            text, url, source_type="homepage", language=language,
            default_institution=default_institution, stats=position_stats,
        ))
    for url, text in extra_texts:
        positions.extend(extract_positions(
            text, url, source_type="institution_page", language="zh", stats=position_stats,
        ))
    if employments:
        positions.extend(positions_from_orcid(
            employments, f"https://orcid.org/{args.orcid.upper()}",
        ))
    positions = _dedupe_positions(positions)
    conflicts = detect_position_conflicts(positions)

    tier_sources = [(url, text) for url, _, text in homepage_texts] + list(extra_texts)
    tier = classify_tier(tier_sources)
    log(f"[tier] 分级 {tier['tier']}（{tier['label']}），依据 {len(tier['evidence'])} 条")

    payload = build_identity_payload(target, entities, edges, stats, positions, conflicts, tier, source_status)
    payload["statistics"]["negated_candidates_suppressed"] = position_stats.get("negated_suppressed", 0)
    write_json(out / "scholar_identity.json", payload)

    alias_rows = []
    for entity in entities:
        if entity.status == "distinct":
            continue
        for alias in entity.aliases:
            alias_rows.append({
                "entity_id": entity.entity_id,
                "alias": alias["alias"],
                "script": alias["script"],
                "is_canonical": alias["alias"] == entity.canonical_name,
                "source": alias["source"],
                "source_url": alias.get("source_url") or "",
                "evidence": alias.get("evidence", ""),
                "confidence": alias.get("confidence", 0),
            })
    write_csv(out / "scholar_aliases.csv", alias_rows, identity_lib.ALIAS_COLUMNS)
    write_csv(out / "scholar_positions.csv", positions, identity_lib.POSITION_COLUMNS)

    report = render_identity_report(payload)
    (out / "identity_verification_report.md").write_text(report, encoding="utf-8")

    summary = {
        "statistics": payload["statistics"],
        "tier": {"tier": tier["tier"], "label": tier["label"]},
        "outputs": {
            "identity": str(out / "scholar_identity.json"),
            "aliases": str(out / "scholar_aliases.csv"),
            "positions": str(out / "scholar_positions.csv"),
            "report": str(out / "identity_verification_report.md"),
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


def _dedupe_positions(rows: list[dict]) -> list[dict]:
    """同一职位只保留证据最强的一条；status=unverified 的弱记录让位给有年份/时态证据的记录。"""

    grouped: dict[tuple, list[dict]] = {}
    for row in rows:
        key = (identity_lib.normalize_text(row["title"]),
               identity_lib.normalize_text(row["institution"]), row["category"])
        grouped.setdefault(key, []).append(row)
    merged: list[dict] = []
    for group in grouped.values():
        order = {"current": 2, "former": 2, "unverified": 0}
        best = max(group, key=lambda r: (order.get(r["status"], 1), r["confidence"], r.get("start_year") or 0))
        merged.append(best)
    # "Head of Laboratory" 这类泛化头衔，若同机构已存在更具体的同名头衔，则丢弃泛化记录
    specific = [row["title"] for row in merged if len(row["title"]) > 20]
    kept = []
    for row in merged:
        if row["title"] in {"Head of Laboratory", "Director of Institute"}:
            if any(row["title"].split(" of ")[0] in title and title != row["title"] for title in specific):
                continue
        kept.append(row)
    # 同标题 + 同机构的记录合并，优先保留有年份、非 unverified、置信度更高的那条
    best_by_title: dict[tuple, dict] = {}
    for row in kept:
        key = (identity_lib.normalize_text(row["title"]), row["category"],
               identity_lib.normalize_text(row["institution"]))
        existing = best_by_title.get(key)
        if existing is None:
            best_by_title[key] = row
            continue

        def rank(item):
            return (1 if item.get("start_year") else 0, 0 if item["status"] == "unverified" else 1, item["confidence"])

        if rank(row) > rank(existing):
            best_by_title[key] = row
    kept = list(best_by_title.values())

    # 同一句证据里因多条规则同时命中而产生的近重复：保留更具体（标题更长）的一条。
    # 例："Board Member" 与 "Council Member" 同指一个 2024-2025 理事职位；
    #     "Editor" 因 IEEE/ACM 与 ACM 两种机构写法各留一条。
    def _squash(rows: list[dict], key_fn) -> list[dict]:
        best: dict[tuple, dict] = {}
        for row in rows:
            key = key_fn(row)
            existing = best.get(key)
            if existing is None:
                best[key] = row
                continue
            better = max((existing, row), key=lambda r: (len(r["title"]), r["confidence"],
                                                        1 if r["status"] != "unverified" else 0))
            best[key] = better
        return list(best.values())

    kept = _squash(
        kept,
        lambda r: (identity_lib.normalize_text(r.get("evidence_quote", ""))[:120], r["category"],
                   identity_lib.normalize_text(r["title"])),
    )

    # 学术组织任职的"同一职位多种叫法"：同一年份区间、机构相同（或一个是另一个的子集，
    # 如 IEEE/ACM 与 ACM）时只保留更具体的一条。注意**只对 service_role 生效**——
    # 教职/企业职位即使同句出现也不许互相吞并（"Co-founder" 与 "Chief Scientist" 是两个职位）。
    def _org_set(value: str) -> frozenset:
        tokens = {t.strip().lower() for t in re.split(r"[/,;、]", value or "") if t.strip()}
        return frozenset(tokens)

    service_rows: list[dict] = []
    other_rows: list[dict] = []
    for row in kept:
        (service_rows if row["category"] == "service_role" else other_rows).append(row)

    squashed: list[dict] = []
    for row in service_rows:
        for index, existing in enumerate(squashed):
            same_years = (existing.get("start_year"), existing.get("end_year")) == \
                         (row.get("start_year"), row.get("end_year"))
            orgs_a, orgs_b = _org_set(existing["institution"]), _org_set(row["institution"])
            same_org = bool(orgs_a & orgs_b) and (orgs_a <= orgs_b or orgs_b <= orgs_a)
            if same_years and same_org:
                squashed[index] = max(
                    (existing, row),
                    key=lambda r: (len(r["institution"]), len(r["title"]), r["confidence"]),
                )
                break
        else:
            squashed.append(row)
    kept = squashed + other_rows

    order = {"current_position": 0, "historical_position": 1, "honor": 2, "award": 3, "service_role": 4, "education": 5}
    return sorted(kept, key=lambda r: (order.get(r["category"], 9), -(r.get("start_year") or 0), r["title"]))


if __name__ == "__main__":
    raise SystemExit(main())
