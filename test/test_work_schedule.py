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


def test_new_scholar_candidates_can_follow_an_existing_batch(tmp_path, monkeypatch):
    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.reasons.update({k:k for k in "ABCD"})
    t.schedule["first_reads"] = list("ABCD")
    t.focus("A")
    people = [dict(key=str(i), name=f"Author {i}", relations=["r"]) for i in range(7)]
    t.candidates = lambda: people
    monkeypatch.setattr("citationclaw.agent.work_schedule.eligible_relations",
                        lambda runtime, target: {"r": ["cite"]} if target == "A" else {})
    first = t.pending_scholars()
    assert [p["key"] for p in first] == list("01234")
    t.profiles.update({p["key"]:dict(verification_status="pending") for p in first})
    t.schedule["scholar_batches"] = {"A": {"candidates": first}}
    for p in first:
        p["status"] = "pending"
    assert [p["key"] for p in t.pending_scholars()] == ["5", "6"]
    t.slots = lambda: 0
    assert t.work_available(2) == ["finish_investigation", "verify_scholars"]
    assert t.work_available(1) == ["finish_investigation"]
    assert t.comparison(2)["A"]["scholars_not_searched"] == ["Author 5", "Author 6"]


def test_resume_switch(tmp_path):
    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.schedule["first_reads"] = list("ABCD")
    for k in "ABCD":
        t.reasons[k] = k
        t.focus(k)
        t.queue = [k + "1"]
        t.edges[k + "1"] = dict(target_id=k, id=k + "1", relation_id=k + "1")
        t.schedule["no_support_batches"] = 3 if k == "A" else 0
    t.store_active()
    Supervisor(t, None, "").checkpoint()
    u = runtime(tmp_path)
    Supervisor(u, None, "")
    u.focus("A")
    assert u.queue == ["A1"] and u.schedule["no_support_batches"] == 3
    with pytest.raises(ValueError, match="不能常规追加"):
        u.batch_keys(Read(reason="无新线索", target_id="A", goal_ids=["G1"],
                          relation_ids=["A1"]))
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
        assert "count" not in schema["parameters"]["properties"]
        assert "relation_ids" in schema["parameters"]["properties"]
        assert context["work_scope"]["works"]["A"]["leads"] == []
        return dict(tool="investigate_papers", arguments=dict(
            target_id="A" if len(calls) == 1 else "B", reason="验证方法采用", relation_ids=["B1"],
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


@pytest.mark.asyncio
async def test_read_window_rolls_over_without_dropping_unselected_papers(tmp_path):
    t = runtime(tmp_path)
    t.make_plan(plan(), 39, True)
    t.reasons["A"] = "试读 VoiceFlow"
    t.focus("A")
    t.queue = [f"A{i}" for i in range(1, 16)]
    t.edges.update({
        rid: dict(relation_id=rid, target_id="A", id=rid.lower(), title=rid)
        for rid in t.queue
    })
    t.edges["B1"] = dict(relation_id="B1", target_id="B", id="b1")
    t.pool[3][("A", "a6")] = {"metadata": {"abstract": "Compares the target protocol."}}

    def window():
        return t.comparison(30)["A"]["next_candidates"]

    assert [c["relation_id"] for c in window()] == [f"A{i}" for i in range(1, 11)]
    assert window()[5]["abstract_excerpt"] == "Compares the target protocol."
    selected = ["A8", "A6", "A4", "A2", "A1"]
    for invalid in ([], ["A1"], selected + ["A3"], selected[:-1] + ["A2"],
                    selected[:-1] + ["A11"], selected[:-1] + ["B1"]):
        with pytest.raises(ValueError):
            t.batch_keys(Read(reason="试读", target_id="A", relation_ids=invalid))
    assert len(t.queue) == 15

    action = Read(reason="试读", target_id="A", relation_ids=selected)
    keys = [("A", rid.lower()) for rid in reversed(selected)]
    assert t.batch_keys(action) == keys
    t.investigate_papers = AsyncMock(return_value=dict(relations=[], batch="1", issues=["not located"]))
    await t.execute("investigate_papers", action, batch_keys=keys)
    t.investigate_papers.assert_awaited_once_with(dict.fromkeys(keys, "agent"))
    assert [c["relation_id"] for c in window()] == [
        f"A{i}" for i in (3, 5, 7, 9, 10, 11, 12, 13, 14, 15)
    ]

    t.schedule["first_reads"] = list("ABCD")
    action = Read(reason="追加", target_id="A", relation_ids=["A15", "A5"],
                  goal_ids=["G1"], expected_gain="核查采用")
    assert t.batch_keys(action) == [("A", "a5"), ("A", "a15")]
    with pytest.raises(ValueError, match="换版本"):
        t.batch_keys(action.model_copy(update={"alternate_relation": "A1"}))


def test_read_window_disabled_reads_queue_in_order(tmp_path):
    t = runtime(tmp_path)
    t.config.read_window_enabled = False
    t.make_plan(plan(), 39, True)
    t.reasons["A"] = "试读 VoiceFlow"
    t.focus("A")
    t.queue = [f"A{i}" for i in range(1, 16)]
    t.edges.update({
        rid: dict(relation_id=rid, target_id="A", id=rid.lower(), title=rid)
        for rid in t.queue
    })
    t.pool[3][("A", "a1")] = {"metadata": {"abstract": "Compares the target protocol."}}

    work = t.comparison(30)["A"]
    assert work["readable"] == 5 and not work["next_candidates"]
    action = Read(reason="试读", target_id="A", count=2, goal_ids=["G1"], expected_gain="核实采用")
    assert t.batch_keys(action) == [("A", rid.lower()) for rid in t.queue[:5]]
    t.schedule["first_reads"] = list("ABCD")
    work = t.comparison(30)["A"]
    assert work["readable"] == 10 and not work["next_candidates"]
    assert t.batch_keys(action) == [("A", rid.lower()) for rid in t.queue[:2]]
    with pytest.raises(ValueError, match="relation_ids"):
        t.batch_keys(action.model_copy(update={"relation_ids": ["A3"]}))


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
    t.reasons["A"] = "已试读"
    t.focus("A")
    t.schedule["no_support_batches"] = 2
    t.queue = ["a", "b"]
    t.edges["a"] = dict(
        target_id="A", id="a", relation_id="a", ranking_signals={"exact_contribution": False}
    )
    t.edges["b"] = dict(target_id="A", id="b", relation_id="b")
    ordinary = Read(reason="查原方法", target_id="A", goal_ids=["G1"],
                    expected_gain="验证方法采用", relation_ids=["b"])
    work = t.comparison(29)["A"]
    assert work["readable"] == 2 and work["low_yield_lead"] is None
    assert [c["relation_id"] for c in work["next_candidates"]] == ["a", "b"]
    assert t.batch_keys(ordinary) == [("A", "b")]

    t.schedule["no_support_batches"] = 3
    assert t.comparison(29)["A"]["readable"] == 0
    with pytest.raises(ValueError, match="不能常规追加"):
        t.batch_keys(ordinary)
    t.edges["a"]["ranking_signals"]["exact_contribution"] = True
    t.store_active()
    work = t.comparison(29)["A"]
    assert work["readable"] == 1 and work["low_yield_lead"] == "a"
    action = Read(
        reason="比其他候选更具体",
        target_id="A",
        goal_ids=["G1"],
        expected_gain="验证方法采用",
        lead="点名扩展",
        based_on=["a"],
        relation_ids=["a"],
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
    t.pending_scholars = lambda target=None, candidates=None: []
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
        "reading_budget_exhausted",
    ):
        with pytest.raises(ValueError):
            stop(reason)
    assert "investigate_papers" in t.work_available(t.task.rounds)
    assert "finish_investigation" in t.work_available(t.task.rounds)
    assert stop("low_expected_gain")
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


@pytest.mark.asyncio
async def test_homepage_anchors_are_optional_without_fields(tmp_path, monkeypatch):
    from citationclaw.agent import candidates
    from citationclaw.core import author_homepage

    t = runtime(tmp_path)
    t.cards.clear()
    t.works.clear()
    t.task.homepage = "https://example.edu/rui-wang"
    t.task.institution = ""
    profile = dict(url=t.task.homepage, published_name="Rui Wang", institution="Shanghai Jiao Tong University",
                   orcid="", titles=["Translation methods", "Machine translation", "Early paper"])
    extract = AsyncMock(return_value=profile)
    monkeypatch.setattr(author_homepage, "homepage_profile", extract)

    def work(wid, title, aid):
        return dict(openalex_id=wid, title=title, year=2024, target_author_index=0,
                    authors=[dict(name="Rui Wang", openalex_id=aid)])

    works = [
        work("W10", "Translation methods", "A1"),
        work("W11", "Machine translation", "A1"),
        work("W12", "Related work omitted from homepage", "A1"),
        work("W13", "Liver diseases", "A2"),
        work("W14", "Early paper", None),
    ]
    search = AsyncMock(return_value=({}, works))
    monkeypatch.setattr(candidates, "discover_scholar", search)
    result = await candidates.discover(t, "")
    assert search.await_args.args[3:5] == ("Rui Wang", "Shanghai Jiao Tong University")
    assert result["total"] == 5 and "W13" in t.works
    assert result["identity_warning"]
    assert t.works["W12"]["identity_match"] == "homepage_author_id"
    assert t.works["W14"]["identity_match"] == "homepage_publication"
    assert t.author["homepage_evidence"]["matched"] == 4


def test_overall_plan_accepts_four_shared_directions_and_explains_excess(tmp_path):
    t = runtime(tmp_path)
    t.task.coverage_topics = []
    t.task.overall_impact = True
    action = plan()
    for item, topic in zip(action.works, ("语音合成", "语音识别", "机器翻译", "对话"), strict=True):
        item.topics = [topic]
    assert len(t.make_plan(action, 39)["plan"]) == 4

    action.works[0].topics.append("零样本声音克隆")
    with pytest.raises(ValueError, match=r"实际提交了 5 个.*works\[\]\.topics.*零样本声音克隆"):
        t.make_plan(action, 39)

@pytest.mark.asyncio
async def test_bio_and_task_joint_screen(tmp_path, monkeypatch):
    import json
    import openai
    from citationclaw.agent import candidates
    from citationclaw.core import author_homepage, byline_search

    t = runtime(tmp_path)
    t.works.clear()
    t.cards.clear()
    t.cache = tmp_path
    t.task.homepage = "https://example.edu/rui"
    t.task.institution = "SJTU"
    t.task.identity_fields = ["fallback"]
    t.task.preferences = ["Medicine"]
    t.task.target_years = [2024, 2024]
    t.config.openai_api_key = "mock"
    t.config.openai_base_url = "https://example.org"
    t.config.openai_model = "mock"
    body = "Kai Yu studies NLP."
    monkeypatch.setattr(author_homepage, "read_page", AsyncMock(return_value=(t.task.homepage, body)))
    calls = []
    async def create(**kwargs):
        payload = json.loads(kwargs["messages"][1]["content"])
        calls.append(payload)
        if len(calls) == 1:
            data = dict(matches_owner=True, interests=[dict(field="NLP", quote=body),
                        dict(field="Medicine", quote=body), dict(field="Physics", quote="Physics")])
        else:
            assert "NLP" in kwargs["messages"][0]["content"] and "Medicine" in kwargs["messages"][0]["content"]
            scores = [(1,2),(1,2),(0,1),(2,1),(1,2),(2,0)] if len(calls)==2 else [(2,0),(1,2),(0,1)]
            data = dict(labels={str(i):dict(identity=a, topic_match=b) for i,(a,b) in enumerate(scores,1)})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(data)))])
    client = AsyncMock()
    client.chat.completions.create = create
    client.__aenter__.return_value = client
    client.base_url = "https://example.org"
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: client)
    for module in (author_homepage, byline_search):
        monkeypatch.setattr(module, "make_async_client", lambda **kw: None)
    papers = [dict(openalex_id=f"W{i}", title=title, year=2024 if i<7 else 2020,
                   abstract="abstract" if i!=5 else "") for i,title in enumerate(
        ["Clinical NLP","Uncertain","Liver","Other NLP","No abstract","Translation","Old"],1)]
    monkeypatch.setattr(candidates, "discover_scholar", AsyncMock(return_value=({}, papers)))
    result = await candidates.discover(t, "")
    assert result["direction_source"] == "homepage" and result["direction_fields"] == ["NLP"]
    assert t.author["homepage_evidence"]["matched"] == 0
    assert len(calls)==3 and len(calls[1])==6
    assert [x["title"] for x in calls[2]] == ["Clinical NLP","Uncertain","Other NLP"]
    assert set(t.cards)=={"W1","W4","W6"}
    assert [x["id"] for x in result["overview"]]==["W1"]
    assert result["reserve"]==2 and result["excluded_by_reason"]=={"identity":3,"year":1}
    assert t.cards["W4"]["identity"]==2 and t.cards["W4"]["reserve"]


@pytest.mark.asyncio
async def test_broken_homepage_uses_explicit_identity_and_deduplicates(tmp_path, monkeypatch):
    from citationclaw.agent import candidates
    from citationclaw.core import author_homepage
    t = runtime(tmp_path)
    t.works.clear()
    t.cards.clear()
    t.task.institution = "SJTU"
    t.task.homepage = "https://example.edu"
    t.task.identity_fields = ["NLP"]
    t.task.required_topics = ["nlp"]
    monkeypatch.setattr(author_homepage, "homepage_profile", AsyncMock(side_effect=TimeoutError))
    papers = [dict(openalex_id="W1",title="Ambiguous",year=2024)]
    monkeypatch.setattr(candidates, "discover_scholar", AsyncMock(return_value=({}, papers)))
    async def screen(works, direction, *args, **kw):
        assert direction == "NLP"
        works[0]["direction_label"] = 1
    monkeypatch.setattr(candidates, "screen", screen)
    result = await candidates.discover(t, "")
    assert result["direction_source"] == "user" and result["total"] == 0
    assert t.filters[0]["labels"] == {"identity":1, "required":1}
