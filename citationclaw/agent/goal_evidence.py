"""Compute citation-goal coverage from the current, versioned evidence."""

from collections import Counter, defaultdict

from citationclaw.app.investigation_tools import pair
from citationclaw.core.citation_impact import has_explicit_evaluation
from .candidates import named_title


def matched_targets(t, names):
    return {k for k, work in t.works.items() if any(named_title(n, work["title"]) for n in names)}


def evidence_by_goal(t, *, support_keys=None):
    if not t.task.citation_checks:
        return {}
    rows, positions = defaultdict(list), defaultdict(list)
    for rid, row in t.rows.items():
        if not row.get("Is_Self_Citation"):
            rows[pair(row)[0]].append((rid, row))
    for ref, (rid, pos) in t.positions().items():
        positions[rid].append((ref, pos))

    result = {}
    for gid, check in t.task.citation_checks.items():
        names = check.work_names
        targets = matched_targets(t, names) if names else set(t.selected)
        missing_names = [n for n in names if not matched_targets(t, [n])]
        works = {}
        for key in (k for k in t.works if k in targets):
            support = {use: {} for use in check.uses}
            pending = []
            failures, other_uses = Counter(), Counter()
            for rid, row in rows[key]:
                location = row.get("location_status")
                if location and location != "located":
                    failures[location] += 1
                by_id = {d.get("evidence_id"): d for d in row.get("Citation_Descriptions") or []}
                citing = pair(row)[1]
                for ref, pos in positions[rid]:
                    d = by_id.get(pos.get("evidence_id"), {})
                    if pos.get("reference_match") != "confirmed":
                        continue
                    purpose = d.get("purpose")
                    needs_contribution = (
                        purpose in ("方法采用", "方法扩展") and not (d.get("contribution") or "").strip()
                    )
                    use_confirmed = d.get("impact") not in (None, "未知") and not needs_contribution
                    if (
                        pos.get("analysis_status") != "completed" or not pos.get("sentence")
                        or not (use_confirmed or has_explicit_evaluation(d))
                    ):
                        pending.append(dict(
                            id=ref, status="missing_contribution" if needs_contribution
                            else pos.get("analysis_status", "unknown"),
                            detail=(d.get("reason") or d.get("summary") or "")[:240],
                        ))
                        continue
                    if use_confirmed and purpose not in check.uses and purpose:
                        other_uses[purpose] += 1
                    for use in check.uses:
                        if (
                            (use_confirmed and use == purpose)
                            or (use == "明确评价" and has_explicit_evaluation(d))
                            or (use == "明确正面评价" and d.get("sentiment") == "正面")
                        ):
                            if support_keys is not None:
                                # Further papers corroborating the same evaluation are not new goals.
                                substantive = use_confirmed and purpose in ("方法采用", "方法扩展")
                                support_keys.add((key, gid, use, citing if substantive else "",
                                                  purpose if substantive else ""))
                            support[use].setdefault(citing, (ref, (d.get("summary") or "")[:200]))
            works[key] = dict(
                status="supported" if (any if check.match == "any" else all)(support.values()) else "open",
                title=t.works[key]["title"],
                support={use: dict(papers=len(docs), examples=[
                    dict(id=ref, summary=summary) for ref, summary in list(docs.values())[:3]
                ])
                         for use, docs in support.items()},
                pending_count=len(pending),
                pending=pending[:3],
                other_uses=dict(other_uses),
                location_failures=dict(failures),
                read_relations=len(rows[key]),
            )
        combine = any if check.match == "any" else all
        covered = bool(works) and not missing_names and (
            all(combine(v["papers"] > 0 for v in w["support"].values()) for w in works.values())
            if check.per_work else
            combine(any(w["support"][use]["papers"] for w in works.values()) for use in check.uses)
        )
        result[gid] = dict(
            status="supported" if covered else "open",
            match=check.match, per_work=check.per_work, unmatched_works=missing_names, works=works,
        )
    return result


def candidate_options(t):
    """Count factual options, independent of the current read budget or page filters."""
    scope = None
    checks = list(t.task.citation_checks.values())
    if checks and all(check.work_names for check in checks):
        scope = set().union(*(matched_targets(t, check.work_names) for check in checks))
    relevant = set(t.works) if scope is None else scope
    attempted = set(t.attempts)
    unread = {
        e["id"] for rid, e in t.edges.items()
        if rid not in t.rows and e["id"] not in attempted and e["target_id"] in relevant
    }
    can_add_target = not t.task.fetch_target_limit or len(t.sources) < t.task.fetch_target_limit
    fetchable = {
        k for k in relevant
        if (k not in t.sources and can_add_target) or (
            k in t.sources and not t.sources[k].get("complete")
            and (not t.task.per_target or t.sources[k]["collected"] < t.task.per_target)
        )
    }
    return dict(unattempted_papers=len(unread), fetchable_targets=sorted(fetchable))


def gain_keys(runtime, target):
    keys = set()
    evidence_by_goal(runtime, support_keys=keys)
    return {key for key in keys if key[0] == target}
