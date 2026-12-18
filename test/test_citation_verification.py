import asyncio
import json
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from citationclaw.core import citation_verification as cv
from citationclaw.core import citation_impact


SENTENCE = (
    "First, we reformulate the deterministic outputs of a flowmatching based model into "
    "probabilistic sequences, where F5-TTS [7] is adopted as the backbone for our modifications."
)
CONTEXT = (
    "However, integrating RL into the NAR architectures remains challenging due to fundamental "
    "structural divergences from LLMs. Current research shows no successful cases of RL integration "
    "in NAR based TTS systems, indicating that this challenge still awaits viable research solutions. "
    "In this paper, we introduce F5R-TTS which is a novel TTS system adapting GRPO to flow-matching "
    "models through two key innovations. First, we reformulate the deterministic outputs of a "
    "flowmatching based model into probabilistic sequences, where F5-TTS [7] is adopted as the "
    "backbone for our modifications. This reformulation enables seamless integration of RL algorithms "
    "in the subsequent phase."
)


def example_item():
    return {
        "evidence_id": "E002",
        "summary": "明确将F5-TTS作为骨干模型，在其基础上把确定性输出重构为概率序列以接入强化学习，属于实际采用目标模型。",
        "purpose": "方法采用",
        "impact": "强",
        "sentiment": "中性",
        "contribution": None,
        "reason": "原文明确以 F5-TTS 为骨干",
        "sentence": SENTENCE,
        "section": "Method",
        "page": 4,
        "citation_key": "[7]",
        "paragraph_id": "E002",
    }


def example_context():
    return {
        "evidence_id": "E002",
        "sentence": SENTENCE,
        "text": CHARACTER + " " + CONTEXT,
        "expanded_text": CHARACTER + " " + CONTEXT,
        "section": "Method",
        "page": 4,
        "citation_key": "[7]",
    }


CHARACTER = "In this paper"


def test_example_claim_passes_against_quote_and_context():
    item = example_item()
    context = example_context()
    prompts = []

    async def ask(prompt):
        prompts.append(prompt)
        body = json.loads(prompt.splitlines()[-1])
        case = body["items"][0]
        assert case["target"] == "F5-TTS" and case["citing"].startswith("F5R-TTS")
        assert case["quote"] == SENTENCE and "deterministic outputs" in case["context"]
        assert case["claim"]["summary"].startswith("明确将F5-TTS")
        return {"items": [{
            "evidence_id": "E002", "is_citation": True, "faithful": True, "issues": [],
            "verdict": "pass", "reason": "原句明确以 F5-TTS 为骨干并基于其修改，结论忠实。",
        }]}

    verdicts = asyncio.run(cv.verify_items(
        [item], [context], ask, target="F5-TTS", citing="F5R-TTS"))
    kept, rejected = cv.apply_verdicts([item], verdicts)
    assert len(prompts) == 1 and not rejected and len(kept) == 1
    assert kept[0]["summary"] == item["summary"]
    assert kept[0]["verification"]["status"] == "verified"
    assert kept[0]["verification"]["version"] == cv.VERIFIER_VERSION
    assert kept[0]["verification"]["is_citation"] is True
    assert kept[0]["verification"]["faithful"] is True


def test_reject_drops_item_and_marks_context():
    item = example_item()
    context = {"evidence_id": "E002", "sentence": "We use [2, 3, 4] layers.",
               "text": "We use [2, 3, 4] layers in the encoder."}
    item["sentence"] = context["sentence"]

    async def ask(prompt):
        return {"items": [{
            "evidence_id": "E002", "is_citation": False, "faithful": False,
            "issues": ["not_a_citation"], "verdict": "reject",
            "reason": "原句中的数字是模型层数，不是对目标作品的引用。",
        }]}

    verdicts = asyncio.run(cv.verify_items([item], [context], ask))
    kept, rejected = cv.apply_verdicts([item], verdicts)
    assert kept == [] and rejected[0]["verification"]["status"] == "rejected"
    cv.sync_contexts([context], kept, rejected)
    assert context["analysis_status"] == "verification_rejected"
    assert context["verification"]["verdict"] == "reject"


