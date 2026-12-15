"""Offline evidence fixtures; model responses here are simulated, never live results."""
import asyncio
import hashlib
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock
from types import SimpleNamespace as NS

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citationclaw.app.config_manager import AppConfig
from citationclaw.core.evidence_audit import enrich_evidence, EVIDENCE_FIELDS
from citationclaw.core.citation_identity import merge_descriptions
from citationclaw.core.work_citation_report import build_work_analyses, build_topic_analyses, render_work_analyses
from citationclaw.core.dashboard_generator import DashboardGenerator
from citationclaw.core.citing_description_cache import CitingDescriptionCache
from citationclaw.skills.base import SkillContext
from citationclaw.skills.phase4_citation_extract import CitationExtractSkill


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.mark.parametrize("purpose,sentiment,include,reason", [
    ("背景综述", "正面", False, "background_only"),
    ("实验比较", "负面", False, "negative_or_limitation"),
    ("实验比较", "正面", False, "comparison_is_not_endorsement"),
    ("方法采用", "中性", True, None),
    ("方法扩展", "正面", True, None),
    ("论据支撑", "正面", True, None),
    ("资源复用", "中性", True, None),
])
def test_purpose_attitude_and_admission_stay_distinct(purpose, sentiment, include, reason):
    item = enrich_evidence({"purpose": purpose, "sentiment": sentiment}, verified=True)
    assert item["purpose"] == purpose
    assert item["sentiment"] == sentiment
    assert item["verification_status"] == "verified"
    assert item["include_in_positive_findings"] is include
    assert item["exclusion_reason"] == reason


def test_unverified_and_self_citations_cannot_be_promoted():
    item = enrich_evidence({"purpose": "方法采用", "sentiment": "正面"})
    assert not item["include_in_positive_findings"]
    assert item["exclusion_reason"] == "verification_incomplete"
    excluded = enrich_evidence({"purpose": "方法采用", "sentiment": "正面", "include_in_positive_findings": False, "exclusion_reason": "self_citation"}, verified=True)
    assert not excluded["include_in_positive_findings"]
    assert excluded["exclusion_reason"] == "self_citation"


def test_provenance_unknowns_and_normalized_quote_are_honest():
    quote = CitationExtractSkill._original_quote("We use cross-entropy [2].", "We use cross-\nentropy [2].")
    assert quote is not None and quote in "We use cross-\nentropy [2]."
    item = enrich_evidence({"sentence": "We use cross-entropy [2].", "original_quote": quote})
    assert all(key in item for key in EVIDENCE_FIELDS)
    assert item["page_number"] is None
    assert item["document_version"] is None
    assert item["source_url"] is None


def fixture_row():
    return {"Target_Paper_ID": "target", "Citing_Paper_ID": "citing", "Citation_Relation_ID": "target::citing",
            "Citing_Paper": "Fixture Target", "Paper_Title": "Fixture Citing", "Paper_Link": "https://example.org/citing",
            "PDF_Download": True, "citing_desc_source": "pdf", "Scholar_Investigation_Status": "failed"}


def fixture_pair(purpose, sentiment, number):
    return enrich_evidence({
        "paragraph_id": f"P{number}", "section": "Method", "sentence": f"Fixture quote {number}.",
        "summary": f"Fixture summary {number}", "description": f"Fixture quote {number}.",
        "purpose": purpose, "sentiment": sentiment,
        "target_paper_id": "target", "target_id": "target", "citing_paper_id": "citing", "relation_id": "target::citing",
        "citing_paper": "Fixture Target", "paper_title": "Fixture Citing", "source_url": "https://example.org/paper.pdf",
        "document_hash": "a" * 64, "document_version": "fixture-v1", "page_number": 2,
    }, verified=True)


def test_phase5_retains_all_fields_and_filters_findings():
    pairs = [fixture_pair("背景综述", "中性", 1), fixture_pair("实验比较", "负面", 2),
             fixture_pair("方法采用", "中性", 3), fixture_pair("论据支撑", "正面", 4)]
    prompts = []
    def ask(prompt):
        prompts.append(prompt)
        return {}  # Explicit offline synthesis failure exercises conservative fallback.
    works = build_work_analyses([fixture_row()], pairs, ask_json=ask)
    evidence = works[0]["evidence"]
    assert len(evidence) == 4
    for original, saved in zip(pairs, evidence):
        for key in EVIDENCE_FIELDS:
            assert saved[key] == original[key], key
    assert {item["purpose"] for item in works[0]["findings"]} == {"方法采用", "论据支撑"}
    topics = build_topic_analyses(works, ask_json=ask)
    serialized = json.dumps({"works": works, "topics": topics}, ensure_ascii=False)
    assert '"sentiment": "负面"' in serialized
    assert "negative_or_limitation" in serialized
    assert "verification_status" in "\n".join(prompts)
    assert "include_in_positive_findings" in "\n".join(prompts)
    html = render_work_analyses(works, topics)
    assert "态度：中性" in html and "态度：负面" in html
    assert "comparison_is_not_endorsement" not in html  # This negative comparison has the negative reason.
    assert "negative_or_limitation" in html


