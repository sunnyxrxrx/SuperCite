import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import json
from types import SimpleNamespace

import pytest
from citationclaw.app.config_manager import AppConfig
from citationclaw.config.prompt_loader import PromptLoader
from citationclaw.skills.base import SkillContext
from citationclaw.skills.phase3_citation_extract import CitationExtractSkill


def test_skill_name():
    skill = CitationExtractSkill()
    assert skill.name == "phase3_citation_extract"


def test_read_jsonl(tmp_path):
    import json
    skill = CitationExtractSkill()
    jsonl_file = tmp_path / "test.jsonl"
    jsonl_file.write_text(
        json.dumps({"title": "Paper A"}) + "\n" +
        json.dumps({"title": "Paper B"}) + "\n"
    )
    papers = skill._read_jsonl(jsonl_file)
    assert len(papers) == 2
    assert papers[0]["title"] == "Paper A"


def test_has_run_method():
    skill = CitationExtractSkill()
    assert hasattr(skill, "run")
    assert callable(skill.run)


@pytest.fixture
def fake_extractor(monkeypatch):
    import openai
    from citationclaw.core import http_utils

    def setup(*responses):
        prompts = []
        responses = iter(responses)

        async def create(**kwargs):
            prompts.append(kwargs["messages"][0]["content"])
            response = next(responses)
            return SimpleNamespace(choices=[
                SimpleNamespace(message=SimpleNamespace(content=json.dumps(response))),
            ])

        async def close():
            pass

        monkeypatch.setattr(http_utils, "make_async_client", lambda **kwargs: None)
        monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kwargs: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close,
        ))
        return prompts
    return setup


@pytest.mark.asyncio
async def test_matched_prompt_rejects_wrong_number_in_same_block(fake_extractor):
    wrong = "FastSpeech2 [1] introduces a variance adaptor."
    right = "Phoneme-level features are more informative [22], [32], [33]."
    ref = "[33] C. Du and K. Yu. Target prosody paper. 2021."
    second = "We reuse the public dataset described in [33]."
    prompts = fake_extractor(
        {"items": [{"paragraph_id": "P2", "citation_key": "[33]", "sentence": wrong},
                   {"paragraph_id": "P3", "citation_key": "[33]", "sentence": second}]},
        {"reviews": [{"paragraph_id": "P3", "verdict": "accept", "summary": "复用数据集",
                      "purpose": "资源复用", "sentiment": "中性"}]},
        {"items": [{"paragraph_id": "P2", "citation_key": "[33]", "sentence": right}]},
        {"reviews": [{"paragraph_id": "P2", "verdict": "accept", "summary": "引用作品支持该论述",
                      "purpose": "论据支撑", "sentiment": "中性"}]},
        {"items": [
            {"evidence_id": "P2", "is_citation": True, "faithful": True, "issues": [],
             "verdict": "pass", "reason": "原句确实引用目标作品"},
            {"evidence_id": "P3", "is_citation": True, "faithful": True, "issues": [],
             "verdict": "pass", "reason": "原句确实引用目标作品"},
        ]},
    )
    result = await CitationExtractSkill()._llm_extract(
        SkillContext(config=AppConfig(), log=lambda _: None), PromptLoader(), "mock",
        "Citing work", "Target prosody paper", [
            {"section": "References", "text": ref,
             "match_type": "matched_reference", "citation_key": "[33]"},
            {"section": "Body", "text": f"{wrong} {right}", "match_type": "direct"},
            {"section": "Method", "text": second, "match_type": "direct"},
        ],
    )
    assert [item["sentence"] for item in result] == [right, second]
    assert [item["purpose"] for item in result] == ["论据支撑", "资源复用"]
    assert len(prompts) == 5
    assert ref in prompts[0] and "不用重新找条目" in prompts[0]
    assert "本轮待处理的段落编号】P2\n" in prompts[2]
    assert "原句的数字标记未包含目标 [33]" in prompts[2]
    assert "复核一条引用证据" in prompts[4]
    assert all(item["verification"]["status"] == "verified" for item in result)


@pytest.mark.asyncio
async def test_star_uses_reference_search_and_reviewer_if_entry_is_uncertain(fake_extractor):
    sentence = "Du et al. proposed the described prosody model."
    ref = "C. Du and K. Yu. Target prosody paper. 2021."
    extract = {"ref_entry": ref, "items": [
        {"paragraph_id": "P2", "citation_key": "Du et al.", "sentence": sentence},
    ]}
    prompts = fake_extractor(
        extract, {"reviews": [{"paragraph_id": "P2", "verdict": "reject"}]},
        extract, {"reviews": [{"paragraph_id": "P2", "verdict": "accept", "summary": "介绍目标方法",
                               "purpose": "背景综述", "sentiment": "中性"}]},
        {"items": [{"evidence_id": "P2", "is_citation": True, "faithful": True, "issues": [],
                    "verdict": "pass", "reason": "原句通过作者年份引用目标作品"}]},
    )
    result = await CitationExtractSkill()._llm_extract(
        SkillContext(config=AppConfig(), log=lambda _: None), PromptLoader(), "mock",
        "Citing work", "Target prosody paper", [
            {"section": "References", "text": ref, "match_type": "ref_entry"},
            {"section": "Body", "text": sentence, "match_type": "direct"},
        ],
    )
    assert result[0]["sentence"] == sentence
    assert result[0]["purpose"] == "背景综述"
    assert len(prompts) == 5
    assert "先根据目标题目" in prompts[0] and ref in prompts[0]
    assert "必须同时通过" in prompts[1]
    assert "复核一条引用证据" in prompts[4]