def test_revise_updates_claim_and_keeps_original():
    item = {
        "evidence_id": "E001", "summary": "实际采用目标方法。", "purpose": "方法采用",
        "impact": "强", "sentiment": "正面", "contribution": None,
    }
    context = {"evidence_id": "E001", "sentence": "F5-TTS [7] is also a NAR model.",
               "text": "SimpleSpeech [30] and F5-TTS [7] are also NAR-based models."}

    async def ask(prompt):
        return {"items": [{
            "evidence_id": "E001", "is_citation": True, "faithful": False,
            "issues": ["overclaim", "label_mismatch"], "verdict": "revise",
            "reason": "原句仅并列介绍同期模型，未实际使用或正面评价。",
            "corrected": {
                "summary": "将F5-TTS与其它工作并列为同期非自回归模型，属背景介绍。",
                "purpose": "背景综述", "impact": "弱", "sentiment": "中性",
            },
        }]}

    verdicts = asyncio.run(cv.verify_items([item], [context], ask))
    kept, rejected = cv.apply_verdicts([item], verdicts)
    assert not rejected and len(kept) == 1
    revised = kept[0]
    assert revised["purpose"] == "背景综述" and revised["impact"] == "弱"
    assert revised["verification"]["status"] == "revised"
    assert revised["verification"]["original"]["summary"] == "实际采用目标方法。"
    assert revised["verification"]["issues"] == ["overclaim", "label_mismatch"]


def test_invalid_verifier_output_is_retried_then_marked_unverified():
    item = example_item()
    context = example_context()
    calls = []

    async def flaky(prompt):
        calls.append(prompt)
        if len(calls) == 1:
            return {"items": [{"evidence_id": "E002", "verdict": "pass"}]}  # 缺少必填字段
        return {"items": [{
            "evidence_id": "E002", "is_citation": True, "faithful": True, "issues": [],
            "verdict": "pass", "reason": "复核通过",
        }]}

    verdicts = asyncio.run(cv.verify_items([item], [context], flaky, attempts=2))
    assert len(calls) == 2 and verdicts["E002"]["verdict"] == "pass"

    async def always_fail(prompt):
        raise TimeoutError("verifier timeout")

    verdicts = asyncio.run(cv.verify_items([item], [context], always_fail, attempts=1))
    kept, rejected = cv.apply_verdicts([item], verdicts)
    assert len(kept) == 1 and kept[0]["summary"] == item["summary"]
    assert kept[0]["verification"]["status"] == "unverified"
    assert not rejected


def test_invalid_corrected_label_cannot_pass():
    item = example_item()
    context = example_context()

    async def ask(prompt):
        return {"items": [{
            "evidence_id": "E002", "is_citation": True, "faithful": False,
            "issues": ["label_mismatch"], "verdict": "revise", "reason": "改标签",
            "corrected": {"purpose": "不存在的用途"},
        }]}

    verdicts = asyncio.run(cv.verify_items([item], [context], ask, attempts=1))
    assert verdicts == {}
    kept, _ = cv.apply_verdicts([item], verdicts)
    assert kept[0]["verification"]["status"] == "unverified"


def test_needs_verification_versioning():
    assert cv.needs_verification({"evidence_id": "E1"}) is True
    assert cv.needs_verification({"verification": {"version": "old", "status": "verified"}}) is True
    assert cv.needs_verification({
        "verification": {"version": cv.VERIFIER_VERSION, "status": "verified"}}) is False
    assert cv.needs_verification({
        "verification": {"version": cv.VERIFIER_VERSION, "status": "unverified"}}) is True


