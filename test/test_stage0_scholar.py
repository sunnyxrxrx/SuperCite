"""Offline fixtures/fault injection. These are not real scholar investigations."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citationclaw.app.config_manager import AppConfig
from citationclaw.core.scholar_search_agent import ScholarSearchAgent, ScholarSearchOutcome
from citationclaw.core.scholar_search_cache import ScholarSearchCache
from citationclaw.skills.base import SkillContext
from citationclaw.skills.phase3_scholar_assess import ScholarAssessSkill
from citationclaw.core.author_record_postprocess import AuthorRecordPostprocessor


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def agent_for(*, text="无", error=None, finish="stop"):
    agent = ScholarSearchAgent(model="offline-fixture")
    create = AsyncMock(side_effect=error) if error else AsyncMock(
        return_value=NS(choices=[NS(message=NS(content=text), finish_reason=finish)]))
    agent._client = NS(chat=NS(completions=NS(create=create)))
    return agent


@pytest.mark.parametrize("error,retryable", [
    (httpx.ConnectError("OFFLINE_FIXTURE_CONNECTION"), True),
    (TimeoutError("OFFLINE_FIXTURE_TIMEOUT"), True),
    (ValueError("OFFLINE_FIXTURE_INVALID_ARGUMENT"), False),
])
def test_call_failure_is_not_successful_empty(error, retryable):
    result = run(agent_for(error=error).search_paper_authors("Fixture", []))
    assert result.status == "failed"
    assert result.scholars == []
    assert result.retryable is retryable
    assert result.error["type"] == type(error).__name__
    assert "OFFLINE_FIXTURE" in result.error["message"]


@pytest.mark.parametrize("code,retryable", [(400, False), (401, False), (403, False), (429, True), (503, True)])
def test_http_error_classification(code, retryable):
    error = RuntimeError("OFFLINE_FIXTURE_HTTP")
    error.status_code = code
    result = run(agent_for(error=error).search_paper_authors("Fixture", []))
    assert result.status == "failed"
    assert result.error["http_status"] == code
    assert result.retryable is retryable


@pytest.mark.parametrize("text,finish,status", [
    ("无", "stop", "ok_empty"), ("无任何顶级学者", "stop", "ok_empty"),
    ("不确定", "stop", "uncertain"), ("", "stop", "uncertain"),
    ("unexpected unparseable fixture", "stop", "uncertain"), ("无", "length", "uncertain"),
    ("$$$分隔符$$$\nFixture Scholar\nFixture University\nUSA\nProfessor\nIEEE Fellow\n", "stop", "ok_found"),
])
def test_response_status(text, finish, status):
    outcome = run(agent_for(text=text, finish=finish).search_paper_authors("Fixture", []))
    assert outcome.status == status
    assert bool(outcome.scholars) == (status == "ok_found")


def test_configuration_missing_is_unknown():
    outcome = run(ScholarSearchAgent().search_paper_authors("Fixture", []))
    assert outcome.status == "not_configured"
    assert not outcome.retryable


def test_error_is_preserved_but_credentials_are_redacted():
    agent = agent_for(error=RuntimeError("OFFLINE_FIXTURE https://example.org/path?api_key=secret-fixture bearer secret-fixture"))
    agent._api_key = "secret-fixture"
    outcome = run(agent.search_paper_authors("Fixture", []))
    assert "OFFLINE_FIXTURE" in outcome.error["message"]
    assert "secret-fixture" not in outcome.error["message"]
    assert "api_key=" not in outcome.error["message"]


@pytest.mark.parametrize("status", ["failed", "not_configured", "uncertain", None])
def test_non_success_cannot_pollute_cache(tmp_path, status):
    cache = ScholarSearchCache(tmp_path / "cache.json")
    assert run(cache.update("Fixture", [], status=status)) is False
    run(cache.flush())
    assert cache.get("Fixture") is None
    assert not cache.cache_file.exists()


def test_successful_empty_cache_and_legacy_migration(tmp_path):
    path = tmp_path / "cache.json"
    original = '{"fixture": {"scholars": []}}'
    path.write_text(original, encoding="utf-8")
    cache = ScholarSearchCache(path)
    assert cache.get("Fixture") is None  # Ambiguous old emptiness cannot be trusted.
    assert path.read_text(encoding="utf-8") == original
    assert run(cache.update("Fixture", [], status="ok_empty")) is True
    run(cache.flush())
    assert ScholarSearchCache(path).get_outcome("Fixture")["status"] == "ok_empty"
    with pytest.raises(ValueError):
        run(cache.update("Fixture", [], status="ok_found"))


def phase3_input(tmp_path):
    target = {"title": "Fixture Target", "s2_id": "target-fixture"}
    path = tmp_path / "input.jsonl"
    record = {
        "relation_id": "target-fixture::citing-fixture", "canonical_title": target["title"],
        "paper": {"paper_title": "Fixture Citing", "paper_link": "https://example.org/citing", "target_metadata": target},
        "metadata": {"s2_id": "citing-fixture", "authors": [{"name": "Fixture Author", "affiliation": "Example University", "h_index": 35}]},
        "self_citation": {"is_self_citation": False}, "api_authors_snapshot": [],
    }
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    return path


def test_phase3_failure_recovery_and_cache_admission(tmp_path, monkeypatch):
    source = phase3_input(tmp_path)
    cache = ScholarSearchCache(tmp_path / "cache.json")
    failures = AsyncMock(return_value=ScholarSearchOutcome("failed", error={"type": "Fixture", "message": "OFFLINE_FAILURE"}))
    monkeypatch.setattr(ScholarSearchAgent, "search_paper_authors", failures)
    monkeypatch.setattr(ScholarSearchAgent, "close", AsyncMock())
    monkeypatch.setattr(AuthorRecordPostprocessor, "enrich_unknown_affiliations", AsyncMock())
    monkeypatch.setattr(AuthorRecordPostprocessor, "validate_and_fix_records", AsyncMock(return_value=0))
    logs = []
    ctx = SkillContext(config=AppConfig(), log=logs.append)
    output = tmp_path / "first.jsonl"
    run(ScholarAssessSkill().run(ctx, input_file=source, output_file=output, scholar_cache=cache))
    row = next(iter(json.loads(output.read_text(encoding="utf-8")).values()))
    assert row["Scholar_Investigation_Status"] == "failed"
    assert row["Scholar_Investigation_Error"]["message"] == "OFFLINE_FAILURE"
    assert row["Formated Renowned Scholar"] == []
    assert failures.await_count == 1  # A nonretryable failure is not retried.
    assert cache.get("Fixture Citing") is None
    assert not any("无知名学者" in message for message in logs)

    recovered = AsyncMock(return_value=ScholarSearchOutcome("ok_empty"))
    monkeypatch.setattr(ScholarSearchAgent, "search_paper_authors", recovered)
    run(ScholarAssessSkill().run(ctx, input_file=source, output_file=tmp_path / "second.jsonl", scholar_cache=cache))
    assert recovered.await_count == 1  # Previous failure did not suppress this call.
    assert cache.get_outcome("Fixture Citing")["status"] == "ok_empty"
    run(ScholarAssessSkill().run(ctx, input_file=source, output_file=tmp_path / "third.jsonl", scholar_cache=cache))
    assert recovered.await_count == 1  # Explicit successful emptiness may be cached.


def test_phase3_retries_only_transient_errors(tmp_path, monkeypatch):
    source = phase3_input(tmp_path)
    search = AsyncMock(side_effect=[ScholarSearchOutcome("failed", error={"message": "OFFLINE_TRANSIENT"}, retryable=True), ScholarSearchOutcome("ok_empty")])
    monkeypatch.setattr(ScholarSearchAgent, "search_paper_authors", search)
    monkeypatch.setattr(ScholarSearchAgent, "close", AsyncMock())
    monkeypatch.setattr(AuthorRecordPostprocessor, "enrich_unknown_affiliations", AsyncMock())
    monkeypatch.setattr(AuthorRecordPostprocessor, "validate_and_fix_records", AsyncMock(return_value=0))
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    output = tmp_path / "output.jsonl"
    run(ScholarAssessSkill().run(SkillContext(AppConfig(), lambda _: None), input_file=source, output_file=output, cache_dir=tmp_path / "cache"))
    row = next(iter(json.loads(output.read_text(encoding="utf-8")).values()))
    assert search.await_count == 2
    sleep.assert_awaited_once_with(3)
    assert [item["status"] for item in row["Scholar_Investigation"]["attempts"]] == ["failed", "ok_empty"]
