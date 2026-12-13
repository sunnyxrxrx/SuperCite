import asyncio
import json

from scripts.replay_citation_impact import aggregate, check_attribution, judge, numeric_array, prepare, report


def test_attribution_without_rewriting_model_response(tmp_path):
    rows, _ = sample(tmp_path)
    first, second = rows
    first["new"] = answer("E1", impact="弱", contribution=None)
    second["new"] = answer("E2", purpose="资源复用", impact="中", contribution=None)
    for row in rows:
        check_attribution(row)
    assert first["new"]["purpose"] == "背景综述"
    assert first["raw_answer"]["purpose"] == "方法采用"
    assert second["new"]["impact"] == "未知"
    assert second["raw_answer"]["impact"] == "中"


def test_author_year_conflict(tmp_path):
    row = sample(tmp_path)[0][0]
    row["new"] = answer("E1")
    row["evidence"].update(citation_key="Chen, 2020", sentence="Chen and Yang, 2020",
                           ref_entry="Lu Chen and Kai Yu. 2020. Speech. Yang Liu. 2021. Summary.")
    check_attribution(row)
    assert row["new"]["sentiment"] == "未决"


def test_array_is_not_a_citation():
    row = dict(citation_key="[4]", sentence="We use [1×, 2×] rates and [2, 2, 4, 4, 4] layers.")
    assert numeric_array(row)
    row["sentence"] += " See [4]."
    assert not numeric_array(row)
    row["sentence"] = "Prior work [2, 3, 4] studies speech."
    assert not numeric_array(row)


def sample(tmp_path):
    profile = tmp_path / "phase1_5"
    profile.mkdir()
    (profile / "profiles.json").write_text("{}")
    paper = dict(Citation_Relation_ID="a::b", Target_Paper_ID="a", Citing_Paper_ID="b",
                 Paper_Title="Citing", Citing_Paper="Target", Citation_Descriptions=[],
                 Citation_Evidence=[])
    for i in ("E1", "E2", "E3"):
        paper["Citation_Evidence"].append(dict(
            evidence_id=i, sentence="We use ABC [1].", citation_key="[1]", section="Method",
            text="We use ABC [1].", expanded_text="More. We use ABC [1].", reference_match="confirmed",
            analysis_status="insufficient_context" if i == "E3" else "completed"))
        if i != "E3":
            paper["Citation_Descriptions"].append(dict(evidence_id=i, purpose="其他", sentiment="中性"))
    source = tmp_path / "input.jsonl"
    source.write_text(json.dumps(paper))
    groups, _ = prepare(source, tmp_path)
    return groups["a::b", "main"], groups["a::b", "retry"]


def answer(eid, **kw):
    return dict(dict(evidence_id=eid, purpose="方法采用", impact="强", sentiment="负面",
                     summary="指出局限并改进", contribution="ABC", needs_more_context=False, reason=""), **kw)


def test_local_retry_and_aggregation(tmp_path):
    rows, retry = sample(tmp_path)
    assert len(rows) == 2 and len(retry) == 1 and not rows[0]["profile"]["contributions"]
    rows[0]["profile"]["contributions"] = [dict(type="model", name="ABC")]
    calls = []

    async def ask(prompt):
        body = json.loads(prompt.splitlines()[-1])
        calls.append(body)
        if len(calls) == 1:
            assert "citing_abstract" not in body and "old" not in body
            assert body["evidence"][0]["entities"][0]["ambiguous"]
            return dict(items=[answer("E1"), answer("E2", needs_more_context=True)])
        assert [r["id"] for r in body["evidence"]] == ["E2"]
        assert body["citing_abstract"] == "abstract"
        return dict(items=[answer("E2", impact="弱", sentiment="正面", purpose="背景综述")])

    asyncio.run(judge(rows, "abstract", ask))
    assert len(calls) == 2
    rel = aggregate(rows)
    assert rel["impact"] == "强" and rel["sentiment"] == "混合"
    assert rel["by_sentiment"]["正面"] == ["E2"]
    report(rows, tmp_path)
    assert "明确肯定" in (tmp_path / "summary.md").read_text(encoding="utf8")


def test_partial_failure_and_timeout(tmp_path):
    rows, retry = sample(tmp_path)

    async def ask(prompt):
        return dict(items=[answer("E1"), answer("E2"), answer("E2")])

    async def fail(prompt):
        raise TimeoutError()

    asyncio.run(judge(rows, None, ask))
    assert rows[0]["new"] and not rows[1]["new"]
    asyncio.run(judge(retry, None, fail))
    assert retry[0]["attempts"][0]["reason"] == "TimeoutError"
    assert aggregate(retry)["impact"] == "未知"


def test_unknown_stops_after_one_expansion(tmp_path):
    _, rows = sample(tmp_path)

    async def ask(prompt):
        return dict(items=[answer("E3", needs_more_context=True, impact="未知", sentiment="未决")])

    asyncio.run(judge(rows, None, ask))
    assert len(rows[0]["attempts"]) == 2
    assert rows[0]["attempts"][-1]["status"] == "unresolved"
