from unittest.mock import AsyncMock

import pytest

from citationclaw.agent.reader import render_report
from citationclaw.agent.synthesis import GLOBAL, PAPER, compose, summarize


@pytest.mark.asyncio
async def test_many_supported_claims_are_kept_without_retry():
    model = AsyncMock()
    groups = {"impact": 7, "scholar": 8}
    model.request.return_value = {
        group: [dict(heading=f"发现{i}", text=f"{group} {i}", refs=[f"C{i}"]) for i in range(size)]
        for group, size in groups.items()
    }
    claims, errors = await summarize(
        model, {}, {f"C{i}" for i in range(8)}, prompt=GLOBAL,
        section_check=lambda section, refs: section in groups, required=groups)
    assert errors == 0
    assert len(claims) == 15
    model.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_report_synthesizes_separate_claims_and_keeps_case_links(tmp_path):
    person = dict(name="Example Researcher", title="Speech Lab Director", category="领域知名学者",
                  honors=[], field_reason="Leads a related research group.", identity_evidence=[])
    praise = dict(short="E001", title="A long citing paper title", sentiment="正面", purpose="背景综述",
                  impact="弱", quote="The design is efficient.", context="", summary="肯定其设计效率。",
                  source_locator={})
    adoption = dict(praise, short="E002", contribution="解码器", sentiment="中性", purpose="方法采用",
                    quote="We use the decoder.", summary="将解码器用于后续实验。")
    adoption2 = dict(adoption, short="E003", quote="We also used it in the final run.",
                     summary="最终实验也沿用了解码器。")
    paper = dict(id="P1", title=praise["title"], refs=["praise", "adoption", "adoption2"], scholars=["A"],
                 scholar_refs={"A": ["praise", "adoption", "adoption2"]}, tags=["明确正评", "方法采用"], group="重点")
    unknown = dict(id="P2", title="Unavailable paper", refs=[], scholars=[], tags=[], group="用途未知")
    work = dict(title="Work One", summary=None, contributions=[], topics=[], counts={}, effective=1, unknown=1,
                papers=[paper, unknown], scholar_candidates=[dict(name=person["name"], status="verified")])
    data = dict(works={"W1": work}, scholars={"A": person},
                evidence={"praise": praise, "adoption": adoption, "adoption2": adoption2},
                refs={"E001": "praise", "E002": "adoption", "E003": "adoption2"},
                task=dict(goals=[], name="Target", source="openalex"),
                stats=dict(candidates=1, selected=1, collected=None, relations=2, documents=2, effective=1,
                           passages=3, scholars=1, categories={"领域知名学者": 1}, unknown=1),
                stop="Done", unprocessed=None, skipped={})
    model = AsyncMock()
    model.request.side_effect = [
        dict(positive=[dict(text="后续论文肯定了设计效率。", refs=["E002"])],
             scholar=[dict(text="该团队将解码器用于实验。", refs=["E002"])], other=[]),
        dict(inheritance=[dict(text="后续实验使用了解码器。", refs=["E002"])],
             positive=[dict(text="后续论文肯定了设计效率。", refs=["E001"])],
             scholar=[dict(text="该团队将解码器用于实验。", refs=["E002"])], other=[]),
        dict(impact={"方法采用": dict(text="解码器被用于后续研究。", refs=["E002"]),
                     "明确正面评价": dict(text="后续论文肯定了设计效率。", refs=["E001"])},
             scholar={"领域知名学者": dict(lead="经核验学者参与的论文既肯定设计效率，", text="也在实验中使用了解码器。", refs=["E001", "E002"])}),
    ]

    await compose(data, model)
    calls = model.request.await_args_list
    assert [c.args[0] for c in calls] == [PAPER, PAPER, GLOBAL]
    assert calls[0].args[1]["allowed_refs"] == {"positive": ["E001"], "scholar": ["E002", "E003"]}
    byline = [{"name": person["name"], "title": person["title"], "reason": person["field_reason"]}]
    assert calls[0].args[1]["evidence"][0]["verified_byline"] == byline
    assert calls[-1].args[1]["scholar_findings"]["领域知名学者"][0]["authors"] == [person["name"]]
    assert calls[1].args[1]["missing_evidence"]["groups"][0]["refs"] == ["E002", "E003"]
    assert calls[-1].args[1]["uses_by_purpose"]["方法采用"][0]["id"] == "E002"
    assert work["inheritance_summary"][0]["refs"] == ["adoption"]
    assert work["positive_summary"][0]["refs"] == ["praise"]
    assert work["scholar_summary"][0]["refs"] == ["adoption"]
    assert data["scholar_overview"][0]["refs"] == ["praise", "adoption"]

    html = render_report(tmp_path, data, tmp_path).read_text(encoding="utf-8")
    assert "<strong>方法采用</strong>" in html
    assert "后续实验使用了解码器。" in html
    assert "后续论文肯定了设计效率。" in html
    summary = html.split("<h3>知名学者的实质引用或正向评价</h3>", 1)[1].split("</section>", 1)[0]
    assert data["scholar_overview"][0]["text"] in summary
    assert person["name"] not in summary
    assert "<b>Example Researcher</b><small>Speech Lab Director</small>" in html
    assert 'href="#paper-E001" title="A long citing paper title">论文</a>' in html
    assert 'title="A long citing paper title">A long citing paper title</a>' in html
    assert html.index("<summary>明确正面评价案例") < html.index("<h4>知名学者参与的实质性引用")
    cases = html.split("<summary>知名学者参与的实质性引用案例", 1)[1].split("</details>", 1)[0]
    assert cases.count(person["name"]) == 1
    assert cases.count('class="case-card"') == 1
    assert '<details class="case-panel"><summary>知名学者参与的实质性引用案例' in html
    assert cases.count("<p>") == 1
    assert 'href="#E002"' in cases and 'href="#E003"' in cases
    details = html.index("<h4>逐篇施引论文详细分析</h4>")
    assert details < html.index("<summary>重点引用") < html.index("<summary>用途未知")
    assert '<details class="group"><summary>重点引用' in html
    assert "署名作者核验范围" not in html
    token_start = html.index('<section id="s5"><h2><i>05</i>Token 综合用量')
    appendix_start = html.index('<section id="s6"><h2><i>06</i>附录与核查')
    assert html.index('<section id="s4">') < token_start < appendix_start
    assert '<div id="token-slot" hidden></div>' in html[token_start:appendix_start]
    assert "部分模型综合未完成" not in html

    work["positive_summary"] = []
    praise["sentiment"] = "中性"
    html = render_report(tmp_path, data, tmp_path).read_text(encoding="utf-8")
    assert "<h4>明确正面评价</h4>" not in html
    assert "<h4>知名学者参与的实质性引用</h4>" in html

    praise["sentiment"] = "正面"
    work["scholar_summary"] = []
    paper["scholar_refs"] = {}
    html = render_report(tmp_path, data, tmp_path).read_text(encoding="utf-8")
    assert "<h4>明确正面评价</h4>" in html
    assert "<h4>知名学者参与的实质性引用</h4>" not in html


