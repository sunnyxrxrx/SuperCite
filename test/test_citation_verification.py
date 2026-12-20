import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from citationclaw.agent.budget import Budget, active
from citationclaw.agent.goal_evidence import evidence_by_goal
from citationclaw.agent.scholar_evidence import eligible_relations
from citationclaw.agent.state import Read, TOOLS
from citationclaw.agent.supervisor import Supervisor
from citationclaw.core.citation_impact import classify, relation_summary
from citationclaw.core.citation_verification import CitationVerifier, verify_citations
from citationclaw.core.citing_description_cache import CitingDescriptionCache
from citationclaw.core.pipeline_records import write_records
from citationclaw.skills.base import SkillContext
from citationclaw.skills.phase3_citation_extract import CitationExtractSkill
from test_work_schedule import plan, runtime


def position(eid):
    return dict(evidence_id=eid, sentence=f"We compare VoiceFlow [{eid}].",
                text="Earlier text. We test VoiceFlow as a baseline.", citation_key=f"[{eid}]",
                ref_entry=f"[{eid}] VoiceFlow", page=2, section="Experiments", source="html",
                source_url="https://example.org/paper", analysis_status="completed",
                reference_match="confirmed")


def judgment(eid):
    return dict(evidence_id=eid, paragraph_id=eid, section="Experiments",
                sentence=position(eid)["sentence"], purpose="方法采用", impact="强", sentiment="中性",
                contribution="VoiceFlow", summary="采用 VoiceFlow。")


def verdict(eid, action, **corrected):
    return dict(evidence_id=eid, verdict=action, is_citation=action != "reject",
                faithful=action == "pass", issues=[], reason="核对原文", corrected=corrected)


def attach(t, contexts, descriptions):
    t.selected = ["A"]
    t.task.citation_checks["G1"].match = "any"
    t.versions["r"] = "batch-001"
    t.rows["r"] = dict(Target_Paper_ID="A", Citing_Paper_ID="B",
                       Citation_Evidence=contexts, Citation_Descriptions=descriptions)
    return evidence_by_goal(t)["G1"]["status"]


@pytest.mark.asyncio
async def test_revised_comparison_counts_as_read_but_not_adoption(tmp_path):
    contexts = [position("1"), position("2")]
    ask = AsyncMock(return_value={"items": [
        verdict("1", "revise", purpose="实验比较", impact="中", summary="将 VoiceFlow 作为比较基线。"),
        verdict("2", "reject"),
    ]})
    items = await verify_citations([judgment("1"), judgment("2")], contexts, ask,
                                   target="VoiceFlow", citing="Later", profile={"contributions": []})
    assert [x["purpose"] for x in items] == ["实验比较"]
    assert contexts[0]["verification"]["initial"]["purpose"] == "方法采用"
    assert contexts[1]["analysis_status"] == "verification_rejected"
    assert contexts[1]["reference_match"] == "verification_rejected"
    t = runtime(tmp_path)
    assert attach(t, contexts, items) == "open"
    assert t.effective() == {"B"}
    assert eligible_relations(t) == {"r": ["r@batch-001:1"]}
    assert "[1] VoiceFlow" in ask.call_args.args[0]


@pytest.mark.asyncio
async def test_retry_only_unresolved_and_exclude_pending(tmp_path):
    contexts = [position("1"), position("2")]
    ask = AsyncMock(side_effect=[
        {"items": [verdict("1", "pass"), verdict("2", "revise", purpose="方法采用")]},
        {"items": []},
    ])
    items = await verify_citations([judgment("1"), judgment("2")], contexts, ask,
                                   target="VoiceFlow", citing="Later", profile={"contributions": []})
    assert [x["evidence_id"] for x in items] == ["1"]
    retry_payload = ask.call_args.args[0].splitlines()[-2]
    assert [x["evidence_id"] for x in json.loads(retry_payload)["items"]] == ["2"]
    assert contexts[1]["verification"]["status"] == "unverified"
    t = runtime(tmp_path)
    assert attach(t, contexts, items) == "supported"
    assert len(eligible_relations(t)["r"]) == 1
    assert attach(t, contexts[1:], []) == "open"
    assert not t.effective()


