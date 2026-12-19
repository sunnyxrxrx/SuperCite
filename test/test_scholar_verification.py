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
    return dict({"identity": "verified", "identity_reason": "署名吻合", "orcid_status":"unknown",
                 "honors": [dict(title="ACM Fellow", status="verified", reason="官方名录", year=2020)],
                 "sources": [dict(url=url, quote="这是模型生成的原文", **{"for": "ACM Fellow"})]}, **fields)


def assess(author, reply, *sources):
    rules = RulesLoader().get("scholar_tiers")["verification"]
    return verification.assess(author, reply, {s["url"]: s for s in sources}, rules)


def test_field_category_requires_model_and_real_context(tmp_path):
    role = "Xiangyang Li is a professor at Nanjing University"
    work = "He guided the widely used SpeechKit toolkit"
    project_url = "https://example.org/speechkit"
    facts = [{"for":"领域依据", "url":project_url}]
    author = candidate()
    reply = answer(honors=[],sources=facts,field=dict(status="verified",reason="指导语音工具包"))
    bio = source(PROFILE, "Xiangyang Li", role)
    project = source(project_url, "SpeechKit project", work)
    decision = assess(author,reply,bio,project)
    assert decision["verification_status"] == "verified"
    assert decision["category"] == "领域知名学者" and not decision["honors"]
    assert decision["standing"]["领域依据 1"] == project
    assert not assess(author,dict(reply,field=dict(status="insufficient")),bio,project)["category"]
    assert not assess(author,dict(reply,field=None),bio)["category"]
    investigation.save_cached(dict(author,**decision),tmp_path)
    assert investigation.read_cached(author,tmp_path)["category"] == "领域知名学者"
    assert not assess(author,reply,source(PROFILE,"Xiangyang Li",role))["category"]
    assert not assess(author,dict(reply,identity="rejected"),bio,project)["category"]
    assert not assess(author,reply,project)["category"]
    both = assess(author,answer(sources=facts+answer()["sources"],field=reply["field"]),bio,project,
                  source(HONOR,"Xiangyang Li, Nanjing University, ACM Fellow"))
    assert both["category"] == "权威荣誉学者"


def test_judgment_rejects_unknown_source_number():
    reply = dict(identity=dict(status="verified", reason="署名吻合", orcid_status="unknown", sources=["S9"]),
                 honors=[], field=dict(status="insufficient", reason="材料不足", sources=[]))
    with pytest.raises(ValueError, match="unknown source"):
        verification.parse_judgment(json.dumps(reply), {"S1":source(PROFILE, "Profile")})


def test_numbered_field_evidence_reaches_assessment():
    bio = source(PROFILE, "Xiangyang Li, Nanjing University",
                 "He led the development of the SpeechKit toolkit.")
    reply = dict(identity=dict(status="verified", reason="署名吻合", orcid_status="unknown", sources=["S1"]),
                 honors=[], field=dict(status="verified", title="语音工具项目负责人", reason="指导语音工具包开发", sources=["S1"]))
    judgment, raw = verification.parse_judgment(json.dumps(reply), {"S1":bio})
    assert raw == reply
    result = assess(candidate(), judgment, bio)
    assert result["category"] == "领域知名学者" and result["title"] == "语音工具项目负责人"


def test_excluded_honor_is_omitted_without_rejecting_author():
    bio = source(PROFILE, "Xiangyang Li, Nanjing University")
    reply = dict(identity=dict(status="verified", reason="署名吻合", orcid_status="unknown", sources=["S1"]),
                 honors=[dict(title="ACM Fellow", status="rejected", reason="未查到", sources=[])],
                 field=dict(status="insufficient", reason="材料不足", sources=[]))
    judgment, _ = verification.parse_judgment(json.dumps(reply), {"S1":bio})
    result = assess(candidate(), judgment, bio)
    assert result["identity_verified"] and result["verification_status"] == "not_found"
    assert result["honors"] == []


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
    unresolved = answer(identity="pending", orcid_status="conflicting")
    assert assess(candidate(), unresolved, good, wrong, honor)["verification_status"] == "pending"
    profile = source(PROFILE, "Xiangyang Li at Nanjing University", PAPER)
    result = assess(candidate(), answer(identity_reason="ORCID 不符", orcid_status="conflicting"), wrong, profile, honor)
    assert result["verification_status"] == "verified"