def test_classify_runs_independent_verifier_on_all_evidence():
    rows = [
        dict(evidence_id="E1", citation_key="[7]", section="Method", page=4,
             sentence=SENTENCE, text=CONTEXT, expanded_text=CONTEXT,
             reference_match="confirmed"),
        dict(evidence_id="E2", citation_key="[7]", section="Intro", page=1,
             sentence="We use [2, 3, 4] layers.",
             text="We use [2, 3, 4] layers in the encoder.", expanded_text="We use [2, 3, 4] layers.",
             reference_match="confirmed"),
    ]
    prompts = []

    async def ask(prompt, temperature):
        prompts.append(prompt)
        if "分析施引论文如何引用目标作品" in prompt:
            return {"items": [
                {"evidence_id": "E1", "purpose": "方法采用", "impact": "强", "sentiment": "中性",
                 "summary": "以F5-TTS为骨干进行修改。", "contribution": None,
                 "needs_more_context": False, "reason": ""},
                {"evidence_id": "E2", "purpose": "其他", "impact": "弱", "sentiment": "中性",
                 "summary": "提到编号。", "contribution": None,
                 "needs_more_context": False, "reason": ""},
            ]}
        assert "复核一条引用证据" in prompt
        payload = json.loads(prompt.splitlines()[-1])
        assert {x["evidence_id"] for x in payload["items"]} == {"E1", "E2"}
        return {"items": [
            {"evidence_id": "E1", "is_citation": True, "faithful": True, "issues": [],
             "verdict": "pass", "reason": "原句确实以F5-TTS为骨干。"},
            {"evidence_id": "E2", "is_citation": False, "faithful": False,
             "issues": ["not_a_citation"], "verdict": "reject",
             "reason": "数字是网络层数，不是引用目标。"},
        ]}

    found = asyncio.run(citation_impact.classify(
        rows, ask, "F5R-TTS", "F5-TTS", {"contributions": []}, None))
    assert [x["evidence_id"] for x in found] == ["E1"]
    assert found[0]["verification"]["status"] == "verified"
    assert rows[1]["analysis_status"] == "verification_rejected"
    assert len(prompts) == 2


def test_classify_routes_review_to_dedicated_verifier():
    rows = [dict(evidence_id="E1", citation_key="[7]", section="Method", page=4,
                 sentence=SENTENCE, text=CONTEXT, expanded_text=CONTEXT,
                 reference_match="confirmed")]
    calls = {"ask": 0, "verify": 0}

    async def ask(prompt, temperature):
        calls["ask"] += 1
        assert "复核一条引用证据" not in prompt
        return {"items": [
            {"evidence_id": "E1", "purpose": "方法采用", "impact": "强", "sentiment": "中性",
             "summary": "以F5-TTS为骨干进行修改。", "contribution": None,
             "needs_more_context": False, "reason": ""},
        ]}

    async def verify(prompt):
        calls["verify"] += 1
        assert "复核一条引用证据" in prompt
        return {"items": [{
            "evidence_id": "E1", "is_citation": True, "faithful": True, "issues": [],
            "verdict": "pass", "reason": "原句确实以F5-TTS为骨干。",
        }]}

    found = asyncio.run(citation_impact.classify(
        rows, ask, "F5R-TTS", "F5-TTS", {"contributions": []}, None, verifier=verify))
    assert len(found) == 1 and found[0]["verification"]["status"] == "verified"
    assert calls == {"ask": 1, "verify": 1}


def test_classify_routes_review_to_dedicated_verifier():
    rows = [dict(evidence_id="E1", citation_key="[7]", section="Method", page=4,
                 sentence=SENTENCE, text=CONTEXT, expanded_text=CONTEXT,
                 reference_match="confirmed")]
    calls = {"ask": 0, "verify": 0}

    async def ask(prompt, temperature):
        calls["ask"] += 1
        assert "复核一条引用证据" not in prompt
        return {"items": [
            {"evidence_id": "E1", "purpose": "方法采用", "impact": "强", "sentiment": "中性",
             "summary": "以F5-TTS为骨干进行修改。", "contribution": None,
             "needs_more_context": False, "reason": ""},
        ]}

    async def verify(prompt):
        calls["verify"] += 1
        assert "复核一条引用证据" in prompt
        return {"items": [{
            "evidence_id": "E1", "is_citation": True, "faithful": True, "issues": [],
            "verdict": "pass", "reason": "原句确实以F5-TTS为骨干。",
        }]}

    found = asyncio.run(citation_impact.classify(
        rows, ask, "F5R-TTS", "F5-TTS", {"contributions": []}, None, verifier=verify))
    assert len(found) == 1 and found[0]["verification"]["status"] == "verified"
    assert calls == {"ask": 1, "verify": 1}
