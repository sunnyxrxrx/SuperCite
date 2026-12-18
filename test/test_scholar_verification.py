import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from citationclaw.config.rules_loader import RulesLoader
from citationclaw.core import scholar_investigation as investigation
from citationclaw.core import scholar_verification as verification


PROFILE = "https://faculty.nju.edu.cn/author"
HONOR = "https://awards.acm.org/fellows/entry"
PAPER = "Graph Attention for Spoken Dialogue"
ORCID = "0000-0002-1825-0097"


def candidate(**fields):
    return dict({"name": "Xiang-Yang Li", "affiliation": "Nanjing University",
                 "affiliations": ["Nanjing University", "Shanghai Jiao Tong University"],
                 "paper": PAPER, "matches": [], "orcid": ORCID, "key": "li"}, **fields)


def source(url, title, snippet=""):
    return dict(url=url, title=title, snippet=snippet)


def answer(url=HONOR, **fields):
    return dict({"identity": "verified", "identity_reason": "署名吻合",
                 "honors": [dict(title="ACM Fellow", status="verified", reason="官方名录", year=2020)],
                 "sources": [dict(url=url, quote="这是模型生成的原文", **{"for": "ACM Fellow"})]}, **fields)


def assess(author, reply, *sources):
    rules = RulesLoader().get("scholar_tiers")["verification"]
    return verification.assess(author, reply, {s["url"]: s for s in sources}, rules)


@pytest.mark.parametrize("name", [
    "Li Xiangyang", "Xiangyang Li", "Li Xiang-Yang", "Xiang Yang Li",
])
def test_name_and_second_affiliation(name):
    hit = source(HONOR, f"{name}, SJTU", f"{name} was elected Fellow of the ACM in 2020.")
    result = assess(candidate(), answer(), hit)
    assert result["verification_status"] == "verified"
    assert result["honors"][0]["year"] == 2020
    assert result["honors"][0]["evidence"] == [hit]


def test_chinese_alias_needs_official_affiliation():
    own_profile = source(PROFILE, "李向阳", f"南京大学。施引论文 {PAPER}")
    honor = source(HONOR, "李向阳", "李向阳是南京大学教授，获授 ACM Fellow。")
    assert assess(candidate(), answer(name_aliases=["李向阳"]), own_profile, honor)["verification_status"] == "verified"
    unsupported = source(HONOR, "李向阳", "李向阳是某研究院的 ACM Fellow。")
    assert assess(candidate(), answer(name_aliases=["李向阳"]), unsupported)["verification_status"] == "pending"


@pytest.mark.parametrize("text", [
    "Xiangyang Li is a University professor.",
    "Xiangyang Li is a University of Nanjing project visitor to a namesake list.",
])
def test_generic_or_unmatched_affiliation_is_not_identity(text):
    result = assess(candidate(), answer(), source(HONOR, text + " ACM Fellow"))
    assert not result["identity_verified"]


def test_exact_orcid_and_conflict_recovery():
    good = source("https://orcid.org/" + ORCID, "Xiangyang Li")
    wrong = source("https://orcid.org/0000-0003-1825-0097", "Xiangyang Li", "Nanjing University")
    same_name_wrong_origin = source("https://acm.org/orcid.org/" + ORCID, "Xiangyang Li")
    assert verification.supports_identity(candidate(), good)
    assert not verification.supports_identity(candidate(), wrong)
    assert not verification.supports_identity(candidate(), same_name_wrong_origin)
    assert not verification.supports_identity(candidate(), source(good["url"], "Different Name"))
    honor = source(HONOR, "Xiangyang Li at Nanjing University", "Xiangyang Li is an ACM Fellow.")
    assert assess(candidate(), answer(), good, wrong, honor)["verification_status"] == "pending"
    profile = source(PROFILE, "Xiangyang Li at Nanjing University", PAPER)
    result = assess(candidate(), answer(identity_reason="ORCID 不符"), wrong, profile, honor)
    assert result["verification_status"] == "verified"


