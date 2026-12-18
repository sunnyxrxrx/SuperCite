"""Offline prototype of a supervisor's coverage decision. Never runs the pipeline."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citationclaw.core.investigation_planner import PlannerConfig, select_citing


@dataclass
class Board:
    """Only results of dispatched documents may enter this state."""

    seen: set = field(default_factory=set)
    covered: set = field(default_factory=set)
    attempts: Counter = field(default_factory=Counter)
    active: Counter = field(default_factory=Counter)
    gaps: dict = field(default_factory=lambda: defaultdict(list))


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    target: str = ""
    document: str = ""


def decide(board, candidates, config, max_repairs):
    """Decide for the coverage goal only. No access to saved downstream answers."""
    missing = [t for t in candidates if t not in board.covered]
    if not missing:
        return Decision("NEXT", "所有目标已有非自引正文判读，交回调度器检查其他目标")
    if len(board.seen) >= config.budget:
        return Decision("STOP", "论文预算耗尽，不再派发新论文")
    # Stable target order breaks ties, with one repair per target before a second.
    for t in sorted(missing, key=lambda k: board.attempts[k]):
        if board.attempts[t] >= max_repairs or board.active[t] >= config.max_per_target:
            continue
        for c in candidates[t]:
            if c not in board.seen:
                return Decision("REPLAN", "缺少非自引正文判读，改选该目标下排名最高的未读论文", t, c)
    return Decision("DEFER", "其余目标无新候选或已达补查上限；记录缺口，其他调查可以继续")


def observe(board, document, owner, targets, archive):
    """Act as a read-only stand-in for fetching and reading one document."""
    pairs = [(t, document) for t in targets]
    if not all(pair in archive for pair in pairs):
        return False  # Unknown counterfactual; not a failed PDF or a negative finding.
    board.seen.add(document)
    board.active[owner] += 1
    for t, c in pairs:
        result = archive[t, c]
        if result == "judged":
            board.covered.add(t)
        else:
            board.gaps[t].append((c, result))
    return True


def read_pool(folder):
    plan = json.loads((folder / "investigation_plan.json").read_text(encoding="utf-8"))
    targets = {t["id"]: t["title"] for t in plan["targets"]}
    papers, relations, ranks = {}, {}, {}
    with (folder / "relation_ranking.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            t, c = row["target_id"], row["citing_id"]
            if t not in targets:
                continue
            papers[c] = dict(title=row["title"], pdf_url=row["pdf_url"],
                             cited_by_count=int(row["cited_by_count"]))
            ranks[t, c] = int(row["rank"])
            relations[t, c] = dict(V=float(row["V"]), cosine=float(row["cosine"]) if row["cosine"] else None)
    candidates = {t: [] for t in targets}
    by_document = defaultdict(list)
    for t, c in sorted(ranks, key=ranks.get):
        candidates[t].append(c)
        by_document[c].append(t)
    return PlannerConfig(**plan["config"]), targets, papers, relations, candidates, by_document


def read_archive(path):
    archive = {}
    for row in json.loads(path.read_text(encoding="utf-8")):
        pair = tuple(row[key].removeprefix("openalex:") for key in ("Target_Paper_ID", "Citing_Paper_ID"))
        if pair in archive:
            raise ValueError(f"归档存在重复关系：{pair}")
        if row["Is_Self_Citation"]:
            result = "self_citation"
        elif row.get("Citation_Descriptions"):
            result = "judged"
        elif row.get("location_status") == "located":
            result = row.get("analysis_status") or "unjudged"
        else:
            result = row.get("location_status") or "unjudged"
        archive[pair] = result
    return archive


def replay(folder, initial, budget, max_repairs):
    cfg, targets, papers, relations, candidates, by_document = read_pool(folder / "phase1_5")
    cfg = replace(cfg, budget=budget)
    archive = read_archive(folder / "scholar_results.json")

    def baseline(n):
        chosen, _ = select_citing(list(targets), papers, relations, replace(cfg, budget=n))
        board = Board()
        for (t, c), why in chosen.items():
            if why != "shared" and not observe(board, c, t, by_document[c], archive):
                return None
        return board

    board = baseline(initial)
    if board is None:
        raise ValueError("初始选样超出快照可观察范围，无法回放。")
    print("离线回放 · 仅模拟代表作正文覆盖子任务，不产生新调查结果")
    print(f"初始：已选 {len(board.seen)} 篇，覆盖 {len(board.covered)}/{len(targets)} 篇代表作。")
    for t in targets:
        if t not in board.covered:
            print(f"缺口：{targets[t]}，已有记录：{board.gaps.get(t) or '尚未调查'}")
    while True:
        decision = decide(board, candidates, cfg, max_repairs)
        print(f"{decision.action}：{decision.reason}。")
        if decision.action != "REPLAN":
            break
        t, c = decision.target, decision.document
        print(f"  目标 {t} → 候选第 {candidates[t].index(c)+1} 名：{papers[c]['title']} ({c})")
        if not observe(board, c, t, by_document[c], archive):
            print("  回放在此截断：归档没有完整结果，不能推断本次行动是否有效。")
            return 2
        board.attempts[t] += 1
        print(f"  观察：{archive[t, c]}；当前覆盖 {len(board.covered)}/{len(targets)}。")
    count = len(board.seen)
    static = baseline(count)
    if static is not None and len(static.seen) == count:
        print(f"同样选 {count} 篇：静态 {len(static.covered)}/{len(targets)}，"
              f"动态 {len(board.covered)}/{len(targets)}。")
    else:
        print("缺少同等篇数的静态结果，不做覆盖比较。")
    print("覆盖仅表示至少一条非自引关系有正文判读，不表示发现正面引用。")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--initial", type=int, default=30, help="初始批次篇数")
    parser.add_argument("--budget", type=int, default=31, help="总论文预算，含初始批次")
    parser.add_argument("--max-repairs", type=int, default=1, help="每篇代表作最多追加的论文数")
    args = parser.parse_args()
    if not 0 < args.initial <= args.budget or args.max_repairs < 0:
        parser.error("要求 0 < initial <= budget 且 max-repairs >= 0")
    raise SystemExit(replay(args.folder, args.initial, args.budget, args.max_repairs))