@pytest.mark.parametrize("reason", ["未发现同名者或ORCID归属冲突", "已排除同名不同人", "机构关联待查，不构成身份冲突"])
def test_identity_reason_does_not_override_source_check(reason):
    bio = source(PROFILE, "Xiangyang Li at Nanjing University")
    result = assess(candidate(), answer(identity_reason=reason, honors=[]), bio)
    assert result["identity_verified"]


def test_wrong_orcid_does_not_override_other_identity_evidence():
    bio = source(PROFILE, "Xiangyang Li at Nanjing University")
    oid = source("https://orcid.org/" + ORCID, "Xiangyang Li")
    reply = answer(orcid_status="conflicting", honors=[], numbered_sources=True,
                   sources=[dict(url=PROFILE, **{"for":"identity"})])
    assert assess(candidate(), reply, bio, oid)["identity_verified"]
    assert not assess(candidate(), reply, oid)["identity_verified"]
    assert not assess(candidate(), dict(reply, identity="pending"), bio, oid)["identity_verified"]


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
    reply = dict(identity=dict(status="verified", reason="署名吻合", orcid_status="unknown", sources=["S1"]),
                 honors=[dict(title="ACM Fellow", status="verified", year=None, reason="官方名录", sources=["S1"])],
                 field=dict(status="insufficient", reason="另有正式荣誉", sources=[]))
    response.choices[0].message.content = "Search complete"
    judgment = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(reply)))], usage=None)
    create = AsyncMock(side_effect=[response, judgment])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    config = SimpleNamespace(openai_base_url="https://api.deepseek.com", openai_model="deepseek-flash")
    audit = []
    profile = await verification.verify(candidate(), client, config, audit)
    assert [call["kind"] for call in audit] == ["search", "judge"]
    assert audit[1]["answer"] == reply
    assert not create.call_args.kwargs["extra_body"].get("tools")
    assert hit["snippet"] in create.call_args.kwargs["messages"][1]["content"]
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


def test_tier_of_matches_export_labels():
    from citationclaw.core.scholar_rank import tier_of

    assert tier_of("中国工程院院士") == "院士"
    assert tier_of("NAE Member") == "其他院士"
    assert tier_of("IEEE Fellow / ACM Fellow") == "Fellow"
    assert tier_of("Turing Award") == "重大奖项"
    assert tier_of("国家杰出青年科学基金") == "国家级人才"
    assert tier_of("") == "未达判定标准"


def test_diversity_verdict_flags_fellow_dominance():
    from citationclaw.core.scholar_rank import diversity_verdict, tier_of

    assert tier_of("IEEE Fellow / 国家杰出青年科学基金") == "国家级人才"
    assert diversity_verdict(["Fellow"] * 6 + ["院士"])["verdict"] == "dominated"
    assert diversity_verdict(["Fellow"] * 5)["verdict"] == "single_tier"
    balanced = ["院士", "其他院士", "重大奖项", "国家级人才", "Fellow", "Fellow"]
    assert diversity_verdict(balanced)["verdict"] == "diverse"


def test_assess_keeps_multiple_honor_categories():
    text = ("Xiangyang Li is a professor at Nanjing University. " + PAPER + ". "
            "He is an ACM Fellow, an IEEE Fellow, and a recipient of 国家杰出青年科学基金.")
    profile = source(PROFILE, "Xiangyang Li, Nanjing University", text)
    reply = dict(
        identity="verified", identity_reason="署名吻合", name_aliases=[],
        honors=[
            dict(title="ACM Fellow", status="verified", reason="作者简介", year=None),
            dict(title="IEEE Fellow", status="verified", reason="作者简介", year=None),
            dict(title="国家杰出青年科学基金", status="verified", reason="作者简介", year=None),
        ],
        sources=[dict(url=PROFILE, quote="Xiangyang Li is an ACM Fellow.", **{"for": "ACM Fellow"}),
                 dict(url=PROFILE, quote="Xiangyang Li is an IEEE Fellow.", **{"for": "IEEE Fellow"}),
                 dict(url=PROFILE, quote="Xiangyang Li received 国家杰出青年科学基金.",
                      **{"for": "国家杰出青年科学基金"})],
    )
    result = assess(candidate(), reply, profile)
    assert result["verification_status"] == "verified"
    assert {h["title"] for h in result["honors"] if h["status"] == "verified"} == {
        "ACM Fellow", "IEEE Fellow", "国家杰出青年科学基金"}


