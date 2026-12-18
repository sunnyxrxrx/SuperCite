"""Join confirmed citation passages and verified bylines without combining their scores."""

from collections import defaultdict


def positive_relations(runtime, target=None):
    refs = defaultdict(list)
    for ref, (rid, pos) in runtime.positions().items():
        row = runtime.rows[rid]
        work = row["Target_Paper_ID"].removeprefix("openalex:")
        if ((target is not None and work != target) or row.get("Is_Self_Citation")
                or pos.get("reference_match") != "confirmed" or pos.get("analysis_status") != "completed"
                or not (pos.get("sentence") or "").strip()):
            continue
        for judgment in row.get("Citation_Descriptions") or []:
            if (judgment.get("evidence_id") != pos.get("evidence_id")
                    or judgment.get("impact") in (None, "未知")):
                continue
            if (judgment.get("sentiment") == "正面" or (
                    judgment.get("purpose") in ("方法采用", "方法扩展")
                    and (judgment.get("contribution") or "").strip())):
                refs[rid].append(ref)
                break
    return dict(refs)


def verification_cases(runtime, participants, stop):
    matching = defaultdict(list)
    for key, person in participants.items():
        if person["honors"]:
            for rid in person["relations"]:
                matching[rid].append(key)
    cases = {}
    batches = runtime.schedule.get("scholar_batches", {})
    for target in runtime.selected:
        relations = positive_relations(runtime, target)
        skip = runtime.schedule["closed"].get(target, {}).get("scholar_verification_skip")
        if (target == runtime.schedule["active"] and stop in ("round_limit", "request_limit", "token_limit")
                and runtime.pending_scholars()):
            skip = "budget"
        cases[target] = dict(
            papers=[
                dict(relation=rid, refs=refs, scholars=matching.get(rid, []))
                for rid, refs in relations.items()
            ],
            verification=batches.get(target),
            verification_skip=skip,
        )
    return cases