@pytest.mark.asyncio
async def test_exhausted_budget_skips_verifier_http(monkeypatch):
    budget = Budget(requests=1)
    budget.task = SimpleNamespace(request_limit=1, token_limit=None)
    token = active.set(budget)
    verifier = CitationVerifier(SimpleNamespace(openai_model="mock"))
    client = AsyncMock()
    monkeypatch.setattr(verifier, "_get_client", client)
    contexts = [position("1")]
    try:
        assert await verify_citations([judgment("1")], contexts, verifier.ask,
                                      target="VoiceFlow", citing="Later", profile={}) == []
    finally:
        active.reset(token)
    client.assert_not_called()
    assert contexts[0]["analysis_status"] == "verification_pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
async def test_old_cache_audited_once_and_all_rejected_reused(tmp_path, monkeypatch, structured):
    from citationclaw.core import scholar_investigation

    cache = CitingDescriptionCache(tmp_path / "cache.json")
    config = SimpleNamespace(dashboard_model="mock", openai_model="mock")
    ctx = SkillContext(config=config, log=lambda _: None, progress=lambda *_: None)
    input_path = tmp_path / "input.jsonl"
    output_path = tmp_path / "result.jsonl"
    pdf = tmp_path / "citing.pdf"
    pdf.write_bytes(b"fixture")
    contexts = [dict(section="References"), position("1")]
    row = dict(Paper_Title="Later", Citing_Paper="VoiceFlow", Citation_Relation_ID="r",
               Paper_Link="https://example.org/paper")
    write_records(input_path, [dict(
        relation_id="r", paper={}, metadata={}, canonical_title="VoiceFlow",
        self_citation=False, api_authors_snapshot=[],
        structured_attempts=[{}] if structured else [],
        structured_contexts=contexts if structured else None,
    )])
    monkeypatch.setattr(scholar_investigation, "base_rows", lambda _: [dict(row)])
    skill = CitationExtractSkill()
    localize = AsyncMock(return_value=contexts)
    initial = AsyncMock(return_value=[judgment("1")])
    verify = AsyncMock(return_value={"items": [verdict("1", "reject")]})
    monkeypatch.setattr(skill, "_get_contexts", localize)
    monkeypatch.setattr(skill, "_llm_extract", initial)
    monkeypatch.setattr(CitationVerifier, "ask", verify)

    async def run(audit):
        await skill.run(ctx, input_file=input_path, output_file=output_path,
                        target_title="VoiceFlow", pdf_paths=[str(pdf)],
                        phase2_records=True, citation_desc_cache=cache, verify_citations=audit)
        return json.loads(output_path.read_text(encoding="utf-8"))

    assert (await run(False))["Citation_Descriptions"]
    for _ in range(2):
        row_out = await run(True)
        assert row_out["Citation_Descriptions"] == []
        assert row_out["Citation_Impact"]["evidence_count"] == 0
        assert row_out["Citation_Evidence"][1]["verification"]["status"] == "rejected"
    assert initial.await_count == 1
    assert localize.await_count == (0 if structured else 1)
    assert verify.await_count == 1

    # Changing the classifier must invalidate both the initial judgment and its rejection.
    from citationclaw.core import citation_impact, citation_verification
    monkeypatch.setattr(citation_impact, "RULES", citation_impact.RULES + " Updated.")
    initial.return_value = [dict(judgment("1"), purpose="方法扩展")]
    verify.return_value = {"items": [verdict("1", "pass")]}
    cache = CitingDescriptionCache(tmp_path / "cache.json")
    for _ in range(2):
        updated = await run(True)
        assert updated["Citation_Impact"]["primary_purpose"] == "方法扩展"
        assert updated["Citation_Evidence"][1]["verification"]["initial"]["purpose"] == "方法扩展"
        assert updated["Citation_Evidence"][1]["reference_match"] == "confirmed"
    assert (initial.await_count, verify.await_count) == (2, 2)

    # A verifier-only upgrade should not reclassify the same evidence.
    monkeypatch.setattr(citation_verification, "VERIFIER_VERSION", "test-next")
    await run(True)
    assert (initial.await_count, verify.await_count) == (2, 3)

    # Entries created before the fingerprint was introduced still supply the original quote.
    for entry in cache._data.values():
        entry.pop("classification_version")
    await run(True)
    assert (initial.await_count, verify.await_count) == (3, 4)
    assert localize.await_count == (0 if structured else 1)