@pytest.mark.asyncio
async def test_missing_extension_is_not_covered_by_adoption():
    model = AsyncMock()
    model.request.return_value = dict(inheritance=[dict(text="沿用骨干。", refs=["E003"])])
    coverage = [dict(purpose="方法扩展", refs=["E002"]), dict(purpose="方法采用", refs=["E003"])]
    result, errors = await summarize(model, {}, {"E002", "E003"}, coverage=coverage,
                                     section_check=lambda section, refs: section == "inheritance")
    assert errors == 1 and len(result) == 1
    assert model.request.await_count == 2
    assert model.request.await_args.args[1]["missing_evidence"]["groups"] == coverage[:1]


@pytest.mark.asyncio
async def test_impact_only_can_select_evidence():
    from citationclaw.agent.synthesis import summarize_impact
    model = AsyncMock()
    adoption = dict(text="使用了解码器。", refs=["E1"])
    praise = dict(text="肯定解码器的性能。", refs=["E1"])
    model.request.side_effect = [
        dict(impact={"方法采用": adoption, "明确正面评价": dict(text="错引中性材料。", refs=["E2"])}),
        dict(impact={"明确正面评价": praise, "方法采用": adoption}),
    ]
    evidence = {i: dict(short=f"E{i}", purpose="方法采用", sentiment="正面" if i==1 else "中性",
                        impact="中", summary="使用解码器", quote="") for i in (1, 2)}
    works = {"A": dict(title="甲", papers=[dict(title="施引", refs=[1, 2])])}
    items, scholars, failed = await summarize_impact(dict(task=dict(goals=[]), works=works, evidence=evidence), model)
    assert not failed and not scholars
    assert [i["heading"] for i in items] == ["方法采用", "明确正面评价"]
    assert [i["refs"] for i in items] == [[1], [1]]
    assert model.request.await_count == 2
    assert "scholar_findings" not in model.request.await_args.args[1]


@pytest.mark.asyncio
async def test_purpose_retry_missing_group():
    from citationclaw.agent.synthesis import summarize_impact
    model = AsyncMock()
    comparison = dict(text="列为基线。", refs=["E1"])
    model.request.side_effect = [
        dict(impact={"实验比较": comparison}),
        dict(impact={"实验比较": comparison, "评测协议复用": dict(text="复用评测流程。", refs=["E2"])}),
    ]
    works = {"A": dict(title="甲", papers=[dict(title="施引", refs=[1, 2, 3, 4])])}
    evidence = {i: dict(short=f"E{i}", purpose=p, sentiment="中性", impact="中", summary="判读", quote="")
                for i,p in enumerate(["实验比较","评测协议","背景综述","研究启发"],1)}
    items, _, failed = await summarize_impact(dict(task=dict(goals=[]), works=works, evidence=evidence), model)
    assert not failed and [i["heading"] for i in items] == ["实验比较", "评测协议复用"]
    assert model.request.await_args.args[1]["missing_sections"] == ["评测协议复用"]


