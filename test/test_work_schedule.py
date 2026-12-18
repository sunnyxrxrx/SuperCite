from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from citationclaw.agent.state import PlanInvestigation, Task, Read
from citationclaw.agent.runtime import Runtime
from citationclaw.agent.supervisor import Supervisor
from citationclaw.core.investigation_planner import PlannerConfig


def runtime(path):
    task = Task(
        name="Kai Yu",
        goals=["采用", "正评"],
        citation_checks={"G1": {"uses": ["方法采用", "方法扩展"]}, "G2": {"uses": ["明确正面评价"]}},
        coverage_topics=["语音", "对话"],
        preferred_works=["VoiceFlow", "UniCATS"],
        paper_limit=30,
        target_limit=5,
        rounds=40,
    )
    t = Runtime(
        SimpleNamespace(log_manager=SimpleNamespace(info=lambda x: None), should_cancel=False),
        SimpleNamespace(max_citing_papers=100),
        path,
        PlannerConfig(),
        task,
        fresh=True,
        sequential=True,
    )
    for k, name in zip("ABCD", ["VoiceFlow", "UniCATS", "ASR", "DST"]):
        t.cards[k] = t.works[k] = dict(title=name)
    return t


def plan(ids="ABCD"):
    return PlanInvestigation(
        reason="首轮",
        works=[
            dict(target_id=k, reason=k, topics=["对话" if k == "D" else "语音"], goal_ids=["G1", "G2"])
            for k in ids
        ],
    )


def test_first_pass(tmp_path):
    t = runtime(tmp_path)
    with pytest.raises(ValueError):
        t.make_plan(plan("ACD"), 39)
    t.task.paper_limit = 10
    assert [x["trial"] for x in t.make_plan(plan(), 39)["plan"]] == [3, 3, 2, 2]
    t.task.paper_limit = 30
    assert t.make_plan(plan(), 39, True)["extra_budget"] == 10
    t.reasons["A"] = "选择"
    t.focus("A")
    t.queue = list("abcdefgh")
    assert len(t.work_room(t.queue, 30)) == 5
    t.schedule["first_reads"].append("A")
    assert t.work_room(t.queue, 29) == []
    assert t.work_available(29) == ["start_work"]


def test_resume_switch(tmp_path):
    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.schedule["first_reads"] = list("ABCD")
    for k in "ABCD":
        t.reasons[k] = k
        t.focus(k)
        t.queue = [k + "1"]
        t.edges[k + "1"] = dict(target_id=k, id=k + "1", relation_id=k + "1")
        t.schedule["no_support_batches"] = 2 if k == "A" else 0
    t.store_active()
    Supervisor(t, None, "").checkpoint()
    u = runtime(tmp_path)
    Supervisor(u, None, "")
    u.focus("A")
    assert u.queue == ["A1"] and u.schedule["no_support_batches"] == 2
    with pytest.raises(ValueError):
        u.batch_keys(Read(reason="无新线索", target_id="A", goal_ids=["G1"]))
    u.focus("B")
    assert u.queue == ["B1"] and u.schedule["no_support_batches"] == 0
    assert not u.schedule["revisited"]


@pytest.mark.asyncio
async def test_rejected_read_switches_to_legal_work(tmp_path):
    from citationclaw.agent.decision import Model

    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.schedule["first_reads"] = list("ABCD")
    t.reasons.update(A="试读 VoiceFlow", B="试读 UniCATS")
    t.focus("B")
    t.queue = ["B1"]
    t.edges["B1"] = dict(target_id="B", id="b")
    t.focus("A")
    t.schedule["no_support_batches"] = 2
    calls = []

    async def request(policy, context, names):
        calls.append(context.get("correction"))
        assert "A" not in context["read_options"]
        schema = next(x["function"] for x in Model.tool_schemas(context, names)
                      if x["function"]["name"] == "investigate_papers")
        assert schema["parameters"]["properties"]["target_id"]["enum"] == ["B"]
        assert context["work_scope"]["works"]["A"]["leads"] == []
        return dict(tool="investigate_papers", arguments=dict(
            target_id="A" if len(calls) == 1 else "B", reason="验证方法采用", count=1,
            goal_ids=["G1"], expected_gain="找到采用正文",
        ))

    sup = Supervisor(t, SimpleNamespace(request=request), "")
    scope = t.work_context(20)
    scope["works"]["A"]["leads"] = [dict(relation_id="voiceflow++", tried=True)]
    name, action, _ = await sup.choose(dict(remaining_rounds=20, work_scope=scope))
    assert name == "investigate_papers" and action.target_id == "B"
    assert calls[0] is None and "read_options" in calls[1]
    assert t.schedule["active"] == "B"
    assert scope["works"]["A"]["leads"][0]["tried"]


def test_gain(tmp_path):
    t = runtime(tmp_path)
    t.schedule["active"] = "A"
    t.selected = ["A"]

    def add(n, purpose, contribution=""):
        before = t.support_keys()
        t.versions[n] = "b"
        t.rows[n] = dict(
            Target_Paper_ID="A",
            Citing_Paper_ID=n,
            Citation_Evidence=[
                dict(
                    evidence_id="E1",
                    sentence="text",
                    analysis_status="completed",
                    reference_match="confirmed",
                )
            ],
            Citation_Descriptions=[
                dict(
                    evidence_id="E1",
                    purpose=purpose,
                    impact="弱",
                    sentiment="正面",
                    contribution=contribution,
                )
            ],
        )
        return t.support_keys() - before

    assert add("1", "背景综述")
    assert not add("2", "背景综述")
    assert not add("3", "方法采用")
    assert add("4", "方法采用", "模型")
    assert add("5", "方法采用", "模型")
    assert not add("5", "方法采用", "模型")