@pytest.mark.asyncio
async def test_resume_discards_removed_pending_tool(tmp_path, monkeypatch):
    t = runtime(tmp_path)
    s = Supervisor(t, None, "")
    s.state["pending"] = {"name": "review_evidence", "args": {}}
    s.checkpoint()
    resumed = Supervisor(runtime(tmp_path), None, "")

    async def choose(_):
        assert resumed.state["pending"] is None
        return None

    monkeypatch.setattr(resumed, "choose", choose)
    await resumed.run()
    assert {"inspect_evidence", "review_evidence"}.isdisjoint(TOOLS)
    assert {"inspect_evidence", "review_evidence"}.isdisjoint(t.work_available(10))

@pytest.mark.asyncio
async def test_pending_batch_preserves_low_yield_count(tmp_path):
    contexts = [position("1")]
    items = await verify_citations([judgment("1")], contexts, AsyncMock(return_value={}),
                                   target="VoiceFlow", citing="Later", profile={})
    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.reasons["A"] = "首轮"
    t.focus("A")
    t.edges["r"] = dict(target_id="A", id="B", relation_id="r")
    t.schedule["no_support_batches"] = 1

    async def read(_):
        attach(t, contexts, items)
        t.rows["r"].update(Paper_Title="Later", Citation_Impact={}, location_status="located",
                           analysis_status="verification_pending")
        return dict(relations=["r"], batch="batch-001", issues={"r": "verification_pending"})

    t.investigate_papers = read
    result = await t.execute("investigate_papers", Read(reason="精读"), batch_keys=[("A", "B")])
    assert result["gain"]["effective"] == 0
    assert result["gain"]["low_yield"] == 1
    assert not result["gain"]["new_support"]
    assert result["items"][0]["verification"] == {"unverified": 1}

@pytest.mark.asyncio
async def test_rejected_alternate_keeps_existing_evidence_and_surfaces_attempt(tmp_path):
    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.reasons["A"] = "首轮"
    t.focus("A")
    t.edges["r"] = dict(target_id="A", id="B", relation_id="r")
    attach(t, [position("1")], [judgment("1")])
    old = t.rows["r"]
    original_positions = t.positions()

    contexts = [position("1")]
    items = await verify_citations([judgment("1")], contexts,
                                   AsyncMock(return_value={"items": [verdict("1", "reject")]}),
                                   target="VoiceFlow", citing="Later", profile={})
    path = t.folder / "batch-002" / "scholar_citing_desc.jsonl"
    path.parent.mkdir()
    row = dict(Paper_Title="Later", Citation_Evidence=contexts, Citation_Descriptions=items,
               Citation_Impact={}, location_status="citation_not_located",
               analysis_status="verification_rejected")
    path.write_text(json.dumps(row), encoding="utf-8")
    t.try_alternate = AsyncMock(return_value=dict(batch="batch-002",
                                                  issues={"r": "verification_rejected"}))
    result = await t.execute("investigate_papers", Read(reason="换版本", alternate_relation="r"),
                             batch_keys=[("A", "B")])
    assert t.rows["r"] is old and t.positions() == original_positions
    assert result["items"][0]["verification"] == {"rejected": 1}
    assert result["batch"] == "batch-002"