@pytest.mark.asyncio
async def test_joint_methods_requires_both_purposes():
    from citationclaw.agent.synthesis import summarize_impact
    model = AsyncMock()
    model.request.side_effect = [
        {"impact": {"方法采用与扩展": dict(text="直接微调。", refs=["E1"])}},
        {"impact": {"方法采用与扩展": dict(text="直接微调与改造。", refs=["E1", "E2"])}},
    ]
    works = {"A": dict(title="甲", papers=[dict(title="施引", refs=[1, 2])])}
    evidence = {i: dict(short=f"E{i}", purpose=p, sentiment="中性", impact="强", summary="判读", quote="")
                for i, p in enumerate(["方法采用", "方法扩展"], 1)}
    items, _, failed = await summarize_impact(dict(task=dict(goals=[]), works=works, evidence=evidence), model)
    assert not failed and items == [dict(heading="方法采用与扩展", text="直接微调与改造。", refs=[1, 2])]
    assert model.request.await_count == 2


@pytest.mark.asyncio
async def test_praise_includes_each_supported_work():
    from citationclaw.agent.synthesis import summarize_impact
    model = AsyncMock()
    model.request.side_effect = [
        {"impact": {"明确正面评价": dict(text="甲", refs=["E1"])}},
        {"impact": {"明确正面评价": dict(text="甲和乙", refs=["E1", "E2"])}},
    ]
    works = {i: dict(title=str(i), papers=[dict(title="施引", refs=[i])]) for i in (1, 2, 3)}
    evidence = {i: dict(short=f"E{i}", purpose="背景综述", sentiment="正面" if i<3 else "中性",
                        impact="弱", summary="判读", quote="") for i in works}
    items, _, failed = await summarize_impact(dict(task=dict(goals=[]), works=works, evidence=evidence),
                                               model, praise_only=True)
    assert not failed and items[0]["refs"] == [1, 2]
    assert model.request.await_count == 2


def test_target_links_are_safe_and_specific():
    from citationclaw.agent.reader import work_link_filter
    link = work_link_filter({"a": dict(title="VoiceFlow: TTS")}, {"a": "01"})
    text = str(link("使用 VoiceFlow 的方法，VoiceFlowX <script>"))
    assert text.count('href="#w01"') == 1 and '<strong>VoiceFlow</strong>' in text
    assert "&lt;script&gt;" in text


@pytest.mark.asyncio
async def test_scholar_tiers_and_shared_authorship():
    from citationclaw.agent.synthesis import summarize_impact
    a, b = "权威荣誉学者", "领域知名学者"
    data = dict(works={"w": dict(title="Target", papers=[dict(title="Hidden citing title",
                refs=["r", "s"], scholars=["A", "B"], scholar_refs={"A": ["r"], "B": ["r","s"]})])},
                task=dict(name="Target author"), refs={"E1":"r","E2":"s"},
                scholars={"A": dict(name="Alice", category=a), "B": dict(name="Bob", category=b)},
                evidence={k: dict(short=f"E{i}", quote="quote", summary="summary",
                                  purpose="背景综述", sentiment="正面") for i,k in enumerate(["r","s"],1)})
    model = AsyncMock()
    def reply(key):
        return dict(scholar={b:dict(lead="乙组。",text="乙。",refs=["E2"]),
                             a:dict(lead="甲组。",text="甲。",refs=[key])})
    model.request.side_effect = [reply("E2"),reply("E1")]
    _, groups, failed = await summarize_impact(data, model, scholars_only=True)
    assert not failed and model.request.await_count == 2
    assert [(i["heading"],i["refs"]) for i in groups] == [(a,["r"]),(b,["s"])]
    payload=model.request.await_args.args[1]
    assert "Hidden citing title" not in str(payload)
    assert payload["scholar_findings"][b][0]["authors"] == ["Bob"]


def test_titles_are_scoped_to_cited_byline():
    from citationclaw.agent.synthesis import add_scholar_titles
    tier = "权威荣誉学者"
    people = {k:dict(category=tier, name="A Smith", title=t) for k,t in
              [("a","IEEE Fellow、其他荣誉"), ("b","国家优秀青年科学基金")]}
    data = dict(scholars=people, works={"w":dict(papers=[dict(scholar_refs={"a":["r"],"b":["s"]})])})
    claim = dict(heading=tier, refs=["r"], text="A Smith 参与。A Smith。")
    assert add_scholar_titles(data, claim)["text"] == "IEEE Fellow A Smith 参与。A Smith。"
    assert add_scholar_titles(data, dict(claim,refs=["s"]))["text"].startswith("国家优秀青年科学基金获得者 A Smith")
    assert add_scholar_titles(data, dict(claim,refs=["r","s"]))["text"] == claim["text"]
