import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
import httpx
from types import SimpleNamespace
from unittest.mock import AsyncMock
from citationclaw.core.s2_client import S2Client

def test_build_search_url():
    client = S2Client()
    url = client._build_search_url("Attention is All You Need")
    assert "semanticscholar.org" in url
    assert "query" in url or "search" in url

def test_parse_paper_response():
    client = S2Client()
    mock_response = {
        "paperId": "P123",
        "title": "Attention is All You Need",
        "year": 2017,
        "citationCount": 100000,
        "influentialCitationCount": 5000,
        "authors": [
            {
                "authorId": "A1",
                "name": "Ashish Vaswani",
            }
        ],
        "externalIds": {"DOI": "10.xxxx"},
        "isOpenAccess": True,
        "openAccessPdf": {"url": "https://arxiv.org/pdf/1706.03762"},
    }
    result = client._parse_paper(mock_response)
    assert result["title"] == "Attention is All You Need"
    assert result["authors"][0]["name"] == "Ashish Vaswani"
    assert result["influential_citation_count"] == 5000
    assert result["source"] == "s2"

def test_parse_author_response():
    client = S2Client()
    mock_author = {
        "authorId": "A1",
        "name": "Ashish Vaswani",
        "hIndex": 30,
        "citationCount": 200000,
        "affiliations": ["Google Brain"],
    }
    result = client._parse_author(mock_author)
    assert result["name"] == "Ashish Vaswani"
    assert result["h_index"] == 30
    assert result["citation_count"] == 200000
    assert result["affiliation"] == "Google Brain"


@pytest.mark.parametrize("statuses, expected_waits", [
    ([429, 429, 429, 200], [3, 6, 15]),
    ([429] * 6, [3, 6, 15, 3, 6]),
])
def test_paper_batch_rate_limit_cooldowns(monkeypatch, statuses, expected_waits):
    from citationclaw.core import s2_client as module

    sleep = AsyncMock()
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    monkeypatch.setattr(module, "_s2_global_sem", None)
    post = AsyncMock(side_effect=[httpx.Response(status, json=[{"paperId": "paper"}]) for status in statuses])
    monkeypatch.setattr(module, "make_async_client", lambda **_: SimpleNamespace(post=post, aclose=AsyncMock()))
    log_messages = []

    async def run():
        client = S2Client(batch_rate_limit_cooldowns=1, log=log_messages.append)
        try:
            if statuses[-1] == 200:
                assert await client.get_papers_batch(["paper"], "title") == [{"paperId": "paper"}]
            else:
                with pytest.raises(module.S2RequestError, match="HTTP 429.*1 cooldown"):
                    await client.get_papers_batch(["paper"], "title")
        finally:
            await client.close()

    # The fake transport and sleep complete immediately, so no event loop is needed.
    with pytest.raises(StopIteration):
        run().send(None)
    assert post.await_count == len(statuses)
    assert all(call.kwargs["json"] == {"ids": ["paper"]} for call in post.await_args_list)
    assert [call.args[0] for call in sleep.await_args_list if call.args[0] > 2] == expected_waits
    assert len(log_messages) == 1