def test_technical_failure_and_alternate(tmp_path):
    import asyncio

    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.reasons["A"] = "试读"
    t.focus("A")
    t.edges["a"] = dict(
        target_id="A", id="a", relation_id="a", ranking_signals={"exact_contribution": True}
    )
    t.rows["a"] = dict(Target_Paper_ID="A", Citing_Paper_ID="a", location_status="pdf_unavailable")
    t.investigate_papers = AsyncMock(return_value=dict(relations=["a"], batch="1", issues=[]))
    t.describe = lambda r: {}
    result = asyncio.run(t.execute("investigate_papers", Read(reason="试读"), batch_keys=[("A", "a")]))
    assert result["gain"]["low_yield"] == 0
    assert result["gain"]["failures"] == 1 and t.slots() == 30
    assert not t.alternate_candidates(30)
    t.schedule["first_reads"] = list("ABCD")
    assert t.alternate_candidates(30) == ["a"]
    t.try_alternate = AsyncMock(return_value={})
    result = asyncio.run(t.execute("investigate_papers", Read(reason="换版本", alternate_relation="a")))
    assert result["gain"]["failures"] == 1 and not t.alternate_candidates(30)
    assert t.comparison(30)["A"]["leads"][0]["tried"]


def test_exception_is_one_specific_relation(tmp_path):
    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.schedule["first_reads"] = list("ABCD")
    t.selected = ["A"]
    t.focus("A")
    t.schedule["no_support_batches"] = 2
    t.queue = ["a", "b"]
    t.edges["a"] = dict(
        target_id="A", id="a", relation_id="a", ranking_signals={"exact_contribution": True}
    )
    t.store_active()
    action = Read(
        reason="比其他候选更具体",
        target_id="A",
        goal_ids=["G1"],
        expected_gain="验证方法采用",
        lead="点名扩展",
        based_on=["a"],
    )
    assert t.batch_keys(action) == [("A", "a")]
    t.schedule["used_leads"].append("点名扩展")
    with pytest.raises(ValueError):
        t.batch_keys(action)
    t.edges["a"]["ranking_signals"]["exact_contribution"] = False
    assert not t.work_room(t.queue, 29)


def test_unfinished_trial_cannot_finish_or_add(tmp_path):
    from citationclaw.agent.state import Finish

    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    supervisor = Supervisor(t, None, "")
    with pytest.raises(ValueError, match="试读"):
        supervisor.validate(
            "finish_investigation",
            Finish(
                reason="结束",
                goals={"G1": "未知", "G2": "未知"},
                unresolved=["未查"],
                stop_reason="low_expected_gain",
            ),
        )
    with pytest.raises(ValueError, match="试读"):
        t.make_plan(plan("A"), 25)


def test_finish_reasons_and_direction_coverage(tmp_path):
    from citationclaw.agent.state import Finish

    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.schedule["first_reads"] = list("ABCD")
    t.selected = list("ABCD")
    t.reasons = {k: k for k in t.selected}
    t.versions["b"] = "1"
    t.rows["b"] = dict(
        Target_Paper_ID="B",
        Citing_Paper_ID="b",
        Citation_Evidence=[
            dict(
                evidence_id="ev",
                sentence="text",
                analysis_status="completed",
                reference_match="confirmed",
            )
        ],
        Citation_Descriptions=[dict(evidence_id="ev", impact="弱", purpose="背景综述")],
    )
    assert t.uncovered() == ["对话"]
    t.focus("B")
    t.queue = ["unread"]
    t.queue_card = lambda rid: dict(relation_id=rid)
    t.edges["unread"] = dict(target_id="B", id="unread")
    t.pending_scholars = lambda target=None: []
    supervisor = Supervisor(t, None, "")

    def stop(reason):
        return supervisor.validate(
            "finish_investigation",
            Finish(
                reason="测试",
                goals={"G1": "未知", "G2": "未知"},
                unresolved=["未查"],
                stop_reason=reason,
            ),
        )

    for reason in (
        "goals_covered",
        "candidate_pool_exhausted",
        "low_expected_gain",
        "reading_budget_exhausted",
    ):
        with pytest.raises(ValueError):
            stop(reason)
    with pytest.raises(ValueError, match=r"低收益：B.*调用一次 close_work"):
        stop("low_expected_gain")
    t.schedule["no_support_batches"] = 2
    assert stop("low_expected_gain")
    t.task.paper_limit = 1
    assert stop("reading_budget_exhausted")


@pytest.mark.asyncio
async def test_discovery_reuses_same_topic_labels_for_preference(tmp_path, monkeypatch):
    from citationclaw.agent import candidates

    t = runtime(tmp_path)
    t.works.clear()
    t.cards.clear()
    t.task.required_topics = ["语音合成"]
    t.task.preferences = ["语音合成"]
    papers = [
        dict(openalex_id="W10", title="Speech synthesis", year=2024),
        dict(openalex_id="W11", title="Other", year=2024),
    ]
    monkeypatch.setattr(candidates, "discover_scholar", AsyncMock(return_value=({}, papers)))

    async def label(works, direction, config, cache, *, log):
        assert direction == "语音合成"
        for paper, value in zip(works, [2, 0], strict=True):
            paper["direction_label"] = value

    screen = AsyncMock(side_effect=label)
    monkeypatch.setattr(candidates, "screen", screen)
    await candidates.discover(t, "")
    screen.assert_awaited_once()
    assert t.cards["W10"]["topic_match"] == 2
    assert "W11" not in t.works and t.filters[-1]["reason"] == "required"
