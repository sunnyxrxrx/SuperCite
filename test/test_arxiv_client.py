import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import httpx
import pytest

from citationclaw.core.arxiv_client import ArxivClient
from citationclaw.core.pdf_downloader import PDFDownloader

def test_build_search_url():
    client = ArxivClient()
    url = client._build_search_url("Attention is All You Need")
    assert "arxiv.org" in url

def test_parse_entry():
    """Test parsing an arXiv Atom feed entry (as dict)."""
    client = ArxivClient()
    mock_entry = {
        "id": "http://arxiv.org/abs/1706.03762v5",
        "title": "Attention Is All You Need",
        "summary": "The dominant sequence transduction models...",
        "authors": [
            {"name": "Ashish Vaswani"},
            {"name": "Noam Shazeer"},
        ],
        "published": "2017-06-12T17:57:34Z",
        "links": [
            {"href": "http://arxiv.org/abs/1706.03762v5", "type": "text/html"},
            {"href": "http://arxiv.org/pdf/1706.03762v5", "type": "application/pdf"},
        ],
    }
    result = client._parse_entry(mock_entry)
    assert result["title"] == "Attention Is All You Need"
    assert result["authors"][0]["name"] == "Ashish Vaswani"
    assert "1706.03762" in result["arxiv_id"]
    assert result["pdf_url"] == "http://arxiv.org/pdf/1706.03762v5"
    assert result["source"] == "arxiv"

def test_extract_arxiv_id():
    client = ArxivClient()
    assert client._extract_arxiv_id("http://arxiv.org/abs/1706.03762v5") == "1706.03762"
    assert client._extract_arxiv_id("http://arxiv.org/abs/2301.00001v1") == "2301.00001"


def _feed(*entries):
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        + "".join(
            f"<entry><id>https://arxiv.org/abs/{arxiv_id}</id><title>{title}</title>"
            f"<author><name>{author}</name></author></entry>"
            for arxiv_id, title, author in entries
        )
        + "</feed>"
    )


def _mock_arxiv(monkeypatch, respond):
    monkeypatch.setattr(
        "citationclaw.core.arxiv_client.make_async_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra_entries, expected_id",
    [
        ([("2301.00003", "one shot voice conversion", "S. Zhang")], "2301.00003"),
        ([], None),
        ([
            ("2301.00003", "One-Shot Voice Conversion", "Shu Zhang"),
            ("2301.00004", "One-Shot Voice Conversion", "Shu Zhang"),
        ], None),
    ],
)
async def test_verified_search_rejects_wrong_or_ambiguous_matches(monkeypatch, extra_entries, expected_id):
    def respond(request):
        assert request.url.params["search_query"] == 'ti:"One-Shot Voice Conversion"'
        return httpx.Response(200, text=_feed(
            ("2301.00001", "One-Shot Voice Conversion Extended", "Shu Zhang"),
            ("2301.00002", "One-Shot Voice Conversion", "Shan Zhang"),
            ("2301.00005", "One-Shot Voice Conversion++", "Shu Zhang"),
            *extra_entries,
        ))

    _mock_arxiv(monkeypatch, respond)
    client = ArxivClient()
    try:
        result = await client.search_verified_paper("One-Shot Voice Conversion", "Shu Zhang")
    finally:
        await client.close()

    assert (result or {}).get("arxiv_id") == expected_id


@pytest.mark.asyncio
@pytest.mark.parametrize("search_status", [200, 503])
async def test_downloader_uses_verified_title_fallback(tmp_path, monkeypatch, search_status):
    requests = []
    title = "One-Shot Voice Conversion"
    pdf_bytes = b"%PDF-" + b"0" * 1200

    def respond_search(request):
        requests.append(request.url.path)
        return httpx.Response(search_status, text=_feed(("2301.00001", title, "Shu Zhang")))

    def respond_pdf(request):
        requests.append(request.url.path)
        if request.url.path == "/known.pdf":
            return httpx.Response(403)
        assert request.url.host == "arxiv.org"
        return httpx.Response(200, content=pdf_bytes)

    async def dblp_fallback(_client, _title):
        requests.append("dblp")
        return None

    _mock_arxiv(monkeypatch, respond_search)
    monkeypatch.setattr(
        PDFDownloader, "_make_client",
        staticmethod(lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(respond_pdf))),
    )
    downloader = PDFDownloader(cache_dir=tmp_path)
    monkeypatch.setattr(downloader, "_fetch_dblp_pdf", dblp_fallback)
    paper = {
        "title": title,
        "authors": [{"name": "Shu Zhang"}],
        "pdf_url": "https://publisher.test/known.pdf",
    }
    try:
        result = await downloader.download(paper)
    finally:
        await downloader.close()

    if search_status == 200:
        assert requests == ["/known.pdf", "/api/query", "/pdf/2301.00001"]
        assert result.read_bytes() == pdf_bytes
        assert paper["_pdf_source"] == "arxiv_title"
    else:
        assert requests == ["/known.pdf", "/api/query", "dblp"]
        assert result is None
        assert {"stage": "arxiv_title_search", "http_status": 503} in paper["_pdf_failures"]