@pytest.mark.asyncio
async def test_verifier_can_restore_explicit_praise_in_baseline_description():
    quote = "F5-TTS [1]: A state-of-the-art speech-only TTS model."
    contexts = [dict(position("1"), sentence=quote, text=quote)]
    initial = dict(judgment("1"), sentence=quote, purpose="背景综述", impact="弱",
                   sentiment="中性", contribution=None, summary="将 F5-TTS 列为语音合成基线。")
    ask = AsyncMock(return_value={"items": [
        verdict("1", "revise", sentiment="正面", summary="称 F5-TTS 为领先的语音合成模型。"),
    ]})
    items = await verify_citations([initial], contexts, ask, target="F5-TTS", citing="Later",
                                   profile={"contributions": []})
    assert items[0]["sentiment"] == "正面"
    assert items[0]["purpose"] == "背景综述"
    assert items[0]["impact"] == "弱"
    assert "state-of-the-art" in ask.call_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("purpose", ["背景综述", "方法采用"])
async def test_joint_praise_does_not_require_adoption(tmp_path, purpose):
    quote = ("To this end, one efficient and powerful solution is to use low-bit deep neural "
             "network (DNN) quantization techniques [11, 12, 13, 14].")
    contexts = [dict(position("11"), sentence=quote, text=quote, expanded_text=quote,
                     paragraph_id="p1")]
    initial = dict(judgment("11"), sentence=quote, purpose="其他", impact="未知",
                   sentiment="未决", contribution=None)
    correction = dict(purpose=purpose, impact="未知" if purpose == "背景综述" else "强",
                      sentiment="正面", contribution=None,
                      summary="将包含目标工作的低比特量化技术共同称为高效且强大的解决方案。")
    ask = AsyncMock(return_value={"items": [verdict("11", "revise", **correction)]})
    items = await verify_citations([initial], contexts, ask, target="Language model compression",
                                   citing="Mixed Precision DNN Quantization", profile={"contributions": []})
    assert items[0]["sentiment"] == "正面"
    assert items[0]["impact"] == "未知"
    assert items[0]["purpose"] == ("背景综述" if purpose == "背景综述" else "其他")
    assert relation_summary(items)["positive_evidence_ids"] == ["11"]
    t = runtime(tmp_path)
    t.task.citation_checks["G1"].uses = ["明确正面评价", "方法采用"]
    assert attach(t, contexts, items) == "supported"
    support = evidence_by_goal(t)["G1"]["works"]["A"]["support"]
    assert support["明确正面评价"]["papers"] == 1
    assert support["方法采用"]["papers"] == 0
    assert t.effective() == {"B"}
    assert eligible_relations(t) == {"r": ["r@batch-001:11"]}

    classified = await classify(
        [dict(contexts[0])], AsyncMock(return_value={"items": [
            dict(correction, evidence_id="11", needs_more_context=False, reason=""),
        ]}), "Mixed Precision DNN Quantization", {}, {"contributions": []}, "")
    assert classified[0]["sentiment"] == "正面"
    assert classified[0]["impact"] == "未知"


@pytest.mark.parametrize("purpose,tone,allowed", [
    ("方法采用", "中性", True), ("方法扩展", "中性", True), ("资源复用", "中性", True),
    ("评测协议", "中性", True), ("实验比较", "中性", True), ("背景综述", "正面", True),
    ("背景综述", "中性", False), ("简要提及", "中性", False), ("方法采用", "负面", False),
    ("实验比较", "未决", False), ("论据支撑", "中性", False),
])
def test_scholar_citation_policy(tmp_path, purpose, tone, allowed):
    t = runtime(tmp_path)
    attach(t, [position("1")], [dict(judgment("1"), purpose=purpose, sentiment=tone)])
    assert bool(eligible_relations(t)) == allowed


