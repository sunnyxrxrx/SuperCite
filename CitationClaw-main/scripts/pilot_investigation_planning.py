"""Run the Phase 1.5 experiment on a local OpenAlex snapshot."""
import argparse
import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from citationclaw.core import investigation_planner as planner

from citationclaw.core.investigation_report import export_plan, compare, make_plan, review

DATA = ROOT / "data/oa_pilot_ky"


def load_data(path, cfg):
    def read(name):
        return json.loads((path / (name + ".json")).read_text(encoding="utf8"))

    def rows(name):
        return map(json.loads, (path / (name + ".jsonl")).read_text(encoding="utf8").splitlines())

    raw = read("targets")
    works = {planner.short_id(w["id"]): read(planner.short_id(w["id"])) for w in raw}
    registry = {r["paper_id"]: r for r in rows("registry_matches")}
    targets, citing, edges = planner.prepare(raw, works, registry, cfg)
    before = {(t, planner.short_id(c["id"])) for t, items in works.items() for c in items}
    sample = dict(targets=len(targets), raw_citing=len({c for _, c in before}),
                  raw_edges=len(before), self_edges=len(before)-len(edges),
                  citing=len(citing), edges=len(edges))
    for r in read("paper_profiles"):
        t = planner.short_id(r["id"])
        if t in targets:
            targets[t]["summary"] = (r.get("profile") or {}).get("summary")
    with (path / "specter2_rankings.csv").open(encoding="utf-8-sig", newline="") as f:
        similarities = {(r["target_id"], r["citing_id"]): float(r["cosine"])
                        for r in csv.DictReader(f) if r["cosine"]}
    entities = {(r["target_id"], r["citing_id"]): r for r in rows("entity_matches")}
    targets = planner.score_papers(targets, cfg.target_weights, "A", "S")
    citing = planner.score_papers(citing, cfg.citing_weights, "H", "I")
    relations = planner.score_relations(edges, citing, similarities, entities, cfg)
    return planner.aggregate(targets, relations, cfg), citing, relations, sample


def run(path, cfg):
    targets, citing, relations, sample = load_data(path, cfg)
    return export_plan(path, cfg, targets, citing, relations, sample)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = planner.PlannerConfig()
    for key in ("target_count", "budget", "downstream_top_k", "direct_top_n", "max_per_target"):
        parser.add_argument("--"+key.replace("_", "-"), type=int, default=getattr(defaults, key))
    try:
        config = planner.PlannerConfig(**vars(parser.parse_args()))
    except ValueError as error:
        parser.error(str(error))
    plan = run(DATA, config)
    print(f"目标作 {plan['selected_targets']} 篇，独立施引论文 {plan['selected_citing_papers']} 篇，"
          f"引用关系 {len(plan['relations'])} 条。")
    for note in plan["notes"]:
        print(note)
    print("审阅清单", DATA / "investigation_review.md")


if __name__ == "__main__":
    main()