@pytest.mark.parametrize("case", ["namesake", "fabricated", "negated", "other_person"])
def test_unusable_honor_sources(case):
    profile = source(PROFILE, "Xiangyang Li, Nanjing University", PAPER)
    url, title, snippet = HONOR, "Xiangyang Li at Nanjing University", "Xiangyang Li is an ACM Fellow."
    if case == "namesake":
        title = "Xiangyang Li at Another University"
    elif case == "fabricated":
        url += "-real"
    elif case == "negated":
        snippet = "Xiangyang Li is not an ACM Fellow."
    else:
        snippet = "Jane Doe was elected an ACM Fellow."
    result = assess(candidate(), answer(), profile, source(url, title, snippet))
    assert result["identity_verified"]
    assert result["verification_status"] == "pending"
    assert result["honors"][0]["evidence"] == []


def test_year_without_appointment_evidence_is_unset():
    hit = source(HONOR, "Xiangyang Li at Nanjing University",
                 "Xiangyang Li is an ACM Fellow. He joined the university in 2020.")
    result = assess(candidate(), answer(), hit)
    assert result["verification_status"] == "verified"
    assert result["honors"][0]["year"] is None


@pytest.mark.asyncio
async def test_verify_uses_search_tool_sources():
    hit = source(HONOR, "Xiangyang Li at Nanjing University", "Xiangyang Li is an ACM Fellow.")
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps(answer()), server_tool_calls=[dict(calls=[dict(sources=[hit])])],
        ))], usage=None,
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=response))))
    config = SimpleNamespace(openai_base_url="https://api.deepseek.com", openai_model="deepseek-flash")
    audit = []
    profile = await verification.verify(candidate(), client, config, audit)
    assert profile["verification_status"] == "verified"
    assert audit[0]["sources"][0]["snippet"] == hit["snippet"]
    assert profile["honors"][0]["evidence"][0]["snippet"] == hit["snippet"]


def test_cache_version_preserves_historical_files(tmp_path):
    author = candidate()
    hit = source(HONOR, "Xiangyang Li at Nanjing University", "Xiangyang Li is an ACM Fellow.")
    profile = dict(author, **assess(author, answer(), hit))
    old = tmp_path / "verified_authors_v1"
    investigation.save_cached(profile, old)
    cache = tmp_path / investigation.VERIFIED_AUTHOR_CACHE
    assert investigation.read_cached(author, old)
    assert investigation.read_cached(author, cache) is None
    investigation.save_cached(profile, cache)
    assert investigation.read_cached(author, cache)["cached"]


def test_export_and_workbench_keep_pending_out_of_verified_counts(tmp_path, monkeypatch):
    from citationclaw.agent import workbench

    author = candidate(relations=["r1"])
    hit = source(HONOR, "Xiangyang Li at Nanjing University", "Xiangyang Li is an ACM Fellow.")
    confirmed = dict(author, **assess(author, answer(), hit))
    pending_author = candidate(name="Another Person", key="pending", relations=["r1"])
    pending = dict(pending_author, **assess(pending_author, answer(), hit))
    row = {"Citation_Relation_ID": "r1"}
    investigation.attach([row], [dict(self_citation={}, metadata={"authors": [author]})], [confirmed, pending])
    assert [p["name"] for p in row["Formated Renowned Scholar"]] == [author["name"]]
    assert row["Pending_Scholars"] == [pending_author["name"]]

    rid = "scholar-result-demo"
    folder = tmp_path / rid / "agent"
    folder.mkdir(parents=True)
    (folder / "input.json").write_text("{}", encoding="utf8")
    (folder / "state.json").write_text(json.dumps({"facts": {"profiles": {
        author["key"]: confirmed, pending_author["key"]: pending,
    }}}), encoding="utf8")
    (folder / "turn-1.json").write_text(json.dumps({
        "tool": "verify_scholars", "args": {"keys": [author["key"], pending_author["key"]]},
    }), encoding="utf8")
    monkeypatch.setattr(workbench, "DATA_DIR", tmp_path)
    details = workbench.details(rid, "turn-1")
    assert [p["verification_status"] for p in details["profiles"]] == ["verified", "pending"]
