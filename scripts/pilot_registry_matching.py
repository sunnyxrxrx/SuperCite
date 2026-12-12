"""Offline registry coverage and retrieval overlap on the OpenAlex pilot."""
from collections import Counter
import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from citationclaw.core.academic_registry import AcademicRegistry

DATA = ROOT / "data/oa_pilot_ky"


def read(name):
    return json.loads((DATA / (name + ".json")).read_text(encoding="utf8"))


def work_id(w):
    return w["id"].rsplit("/", 1)[-1]


def match(work, registry):
    candidates = []
    seen = set()
    for a in work.get("authorships", []):
        raw = a.get("author") or {}
        name = raw.get("display_name") or a.get("raw_author_name")
        oid = raw.get("id")
        key = oid or (name, a.get("raw_orcid"))
        if key in seen or not name:
            continue
        seen.add(key)
        institutions = a.get("institutions") or []
        matches = registry.match_author(dict(name=name, openalex_id=oid, institutions=institutions,
                                             orcid=raw.get("orcid") or a.get("raw_orcid")))
        if matches:
            candidates.append(dict(name=name, openalex_id=oid, matches=matches,
                                   institutions=[i["display_name"] for i in institutions]))
    return dict(paper_id=work_id(work), venue=registry.match_venue(work), scholar_matches=candidates)


def main():
    registry = AcademicRegistry()
    targets = {work_id(w): w for w in read("targets")}
    citing = {}
    edges = set()
    for tid in sorted(targets):
        for w in read(tid):
            citing[work_id(w)] = w
            edges.add((tid, work_id(w)))
    stats = Counter()
    matched, weak, reversed_hits = set(), set(), set()
    name_ids = set()
    authors = set()
    by_honor = {}
    with (DATA / "registry_matches.jsonl").open("w", encoding="utf8") as out, \
         (DATA / "scholar_hits.csv").open("w", encoding="utf-8-sig", newline="") as sh, \
         (DATA / "venue_hits.csv").open("w", encoding="utf-8-sig", newline="") as vh:
        sw, vw = csv.writer(sh), csv.writer(vh)
        sw.writerow(["paper_id", "author", "author_id", "institutions", "candidate",
                     "honor", "year", "method", "status", "source_url"])
        vw.writerow(["paper_id", "raw", "source_id", "name", "type", "track",
                     "rank", "applicability", "method", "source_url"])
        for wid, w in sorted((citing | targets).items()):
            result = match(w, registry)
            print(json.dumps(result, ensure_ascii=False), file=out)
            v = result["venue"]
            source = (w.get("primary_location") or {}).get("source") or {}
            vw.writerow([wid, source.get("display_name"), source.get("id"), v["name"], v["type"],
                         v["track"], v["ccf_rank"], v["ccf_applicability"], v["match_method"],
                         v.get("source_url")])
            if wid in citing:
                stats["source_matched"] += bool(v["match_method"])
                stats["ranked_venue"] += bool(v["ccf_rank"])
                stats["applicable"] += v["ccf_applicability"] == "applicable"
                stats["repository"] += v["type"] == "repository"
                stats["findings"] += v["track"] == "findings"
                stats["excluded_rank_errors"] += (v["track"] == "findings" or v["type"] == "repository") and v["ccf_applicability"] != "excluded"
            for a in result["scholar_matches"]:
                for m in a["matches"]:
                    method = m["match_method"]
                    sw.writerow([wid, a["name"], a["openalex_id"], " | ".join(a["institutions"]),
                                 m["name"], m["honor"], m.get("year"), method, m["match_status"], m["source_url"]])
                    if wid in citing:
                        if method == "pinyin":
                            weak.add(wid)
                        elif method == "reversed":
                            reversed_hits.add(wid)
                        else:
                            matched.add(wid)
                            if a["openalex_id"]:
                                name_ids.add(a["openalex_id"])
                        if a["openalex_id"]:
                            authors.add(a["openalex_id"])
                            by_honor.setdefault(m["honor"], set()).add(a["openalex_id"])
    stats.update(targets=len(targets), citing=len(citing), edges=len(edges),
                 candidate_ids=len(authors), name_hit_ids=len(name_ids), name_hit_papers=len(matched),
                 reversed_without_direct=len(reversed_hits-matched),
                 pinyin_only=len(weak-matched-reversed_hits))
    path = DATA / "entity_matches.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf8").splitlines():
            r = json.loads(line)
            if (r["target_id"], r["citing_id"]) not in edges or r["citing_id"] not in matched:
                continue
            stats["name_hit_edges"] += 1
            if r["specter2_rank"] is not None:
                stats["also_top10"] += r["specter2_rank"] <= 10
                stats["also_entity"] += bool(r["entity_matches"])
                stats["outside_both"] += r["specter2_rank"] > 10 and not r["entity_matches"]
    report = dict(stats, candidate_ids_by_honor={k: len(v) for k, v in sorted(by_honor.items())})
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (DATA / "registry_stats.json").write_text(text + "\n", encoding="utf8")
    print(text)


if __name__ == "__main__":
    main()