def test_phase4_to_json_excel_and_html_preserves_audit(tmp_path, monkeypatch):
    import pymupdf
    quote = "We use the fixture method [1]."
    pdf = tmp_path / "fixture.pdf"
    with pymupdf.open() as document:
        document.new_page().insert_text((50, 50), quote)
        document.save(str(pdf))
    row = fixture_row()
    row.update(Scholar_Investigation_Error={"type": "FixtureFailure"}, source_url="https://example.org/paper.pdf?token=fixture-only", document_version="fixture-v1")
    source = tmp_path / "input.jsonl"
    source.write_text(json.dumps(row) + "\n", encoding="utf-8")
    item = enrich_evidence({"paragraph_id": "P1", "section": "Method", "sentence": quote, "original_quote": quote,
                           "summary": "Fixture method use", "purpose": "方法采用", "sentiment": "中性", "citation_key": "[1]", "ref_entry": "Fixture Target"}, verified=True)
    monkeypatch.setattr(CitationExtractSkill, "_get_contexts", AsyncMock(return_value=[{"section": "Method", "text": quote, "match_type": "direct"}]))
    monkeypatch.setattr(CitationExtractSkill, "_llm_extract", AsyncMock(return_value=[item]))
    output = tmp_path / "descriptions.jsonl"
    run(CitationExtractSkill().run(SkillContext(AppConfig(), lambda _: None), input_file=source, output_file=output,
        target_title="Fixture Target", pdf_paths=[pdf], cache_dir=tmp_path / "isolated-cache"))
    saved = json.loads(output.read_text(encoding="utf-8"))
    evidence = saved["Citation_Descriptions"][0]
    assert evidence["target_paper_id"] == "target"
    assert evidence["citing_paper_id"] == "citing"
    assert evidence["relation_id"] == "target::citing"
    assert evidence["source_url"] == "https://example.org/paper.pdf"
    assert evidence["document_hash"] == hashlib.sha256(pdf.read_bytes()).hexdigest()
    assert evidence["document_version"] == "fixture-v1"
    assert evidence["page_number"] == 1
    assert evidence["sentiment"] == "中性"
    sidecar = json.loads(output.with_suffix(".evidence.jsonl").read_text(encoding="utf-8"))
    assert sidecar["paragraphs"][0] == evidence
    assert sidecar["document_hash"] == evidence["document_hash"]
    excel = tmp_path / "evidence.xlsx"
    merge_descriptions(pd.DataFrame([row]), [saved]).to_excel(excel, index=False)
    for name in ("all.xlsx", "top.xlsx"):
        pd.DataFrame(columns=["Name", "Institution", "Country", "Job", "Title", "PaperTitle", "PaperLink", "两院院士/其他院士/Fellow"]).to_excel(tmp_path / name, index=False)
    generator = DashboardGenerator.__new__(DashboardGenerator)
    generator.log = lambda _: None
    generator.test_mode = True
    generator.model = "offline-fixture"
    html_path = tmp_path / "report.html"
    generator.generate(excel, tmp_path / "all.xlsx", tmp_path / "top.xlsx", html_path, skip_predictions=True)
    analysis = json.loads(html_path.with_suffix(".analysis.json").read_text(encoding="utf-8"))
    final = analysis["work_analyses"][0]["evidence"][0]
    for field in EVIDENCE_FIELDS:
        assert final[field] == evidence[field], field
    assert analysis["scholar_investigation_statuses"] == {"failed": 1}
    html = html_path.read_text(encoding="utf-8")
    assert "调查未完成或未知" in html
    assert "空名单不能解释为不存在重要学者" in html
    assert "态度：中性" in html


def test_cache_update_is_durable_and_preserves_evidence(tmp_path):
    path = tmp_path / "cache.json"
    item = fixture_pair("方法采用", "中性", 1)
    cache = CitingDescriptionCache(path)
    run(cache.update("https://example.org/c", "Fixture Citing", "Fixture Target", "Fixture description", paragraphs=[item]))
    restored = CitingDescriptionCache(path)
    assert restored.get_paragraphs("https://example.org/c", "Fixture Citing", "Fixture Target") == [item]
    assert cache._pending == 0


def test_download_failure_never_uses_access_control_fallbacks(tmp_path, monkeypatch):
    import citationclaw.core.pdf_downloader as module
    downloader = module.PDFDownloader(cache_dir=tmp_path / "pdf", scraper_api_keys=["offline-fixture"])
    client_context = NS(__aenter__=AsyncMock(), __aexit__=AsyncMock())
    class Context:
        async def __aenter__(self):
            return NS()
        async def __aexit__(self, *_):
            return False
    monkeypatch.setattr(downloader, "_make_client", lambda **_: Context())
    monkeypatch.setattr(module, "_get_cookies_for_url", lambda _: {})
    for name in ("_fetch_s2_data", "_fetch_dblp_pdf", "_try_url", "_find_arxiv_by_title"):
        monkeypatch.setattr(downloader, name, AsyncMock(return_value=None))
    unpaywall = AsyncMock(return_value=None)
    monkeypatch.setattr(downloader, "_try_unpaywall", unpaywall)
    forbidden = []
    for name in ("_try_scihub", "_curl_publisher_download", "_scraper_publisher_download", "_smart_scraper_download"):
        mock = AsyncMock(side_effect=AssertionError("Access-control fallback must be unreachable"))
        monkeypatch.setattr(downloader, name, mock)
        forbidden.append(mock)
    paper = {"doi": "10.9999/offline-fixture", "title": "Offline Fixture Work", "paper_link": "https://example.org/offline"}
    assert run(downloader.download(paper)) is None
    assert unpaywall.await_count == 1  # Exercise the route through the final public-source fallback.
    for mock in forbidden:
        mock.assert_not_awaited()
    assert any(item.get("reason") == "automated_access_control_fallback_disabled" for item in paper["_pdf_failures"])
