"""Process feedback is not academic evidence."""

from collections import Counter
from hashlib import sha256
import json


def snapshot(t):
    return dict(
        works=set(t.works),
        edges=set(t.edges),
        queue=list(t.queue),
        positions=set(t.positions()),
        profiles=set(t.profiles),
        filters=len(t.filters),
    )


def page_key(kind, page):
    # Include ranking/feature changes, but not the requested page size.
    raw = json.dumps([kind, page], sort_keys=True, ensure_ascii=False)
    return sha256(raw.encode()).hexdigest()


def feedback(t, before, name, result, status, memory):
    if status in ("failed", "rejected"):
        return dict(outcome=status, issue=result.get("issue"))
    after = snapshot(t)
    delta = {k: len(after[k] - before[k]) for k in ("works", "edges", "positions", "profiles")}
    change = {k: v for k, v in delta.items() if v}
    if name == "discover_scholar":
        excluded = after["filters"] - before["filters"]
        if excluded:
            change["excluded"] = excluded
    if after["queue"] != before["queue"]:
        before_queue, after_queue = set(before["queue"]), set(t.queue)
        added = [k for k in t.queue if k not in before_queue]
        removed = [k for k in before["queue"] if k not in after_queue]
        if getattr(t, "schedule", None):
            change.update(queue_added_count=len(added), queue_removed_count=len(removed))
            added, removed = added[:10], removed[:10]
        change.update(queue_added=added, queue_removed=removed)
        change["order_changed"] = True
    if name == "verify_scholars":
        change["verification"] = dict(Counter(result.values()))
    if name in ("inspect_candidates", "fetch_citations", "discover_scholar"):
        shown = memory.setdefault("shown", {})
        items = result.get("items", result.get("sample", result.get("overview", [])))
        new = 0
        for item in items:
            key = item.get("relation_id") or item["id"]
            new += key not in shown
            shown[key] = True
        if new:
            change["newly_shown"] = new
    outcome = "progress" if change else "no_gain"
    if name == "inspect_candidates" and not change:
        outcome = "revisit" if result["items"] else "no_gain"
    if name == "investigate_papers":
        change.update(
            effective_reads=len(t.effective()), remaining_papers=t.slots(), attempts=len(t.attempts)
        )
        located = [x for x in result.get("items", []) if x.get("positions")]
        purposes = Counter(
            (x.get("impact") or {}).get("primary_purpose") or "未知" for x in located
        )
        change.update(
            located=len(located),
            purposes=dict(purposes),
            missing=len(result.get("items", [])) - len(located),
        )
        outcome = "evidence" if located else "missing_text_or_location"
        if located and all("背景" in p for p in purposes):
            outcome = "background_only"
    if name in ("inspect_evidence", "review_evidence", "finish_investigation"):
        outcome = "reviewed" if name != "finish_investigation" else "finished"
    if status == "partial":
        change["issue"] = str(result.get("issue") or result.get("issues"))[:240]
    return dict(outcome=outcome, **change)