@pytest.mark.asyncio
async def test_retry_missing_target_paragraph_and_reject_wrong_paragraph_id(fake_extractor):
    first = "We use [33] as a baseline."
    second = "We use the noise setting from [33]."
    prompts = fake_extractor(
        {"items": [{"paragraph_id": "P2", "citation_key": "[33]", "sentence": second}]},
        {"items": [{"paragraph_id": "P2", "citation_key": "[33]", "sentence": first},
                   {"paragraph_id": "P3", "citation_key": "[33]", "sentence": second}]},
        {"reviews": [{"paragraph_id": "P2", "verdict": "accept", "summary": "将目标方法用作基线",
                      "purpose": "实验比较", "sentiment": "中性"},
                     {"paragraph_id": "P3", "verdict": "reject", "reason": "该段语义不充分"}]},
        {"items": []},
        {"items": [{"evidence_id": "P2", "is_citation": True, "faithful": True, "issues": [],
                    "verdict": "pass", "reason": "原句确实使用目标方法作基线"}]},
    )
    result = await CitationExtractSkill()._llm_extract(
        SkillContext(config=AppConfig(), log=lambda _: None), PromptLoader(), "mock",
        "Citing work", "Target paper", [
            {"section": "References", "text": "[33] Target paper.",
             "match_type": "matched_reference", "citation_key": "[33]"},
            {"section": "Experiments", "text": first, "match_type": "direct"},
            {"section": "Experiments", "text": second, "match_type": "direct"},
        ],
    )
    assert [row["paragraph_id"] for row in result] == ["P2"]
    assert "原句不在所标段落中" in prompts[1] and "请检查是否漏摘" in prompts[1]
    assert len(prompts) == 5 and "复核一条引用证据" in prompts[4]
    assert result[0]["verification"]["status"] == "verified"


@pytest.mark.parametrize("quote,key,expected", [
    ("Wang et al. (2020a) proposed it.", "Wang, 2020a", True),
    ("Several works (Jones, 2019; Wang et al., 2020a).", "Wang, 2020a", True),
    ("Wang et al. (2020b) proposed it.", "Wang, 2020a", False),
    ("We follow [22,32,33].", "[33]", True),
    ("We follow [32–34].", "[33]", True),
    ("We follow [133].", "[33]", False),
])
def test_sentence_must_contain_the_target_marker(quote, key, expected):
    assert CitationExtractSkill._has_citation_key(quote, key) is expected


@pytest.mark.asyncio
async def test_old_description_cannot_bypass_new_extraction(tmp_path):
    from citationclaw.core.citing_description_cache import CitingDescriptionCache
    from citationclaw.skills.phase3_citation_extract import _EXTRACTION_SOURCE

    cache = CitingDescriptionCache(tmp_path / "cache.json")
    key = ("link", "Citing work", "Target work")
    await cache.update(*key, "Old extraction", source="pdf")
    assert cache.get(*key, required_source=_EXTRACTION_SOURCE) is None
    items = [{"paragraph_id": "P2", "purpose": "资源复用"}, {"paragraph_id": "P3", "purpose": "评测协议"}]
    await cache.update(*key, "Checked extraction", source=_EXTRACTION_SOURCE, paragraphs=items)
    await cache.flush()
    cache = CitingDescriptionCache(tmp_path / "cache.json")
    assert cache.get(*key, required_source=_EXTRACTION_SOURCE) == "Checked extraction"
    assert cache.get_paragraphs(*key) == items


@pytest.mark.asyncio
async def test_legacy_extraction_drops_items_rejected_by_verifier(fake_extractor):
    sentence = "We use [33] as a baseline."
    prompts = fake_extractor(
        {"items": [{"paragraph_id": "P2", "citation_key": "[33]", "sentence": sentence}]},
        {"reviews": [{"paragraph_id": "P2", "verdict": "accept", "summary": "将目标方法用作基线",
                      "purpose": "实验比较", "sentiment": "中性"}]},
        {"items": [{"evidence_id": "P2", "is_citation": False, "faithful": False,
                    "issues": ["not_a_citation"], "verdict": "reject",
                    "reason": "该编号并非指向目标作品。"}]},
    )
    result = await CitationExtractSkill()._llm_extract(
        SkillContext(config=AppConfig(), log=lambda _: None), PromptLoader(), "mock",
        "Citing work", "Target paper", [
            {"section": "References", "text": "[33] Target paper.",
             "match_type": "matched_reference", "citation_key": "[33]"},
            {"section": "Body", "text": sentence, "match_type": "direct"},
        ],
    )
    assert result == []
    assert len(prompts) == 3 and "复核一条引用证据" in prompts[2]


@pytest.mark.asyncio
async def test_legacy_extraction_drops_items_rejected_by_verifier(fake_extractor):
    sentence = "We use [33] as a baseline."
    prompts = fake_extractor(
        {"items": [{"paragraph_id": "P2", "citation_key": "[33]", "sentence": sentence}]},
        {"reviews": [{"paragraph_id": "P2", "verdict": "accept", "summary": "将目标方法用作基线",
                      "purpose": "实验比较", "sentiment": "中性"}]},
        {"items": [{"evidence_id": "P2", "is_citation": False, "faithful": False,
                    "issues": ["not_a_citation"], "verdict": "reject",
                    "reason": "该编号并非指向目标作品。"}]},
    )
    result = await CitationExtractSkill()._llm_extract(
        SkillContext(config=AppConfig(), log=lambda _: None), PromptLoader(), "mock",
        "Citing work", "Target paper", [
            {"section": "References", "text": "[33] Target paper.",
             "match_type": "matched_reference", "citation_key": "[33]"},
            {"section": "Body", "text": sentence, "match_type": "direct"},
        ],
    )
    assert result == []
    assert len(prompts) == 3 and "复核一条引用证据" in prompts[2]
