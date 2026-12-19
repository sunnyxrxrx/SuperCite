"""Join confirmed citation passages and verified bylines without combining their scores."""

from collections import defaultdict


SUBSTANTIVE_USES = frozenset({"方法采用", "方法扩展", "资源复用", "实验比较", "评测协议"})


def eligible_relations(runtime, target=None):
    """Keep the exact qualifying passages for each non-self citation relation."""
    refs = defaultdict(list)
    for ref, (rid, pos) in runtime.positions().items():
        row = runtime.rows[rid]
        work = row["Target_Paper_ID"].removeprefix("openalex:")
        if ((target is not None and work != target) or row.get("Is_Self_Citation")
                or pos.get("reference_match") != "confirmed" or pos.get("analysis_status") != "completed"
                or not (pos.get("sentence") or "").strip()):
            continue
        # Legacy committed positions may predate independent verification.
        if pos.get("verification") and pos["verification"].get("status") not in ("verified", "revised"):
            continue
        for judgment in row.get("Citation_Descriptions") or []:
            if (judgment.get("evidence_id") != pos.get("evidence_id")
                    or judgment.get("impact") in (None, "未知")):
                continue
            sentiment = judgment.get("sentiment")
            if sentiment == "正面" or (
                sentiment == "中性" and judgment.get("purpose") in SUBSTANTIVE_USES
            ):
                refs[rid].append(ref)
                break
    return dict(refs)


def verification_cases(runtime, participants, stop):
    matching = defaultdict(list)
    for key, person in participants.items():
        if person["honors"] or person.get("category") == "领域知名学者":
            for rid in person["relations"]:
                matching[rid].append(key)
    cases = {}
    schedule = runtime.schedule or {}
    batches = schedule.get("scholar_batches", {})
    for target in runtime.selected:
        relations = eligible_relations(runtime, target)
        recorded = {p["key"]: p["status"] for p in batches.get(target, {}).get("candidates", [])}
        skip = schedule.get("closed", {}).get(target, {}).get("scholar_verification_skip")
        if (stop in ("round_limit", "request_limit", "token_limit") and runtime.pending_scholars(target)):
            skip = "budget"
        cases[target] = dict(
            papers=[
                dict(relation=rid, refs=refs, scholars=matching.get(rid, []))
                for rid, refs in relations.items()
            ],
            verification=batches.get(target),
            verification_skip=skip,
            scholar_candidates=[
                dict(person, status=runtime.profiles.get(person["key"], {}).get(
                    "verification_status", recorded.get(person["key"], "not_searched")))
                for person in runtime.scholar_candidates(target)
            ],
        )
    return cases
