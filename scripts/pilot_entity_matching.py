"""Match local paper profiles against cached OpenAlex works, without network calls."""
import csv
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from citationclaw.core.entity_matcher import EntityMatcher

DATA = ROOT / "data/oa_pilot_ky"


def read(name):
    return json.loads((DATA / (name + ".json")).read_text(encoding="utf8"))


def main():
    ranks = {}
    path = DATA / "specter2_rankings.csv"
    if path.exists():
        with path.open(encoding="utf-8-sig") as stream:
            ranks = {(r["target_id"], r["citing_id"]): int(r["rank"]) for r in csv.DictReader(stream)}
    stats, names = Counter(), Counter()
    seen = set()
    with (DATA / "entity_matches.jsonl").open("w", encoding="utf8") as out, \
         (DATA / "entity_hits.csv").open("w", newline="", encoding="utf-8-sig") as review:
        writer = csv.writer(review)
        writer.writerow(["target_id", "citing_id", "rank", "name", "type", "ambiguous",
                         "field", "match_type", "matched_text", "context", "citing_title", "evidence"])
        for target in read("paper_profiles"):
            tid = target["id"].split("/")[-1]
            matcher = EntityMatcher(target.get("profile") or {}, target.get("title"))
            stats["entities"] += len(matcher.rules)
            for work in read(tid):
                cid = work["id"].split("/")[-1]
                if (tid, cid) in seen:
                    continue
                seen.add((tid, cid))
                idx = work.get("abstract_inverted_index") or {}
                abstract = " ".join(word for _, word in sorted(
                    (i, word) for word, positions in idx.items() for i in positions))
                matches = matcher.match(work.get("title"), abstract)
                rank = ranks.get((tid, cid))
                edge = dict(target_id=tid, citing_id=cid, has_abstract=bool(abstract),
                            has_entities=bool(matcher.rules), entity_matches=matches,
                            specter2_rank=rank)
                print(json.dumps(edge, ensure_ascii=False), file=out)
                stats["relations"] += 1
                stats["eligible"] += bool(matcher.rules)
                if matches:
                    stats["matched"] += 1
                    stats["unranked" if rank is None else "top10" if rank <= 10 else "outside_top10"] += 1
                    stats["ambiguous_only"] += all(h["ambiguous"] for h in matches)
                for hit in matches:
                    names[hit["name"]] += 1
                    for m in hit["mentions"]:
                        writer.writerow([tid, cid, rank, hit["name"], hit["type"], hit["ambiguous"],
                                         m["field"], m["match_type"], m["matched_text"],
                                         m["context"], work["title"], m.get("evidence")])
    print(dict(stats))
    print(dict(names))


if __name__ == "__main__":
    main()
