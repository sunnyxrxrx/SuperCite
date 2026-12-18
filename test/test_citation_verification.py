import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from citationclaw.agent.budget import Budget, active
from citationclaw.agent.goal_evidence import evidence_by_goal
from citationclaw.agent.scholar_evidence import positive_relations
from citationclaw.agent.state import Read, TOOLS
from citationclaw.agent.supervisor import Supervisor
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
    assert not positive_relations(t)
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
    assert len(positive_relations(t)["r"]) == 1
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