@pytest.mark.asyncio
async def test_probable_must_search_and_rules_invalidate_cache(tmp_path, monkeypatch):
    import openai

    author = candidate(matches=[dict(name="Xiang-Yang Li", honor="ACM Fellow", match_status="probable",
                                    match_method="name", source_url=HONOR)], reasons=["名录直接匹配"])
    ctx = SimpleNamespace(config=SimpleNamespace(parallel_author_search=1, openai_api_key="mock",
                                                openai_base_url="https://example.org"),
                          cancel_check=None, log=lambda *a: None)
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: AsyncMock())
    monkeypatch.setattr("citationclaw.core.http_utils.make_async_client", lambda **kw: None)
    check = AsyncMock(return_value=dict(verification_status="pending", identity_reason="未确认", honors=[]))
    monkeypatch.setattr(verification, "verify", check)
    cache = tmp_path / "cache"
    profiles, _ = await investigation.investigate([author], ctx, tmp_path / "out", cache)
    check.assert_awaited_once()
    assert profiles[0]["verification_status"] == "pending"
    assert investigation.read_cached(author, cache) is None

    hit = source(HONOR, "Xiangyang Li at Nanjing University", "Xiangyang Li is an ACM Fellow.")
    investigation.save_cached(dict(author, **assess(author, answer(), hit)), cache)
    assert investigation.read_cached(author, cache)
    monkeypatch.setattr(investigation, "rules_fingerprint", lambda: "changed")
    assert investigation.read_cached(author, cache) is None


def test_reversed_fellow_requires_identity_on_actual_source():
    reply = answer(honors=[dict(title="IEEE Fellow", status="verified", reason="官方名录")],
                   sources=[dict(url=HONOR, **{"for": "IEEE Fellow"})])
    profile = source(PROFILE, "Xiangyang Li, Nanjing University", PAPER)
    hit = source(HONOR, "IEEE", "Xiangyang Li (Fellow, IEEE)")
    assert assess(candidate(), reply, profile, hit)["verification_status"] == "pending"
    hit["snippet"] += " works at Nanjing University."
    assert assess(candidate(), reply, profile, hit)["verification_status"] == "verified"


@pytest.mark.parametrize("label,expected", [
    ("Excellent Young Scientists Fund","verified"),
    ("National Science Fund for Distinguished Young Scholars","pending"),
    ("National Outstanding Youth Fund","pending"),
])
def test_youth_fund_names_are_not_interchangeable(label, expected):
    bio = source(PROFILE, "Xiangyang Li, Nanjing University", f"Xiangyang Li is a recipient of the {label}.")
    title = "国家优秀青年科学基金"
    reply = answer(honors=[dict(title=title, status="verified", reason="个人简介")],
                   sources=[dict(url=PROFILE, **{"for":title})])
    result = assess(candidate(), reply, bio)
    assert result["identity_verified"]
    assert result["honors"][0]["status"] == expected


@pytest.mark.asyncio
async def test_verification_request_cap_and_budget():
    from citationclaw.agent.budget import Budget, active

    create = AsyncMock(side_effect=RuntimeError("offline"))
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    config = SimpleNamespace(openai_base_url="https://api.deepseek.com", openai_model="deepseek-flash")
    audit = []
    assert (await verification.verify(candidate(), client, config, audit))["verification_status"] == "search_failed"
    assert len(audit) == create.await_count == 3
    budget = Budget(requests=1)
    budget.task = SimpleNamespace(request_limit=1, token_limit=None)
    token = active.set(budget)
    try:
        result = await verification.verify(candidate(), client, config, audit)
        assert result["verification_status"] == "not_searched"
        assert len(audit) == create.await_count == 3
    finally:
        active.reset(token)