@pytest.mark.asyncio
async def test_scholar_relations_stay_scoped_through_export(tmp_path, monkeypatch):
    from pathlib import Path
    from citationclaw.agent.synthesis import synthesize
    from citationclaw.core import scholar_investigation as scholars

    t = runtime(tmp_path)
    t.selected = ["A"]
    t.schedule["active"] = "A"
    people = [dict(name="Example Researcher", affiliation="Test University", h_index=40),
              dict(name="Citation Candidate", affiliation="Test University", citation_count=3000),
              dict(name="Pinyin Match", affiliation="Test University"),
              dict(name="Below Threshold", h_index=39, citation_count=2999)]
    monkeypatch.setattr(scholars.AcademicRegistry, "match_author", lambda self, a:
                        [dict(match_method="pinyin", match_status="possible")] if a["name"]=="Pinyin Match" else [])
    for rid, use in enumerate(["资源复用", "背景综述", "方法采用", "实验比较", "方法扩展", "方法采用"], 1):
        rid = str(rid)
        pos = position("a")
        if rid == "3":
            pos["analysis_status"] = "verification_pending"
        if rid == "5":
            pos["verification"] = {"status":"rejected"}
        t.versions[rid] = "b"
        t.rows[rid] = dict(Target_Paper_ID="A", Citing_Paper_ID=rid, Citation_Relation_ID=rid,
                           Is_Self_Citation=rid=="6", Paper_Title="Paper "+rid,
                           Citation_Evidence=[pos, position("b")],
                           Citation_Descriptions=[dict(judgment("a"), purpose=use),
                                                  dict(judgment("b"), purpose="背景综述")])
        t.records[rid] = dict(relation_id=rid, metadata=dict(authors=people), self_citation={})
        t.choices["A", rid] = "agent"
    assert eligible_relations(t) == {"1":["1@b:a"], "4":["4@b:a"]}
    candidates = t.candidates()
    assert {c["name"] for c in candidates} == {a["name"] for a in people[:3]}
    assert all(c["relations"] == ["1","4"] for c in t.pending_scholars())
    first = candidates[0]
    evidence = [dict(url="https://example.edu",title="profile",snippet="ACM Fellow")]
    t.profiles[first["key"]] = dict(first, verification_status="verified", identity_verified=True,
        identity_evidence=evidence, identity_reason="official", cached=False,
        honors=[dict(title="ACM Fellow",status="verified",reason="official",evidence=evidence)])
    search = AsyncMock()
    monkeypatch.setattr(scholars,"investigate",search)
    findings = await synthesize(t, None, dict(stop="round_limit"), limited=True)
    assert [x["relation"] for x in findings["renowned_citation_cases"]["A"]["papers"]] == ["1","4"]
    t.freeze = lambda choices: []
    t.config.dashboard_skip_citing_analysis = False
    async def export(skill, config, **kwargs):
        if skill == "phase4_export":
            Path(kwargs["excel_output"]).touch()
    t.executor._run_skill = export
    await t.generate_report()
    search.assert_not_awaited()
    assert [rid for rid,row in t.rows.items() if row["Formated Renowned Scholar"]] == ["1","4"]
    stats = json.loads((t.output/"phase4"/"stats.json").read_text(encoding="utf8"))
    assert stats["diversity"]["counts"] == {"Fellow":1}


@pytest.mark.asyncio
async def test_purpose_only_correction_keeps_citation_without_praise():
    from citationclaw.core.citation_impact import RULES
    quote = "VoiceFlow [1] uses rectified flow matching to boost sampling efficiency."
    contexts = [dict(position("1"), sentence=quote, text=quote)]
    initial = dict(judgment("1"), sentence=quote, purpose="背景综述", impact="弱",
                   sentiment="正面", contribution=None, summary="VoiceFlow 提升了采样效率。")
    ask = AsyncMock(return_value={"items": [
        verdict("1", "revise", sentiment="中性", summary="VoiceFlow 采用整流流匹配，旨在提升采样效率。")
    ]})
    items = await verify_citations([initial], contexts, ask, target="VoiceFlow", citing="Later",
                                   profile={"contributions": []})
    assert all("to boost sampling efficiency" in prompt for prompt in (RULES, ask.call_args.args[0]))
    assert items[0]["sentiment"] == "中性" and "旨在" in items[0]["summary"]
    assert (items[0]["purpose"], items[0]["impact"]) == ("背景综述", "弱")
    assert not relation_summary(items)["positive_evidence_ids"]
