"""Offline regressions for author-level search, grounding, caching and export."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from citationclaw.config.rules_loader import RulesLoader
from citationclaw.core.scholar_investigation import (
    attach, base_rows, read_cached, save_cached, select,
)
from citationclaw.core.scholar_verification import assess, verify
from citationclaw.core.verification_report import render
from test_phase2_to_4_skills import stage_record

RULES = RulesLoader().get("scholar_tiers")["verification"]
URL = "https://dept.example.edu/profile"
SOURCE = dict(url=URL, title="Bob Jones", snippet="Old University faculty Bob Jones is an ACM Fellow since 2021.")
ANSWER = dict(identity="verified", identity_reason="姓名及单位一致",
              honors=[dict(title="ACM Fellow", status="verified", year=2021, reason="学校官方履历")],
              sources=[{"for": "ACM Fellow", "url": URL}])
EMPTY = SimpleNamespace(match_author=lambda author: [])


def samples():
    records = [stage_record("a"), stage_record("b"), stage_record("d", True)]
    for r in records:
        r["metadata"]["authors"][0].update(h_index=40, openalex_id="A1")
    rows = base_rows(records)
    for row in rows:
        row["Citation_Impact"] = {"impact": "中"}
    return records, rows


def test_priority_self_citations_duplicates_and_cache(tmp_path):
    records, rows = samples()
    only, = select(records, rows, True, EMPTY)
    assert len(only["relations"]) == 2
    profile = {**only, **assess(only, ANSWER, {URL:SOURCE}, RULES)}
    assert profile["verification_status"] == "verified"
    save_cached(profile, tmp_path)
    assert read_cached(only, tmp_path)["cached"]
    attach(rows, records, [profile])
    assert not rows[2]["Formated Renowned Scholar"]
    assert "Bob Jones" in rows[1]["Renowned Scholar"]
    assert "2021" in render(rows)
    records[0]["metadata"]["authors"][0]["affiliation"] = "New Lab"
    a, b = select(records, rows, True, EMPTY)
    assert a["key"] != b["key"]
    assert sum(bool(read_cached(c, tmp_path)) for c in [a,b]) == 1


def test_policy():
    records, rows = samples()
    for row in rows:
        row["Citation_Impact"] = {"impact": "弱"}
    assert not select(records, rows, True, EMPTY)
    assert select(records, rows, False, EMPTY)
    registry = SimpleNamespace(match_author=lambda a: [dict(match_method="pinyin")])
    assert not select(records, rows, True, registry)
    registry.match_author = lambda a: [dict(match_method="name")]
    assert select(records, rows, True, registry)
    rows[0]["Citation_Impact"]["positive_evidence_ids"] = ["E1"]
    assert select(records, rows, True, EMPTY)
    for row in rows:
        row["Citation_Impact"] = {"impact":"未知"}
    assert not select(records, rows, True, registry)


@pytest.mark.parametrize("url, snippet", [
    ("https://dept.example.edu.evil.invalid", SOURCE["snippet"]),
    ("https://invented.edu", SOURCE["snippet"]),
    (URL, "Bob Jones belongs to Old University. Senior Member of IEEE."),
    (URL, "Bob Jones at a different institution is ACM Fellow."),
])
def test_unverified_sources(url, snippet):
    only, = select(*samples(), True, EMPTY)
    answer = dict(ANSWER, sources=[dict(url=url, **{"for":"ACM Fellow"})])
    result = assess(only, answer, {URL:dict(SOURCE, snippet=snippet)}, RULES)
    assert result["verification_status"] != "verified"


def test_retry_and_grounded_source():
    candidate, = select(*samples(), True, EMPTY)
    cfg = SimpleNamespace(openai_model="deepseek-flash",openai_base_url="https://api.deepseek.com")
    audit = []

    async def create(**kwargs):
        if len(audit) == 2:
            assert candidate["paper"] in kwargs["messages"][0]["content"].splitlines()[0]
        calls = [] if len(audit)==1 else [{"calls":[dict(action={"queries":["Bob"]}, sources=[SOURCE])]}]
        return SimpleNamespace(usage=None,choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps(ANSWER),server_tool_calls=calls))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    result = asyncio.run(verify(candidate,client,cfg,audit))
    assert result["verification_status"] == "verified"
    assert len(audit) == 2 and audit[0]["error"] == "no_web_search"
    assert audit[1]["queries"] == ["Bob"]


def test_untraceable_answer_never_counts_as_verification():
    candidate, = select(*samples(), True, EMPTY)
    cfg = SimpleNamespace(openai_model="deepseek-flash", openai_base_url="https://api.deepseek.com")
    audit = []

    async def create(**kwargs):
        msg = SimpleNamespace(content=json.dumps(ANSWER), server_tool_calls=[])
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=msg)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    result = asyncio.run(verify(candidate, client, cfg, audit))
    assert [x["error"] for x in audit] == ["no_web_search", "no_web_search"]
    assert result["verification_status"] == "search_failed"
    assert result["honors"] == []


def test_missing_orcid_is_not_a_conflict():
    candidate, = select(*samples(), True, EMPTY)
    candidate["orcid"] = "0000-0000-0000-0001"
    valid = dict(ANSWER, identity_reason="ORCID 未在检索结果中直接验证，学校页面确认任职")
    conflict = dict(ANSWER, identity_reason="ORCID 对应另一名学者")
    consistent = dict(ANSWER, identity_reason="ORCID 关联本人，无实质冲突")
    assert assess(candidate, consistent, {URL: SOURCE}, RULES)["verification_status"] == "verified"
    assert assess(candidate, valid, {URL: SOURCE}, RULES)["verification_status"] == "verified"
    assert assess(candidate, conflict, {URL: SOURCE}, RULES)["verification_status"] != "verified"
