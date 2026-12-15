"""Stage 1 offline fixtures and fault injection; no live API claims."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import AsyncMock

import httpx
import pytest

from citationclaw.core.document_schema import normalize_doi, parse_arxiv_id, safe_url
from citationclaw.core.paper_resolver import PaperResolver, normalize_record, match_records, deduplicate_relations
from citationclaw.core.source_discovery import SourceDiscovery

ROOT = Path(__file__).resolve().parents[1]
TITLE = "Synthetic fixture study of faithful speech generation"


def rec(rid, doi=None, **kwargs):
    return {"record_id": rid, "provider": "fixture", "record": {
        "title": TITLE, "authors": ["Alice Example", "Bob Example"], "year": 2025,
        **({"doi": doi} if doi else {}), **kwargs}}


def run(coroutine):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coroutine)
    finally:
        loop.close()


@pytest.mark.parametrize("value", ["10.9999/EXAMPLE", "https://doi.org/10.9999/example", "doi:10.9999/example"])
def test_doi_normalization(value):
    assert normalize_doi(value) == "10.9999/example"


def test_doi_cross_platform():
    batch = PaperResolver().resolve([rec("oa", "10.9999/example", openalex_id="W900001"),
                                    rec("s2", "https://doi.org/10.9999/EXAMPLE", paperId="fixture-s2")])
    assert len(batch.identities) == 1
    assert batch.lookup("W900001") == batch.lookup("fixture-s2")
    assert any(e["rule"] == "exact_doi" for e in batch.identities[0].identity_evidence)


@pytest.mark.parametrize("value,expected", [("2201.00001v2", ("2201.00001", 2)),
    ("https://arxiv.org/pdf/2201.00001v1.pdf", ("2201.00001", 1)),
    ("hep-th/9901001v3", ("hep-th/9901001", 3)), ("2201.00001", ("2201.00001", None)),
    ("https://example.org/abs/2201.00001", (None, None))])
def test_arxiv_ids(value, expected):
    assert parse_arxiv_id(value) == expected


def test_versions_are_not_documents_equivalent():
    batch = PaperResolver().resolve([rec("v1", arxiv_id="2201.00001v1"), rec("v2", arxiv_id="2201.00001v2")])
    versions, sources, _ = SourceDiscovery().discover(batch)
    assert len(batch.identities) == 1 and len(versions) == 2
    assert {v.version_type for v in versions} == {"preprint", "revised"}
    assert all(v.content_equivalence == "not_verified" for v in versions)
    assert all(s.access_status == "untested" for s in sources)


def test_explicit_preprint_relation_and_duplicate_formal_record():
    pre = {"record_id": "pre", "provider": "crossref", "record": {"DOI": "10.9999/pre", "title": [TITLE],
        "type": "posted-content", "URL": "https://example.org/pre", "relation": {
        "is-preprint-of": [{"id-type": "doi", "id": "10.9999/formal"}]}}}
    formal = {"record_id": "formal", "provider": "crossref", "record": {
        "DOI": "10.9999/formal", "type": "journal-article", "URL": "https://example.org/formal"}}
    batch = PaperResolver().resolve([pre, formal, rec("duplicate", "10.9999/formal")])
    assert len(batch.identities) == 1
    versions, _, _ = SourceDiscovery().discover(batch)
    assert {v.version_type for v in versions} >= {"preprint", "published"}
    assert len({v.version_id for v in versions}) == len(versions)


@pytest.mark.parametrize("other", [rec("b", authors=["Carol Example", "Dan Example"]),
    rec("b", authors=["Alice Example"]), rec("b", year=2010)])
def test_title_is_insufficient(other):
    assert len(PaperResolver().resolve([rec("a"), other]).identities) == 2


def test_conflicting_doi_not_merged_by_title():
    assert len(PaperResolver().resolve([rec("a", "10.9999/a"), rec("b", "10.9999/b")]).identities) == 2


def test_missing_doi_heuristic_is_not_probability():
    batch = PaperResolver().resolve([rec("a"), rec("b", year=2024)])
    assert len(batch.identities) == 1
    identity = batch.identities[0]
    assert identity.identity_status == "matched_heuristic" and identity.doi is None
    assert any(p.get("calibrated_probability") is False for p in identity.identity_evidence)


def test_multiple_candidates_ambiguous_order_independent():
    records = [rec("a", "10.9999/a"), rec("b", "10.9999/b"), rec("weak")]
    batch = PaperResolver().resolve(records)
    assert len(batch.identities) == 3
    assert batch.lookup("weak") is None
    assert next(p for p in batch.identities if p.canonical_paper_id == batch.record_to_paper["weak"]).identity_status == "ambiguous"
    assert batch.record_to_paper == PaperResolver().resolve(list(reversed(records))).record_to_paper


def test_conflicting_record_ids_rejected():
    with pytest.raises(ValueError, match="same record_id"):
        PaperResolver().resolve([rec("duplicate", "10.9999/a"), rec("duplicate", "10.9999/b")])


def test_conflicting_doi_arxiv_mapping_ambiguous():
    batch = PaperResolver().resolve([rec("a", "10.9999/a", arxiv_id="2201.00001"),
                                    rec("b", "10.9999/a", arxiv_id="2201.00002")])
    assert len(batch.identities) == 2
    assert all(p.identity_status == "ambiguous" for p in batch.identities)
    assert batch.lookup("10.9999/a") is None


def test_same_arxiv_with_published_and_preprint_dois_is_one_work():
    batch = PaperResolver().resolve([rec("formal", "10.9999/formal", arxiv_id="2201.00001"),
                                    rec("preprint", "10.48550/arxiv.2201.00001", arxiv_id="2201.00001v1")])
    assert len(batch.identities) == 1
    assert len(batch.identities[0].external_ids["doi"]) == 2


def test_openalex_ids_mapping_without_location_is_used():
    batch = PaperResolver().resolve([{"provider": "openalex", "record": {
        "id": "https://openalex.org/W900001", "ids": {"arxiv": "https://arxiv.org/abs/2201.00001"}}},
        rec("arxiv", arxiv_id="2201.00001v2")])
    assert len(batch.identities) == 1
    assert any(s.source_type == "html" for s in SourceDiscovery().discover(batch)[1])


def test_multiple_arxiv_ids_inside_one_record_ambiguous():
    batch = PaperResolver().resolve([rec("conflict", arxiv_id="2201.00001", externalIds={"ArXiv": "2201.00002"})])
    assert batch.identities[0].identity_status == "ambiguous"
    assert batch.lookup("2201.00001") is None


def test_no_sources_and_no_invented_arxiv():
    batch = PaperResolver().resolve([rec("missing", "10.9999/missing")])
    versions, sources, _ = SourceDiscovery().discover(batch)
    assert sources == [] and versions == []
    assert batch.identities[0].arxiv_id is None


def test_openalex_locations_content_and_versions():
    record = {"provider": "openalex", "record_id": "oa", "record": {
        "id": "https://openalex.org/W900001", "title": TITLE,
        "locations": [{"id": "same", "version": "submittedVersion", "landing_page_url": "https://arxiv.org/abs/2201.00001v1", "is_oa": True},
            {"id": "same", "version": "publishedVersion", "pdf_url": "https://example.org/final.pdf", "license": "cc-by"}],
        "has_content": {"pdf": True, "grobid_xml": True},
        "content_urls": {"pdf": "https://content.openalex.org/works/W900001.pdf", "grobid_xml": "https://content.openalex.org/works/W900001.grobid-xml"}}}
    batch = PaperResolver().resolve([record])
    versions, sources, logs = SourceDiscovery().discover(batch)
    assert {s.source_type for s in sources} == {"pdf", "html", "landing_page", "tei_xml"}
    assert {v.version_type for v in versions} >= {"preprint", "published", "unknown"}
    assert len({s.version_id for s in sources if s.provider == "openalex"}) == 4
    assert all(s.access_status == "untested" and not s.fulltext_verified for s in sources)
    assert all(s.requires_api_key for s in sources if "content.openalex.org" in s.url)
    assert all(s.discovery_evidence for s in sources)


@pytest.mark.parametrize("flags,url", [({}, "https://content.openalex.org/works/W1.pdf"),
    ({"pdf": False}, "https://content.openalex.org/works/W1.pdf"),
    ({"pdf": True}, "https://example.org/fake.pdf"), ({"pdf": True}, None)])
def test_content_api_needs_real_flags_and_url(flags, url):
    batch = PaperResolver().resolve([{"provider": "openalex", "record": {
        "id": "https://openalex.org/W1", "has_content": flags, "content_urls": {"pdf": url}}}])
    assert SourceDiscovery().discover(batch)[1] == []


def test_crossref_links_do_not_grant_access_or_invent_tei():
    batch = PaperResolver().resolve([{"provider": "crossref", "record": {"DOI": "10.9999/a", "link": [
        {"URL": "https://example.org/body.xml", "content-type": "application/xml", "content-version": "vor"}]}}])
    _, sources, _ = SourceDiscovery().discover(batch)
    assert sources[0].source_type == "unknown" and sources[0].license is None
    assert sources[0].access_status == "untested"


@pytest.mark.parametrize("provider,record", [("semantic_scholar", {"paperId": "fixture", "openAccessPdf": {"url": "https://example.org/body.pdf"}}),
    ("unpaywall", {"doi": "10.9999/a", "oa_locations": [{"url_for_pdf": "https://example.org/a.pdf", "version": "acceptedVersion", "license": "cc-by"}]})])
def test_optional_provider_sources(provider, record):
    batch = PaperResolver().resolve([{"provider": provider, "record": record}])
    versions, sources, _ = SourceDiscovery().discover(batch)
    assert len(sources) == 1 and sources[0].source_type == "pdf"
    if provider == "unpaywall":
        assert versions[0].version_type == "accepted_manuscript"


def test_secret_urls_keep_functional_query():
    clean = safe_url("https://user:password@example.org/document?arnumber=123&api_key=SECRET&email=PRIVATE&X-Amz-Signature=SIGN#fragment")
    assert clean == "https://example.org/document?arnumber=123"


def test_relation_dedup_keeps_independent_targets_and_original_edges():
    batch = PaperResolver().resolve([rec("t1", "10.9999/t1", title="Target one"), rec("t2", "10.9999/t2", title="Target two"),
        rec("oa", "10.9999/citing", openalex_id="W900001"), rec("s2", "10.9999/citing", paperId="s2-fixture")])
    edges = [{"target_paper_id": "t1", "citing_paper_id": "W900001", "provider": "openalex"},
        {"target_paper_id": "t1", "citing_paper_id": "s2-fixture", "provider": "semantic_scholar"},
        {"target_paper_id": "t2", "citing_paper_id": "s2-fixture", "provider": "semantic_scholar"}]
    relations = deduplicate_relations(edges, batch)
    assert len(relations) == 2
    assert sum(len(r["original_edges"]) for r in relations) == 3
    assert relations[0]["database_sources"] == ["openalex", "semantic_scholar"]


def test_ambiguous_relations_not_claimed_resolved():
    batch = PaperResolver().resolve([rec("a", "10.9999/a"), rec("b", "10.9999/b"), rec("weak")])
    assert deduplicate_relations([{"target_paper_id": "a", "citing_paper_id": "weak"}], batch)[0]["identity_status"] == "unresolved"


def test_cli_offline_outputs_and_no_overwrite(tmp_path):
    source = tmp_path / "input.json"
    source.write_text(json.dumps([rec("v1", arxiv_id="2201.00001v1")]), encoding="utf-8")
    output = tmp_path / "out"
    command = [sys.executable, "-X", "utf8", str(ROOT / "scripts/discover_sources.py"), "--input", str(source),
               "--output-dir", str(output), "--data-kind", "offline_fixture"]
    first = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert first.returncode == 0, first.stderr
    for file in ("paper_identities.jsonl", "paper_versions.jsonl", "fulltext_candidates.jsonl", "source_discovery_log.jsonl", "collected_records.jsonl"):
        assert (output / file).is_file()
    original = (output / "run_manifest.json").read_bytes()
    manifest = json.loads(original)
    assert manifest["fulltext_requests"] == 0 and manifest["data_kind"] == "offline_fixture"
    second = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert second.returncode != 0 and (output / "run_manifest.json").read_bytes() == original


@pytest.mark.parametrize("status,expected", [(429, "temporarily_failed"), (403, "restricted"), (404, "unavailable"), (500, "temporarily_failed")])
def test_gateway_failures_distinct_from_success_empty(status, expected):
    from citationclaw.core.metadata_gateway import MetadataGateway, MetadataAPIError
    gateway = MetadataGateway()
    gateway.clients["crossref"] = type("Fake", (), {"get": AsyncMock(side_effect=MetadataAPIError("crossref", status, "fixture failure"))})()
    assert run(gateway.call("crossref", "get", doi="10.9999/a")) == []
    log = gateway.logs[-1]
    assert log["status"] == "failed" and log["failure_status"] == expected
    assert log["error"]["http_status"] == status


def test_gateway_success_empty_and_budget_are_explicit():
    from citationclaw.core.metadata_gateway import MetadataGateway
    gateway = MetadataGateway(request_budget=1)
    gateway.clients["fixture"] = type("Fake", (), {"get": AsyncMock(return_value=[])})()
    assert run(gateway.call("fixture", "get")) == []
    assert gateway.logs[-1]["status"] == "ok"
    assert run(gateway.call("fixture", "get")) == []
    assert gateway.logs[-1]["event"] == "budget_exhausted"


def test_unpaywall_missing_email_skipped(monkeypatch):
    from citationclaw.core.metadata_gateway import MetadataGateway
    monkeypatch.delenv("UNPAYWALL_EMAIL", raising=False)
    gateway = MetadataGateway()
    records = run(gateway.collect([rec("a", "10.9999/a")], ["unpaywall"]))
    assert len(records) == 1 and gateway.requests == 0
    assert gateway.logs[-1]["event"] == "supplement_skipped"


def test_request_hook_enforces_actual_retry_budget():
    from citationclaw.core.metadata_gateway import MetadataGateway
    gateway = MetadataGateway(request_budget=1)
    hook = gateway._request_hook("fixture")
    request = httpx.Request("GET", "https://example.org/metadata?api_key=PRIVATE")
    run(hook(request))
    with pytest.raises(RuntimeError, match="budget"):
        run(hook(request))
    assert gateway.http_requests == 1 and "PRIVATE" not in json.dumps(gateway.logs)


def test_optional_clients_validate_doi_with_mock_transport(monkeypatch):
    import citationclaw.core.metadata_gateway as module
    monkeypatch.setattr(module, "make_async_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"message": {"DOI": "10.9999/a", "link": []}}))))
    async def exercise():
        client = module.DOIMetadataClient("crossref")
        try:
            assert (await client.get("10.9999/a"))["DOI"] == "10.9999/a"
            with pytest.raises(ValueError, match="different DOI"):
                await client.get("10.9999/b")
        finally:
            await client.close()
    run(exercise())


def test_openalex_quota_reason_preserved(monkeypatch):
    import citationclaw.core.openalex_client as module
    monkeypatch.setattr(module, "make_async_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, json={"reason": "daily_budget"}))))
    async def exercise():
        client = module.OpenAlexClient()
        try:
            with pytest.raises(module.OpenAlexRequestError) as caught:
                await client.get_discovery_work("W900001")
            assert caught.value.status_code == 429 and caught.value.reason == "daily_budget"
        finally:
            await client.close()
    run(exercise())


def test_http_factory_ignores_unsupported_socks_environment(monkeypatch):
    from citationclaw.core.http_utils import make_async_client
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:9999")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    async def exercise():
        client = make_async_client()
        await client.aclose()
    run(exercise())


def test_arxiv_atom_metadata_preserves_revision_doi_and_dates(monkeypatch):
    import citationclaw.core.arxiv_client as module
    atom = '''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
    <entry><id>http://arxiv.org/abs/2201.00001v2</id><title>Synthetic fixture</title>
    <summary>Metadata only</summary><published>2022-01-01T00:00:00Z</published><updated>2023-01-01T00:00:00Z</updated>
    <author><name>Alice Example</name></author><arxiv:doi>10.9999/example</arxiv:doi>
    <arxiv:journal_ref>Fixture journal</arxiv:journal_ref><link title="pdf" href="https://arxiv.org/pdf/2201.00001v2"/>
    </entry></feed>'''
    monkeypatch.setattr(module, "make_async_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, text=atom))))
    async def exercise():
        client = module.ArxivClient()
        try:
            record = (await client.discovery_records(arxiv_id="2201.00001v2"))[0]
            assert record["arxiv_id"] == "2201.00001" and record["arxiv_version_id"] == "2201.00001v2"
            assert record["doi"] == "10.9999/example"
            assert record["published"].startswith("2022") and record["updated"].startswith("2023")
        finally:
            await client.close()
    run(exercise())


def test_s2_discovery_retains_raw_external_ids_and_pdf(monkeypatch):
    import citationclaw.core.s2_client as module
    raw = {"paperId": "synthetic-s2-id", "externalIds": {"DOI": "10.9999/a", "ArXiv": "2201.00001"},
           "openAccessPdf": {"url": "https://example.org/a.pdf", "license": "CCBY"}}
    monkeypatch.setattr(module, "make_async_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=raw))))
    async def exercise():
        client = module.S2Client()
        try:
            assert await client.get_discovery_paper("DOI:10.9999/a") == raw
        finally:
            await client.close()
    run(exercise())


def test_gateway_response_records_redacted_original_evidence(tmp_path):
    from citationclaw.core.metadata_gateway import MetadataGateway
    gateway = MetadataGateway(output_dir=tmp_path)
    gateway.secrets = ["PRIVATE"]
    response = httpx.Response(200, json={"doi": "10.9999/a", "url": "https://example.org/a?api_key=PRIVATE"},
                             request=httpx.Request("GET", "https://api.example.org/works?api_key=PRIVATE"))
    run(gateway._response_hook("fixture")(response))
    saved = (tmp_path / gateway.logs[0]["raw_metadata_ref"]).read_text(encoding="utf-8")
    assert "PRIVATE" not in saved and "10.9999/a" in saved
    assert json.loads(saved)["http_status"] == 200


def test_gateway_supplements_are_opt_in_and_not_duplicated():
    from citationclaw.core.metadata_gateway import MetadataGateway
    gateway = MetadataGateway()
    gateway.call = AsyncMock(return_value=[])
    seeds = [rec("a", "10.9999/a"), rec("b", "10.9999/a")]
    assert len(run(gateway.collect(seeds))) == 2
    gateway.call.assert_not_called()
    run(gateway.collect(seeds, ["crossref"]))
    gateway.call.assert_awaited_once_with("crossref", "get", doi="10.9999/a")


def test_complete_fixture_has_all_providers_and_no_source_record():
    fixture = json.loads((ROOT / "test/fixtures/stage1_synthetic.json").read_text(encoding="utf-8"))
    batch = PaperResolver().resolve(fixture)
    versions, sources, _ = SourceDiscovery().discover(batch)
    assert len(batch.identities) == 2
    assert {s.provider for s in sources} >= {"openalex", "semantic_scholar", "arxiv", "crossref", "unpaywall"}
    no_source = batch.lookup("fixture:no-source")
    assert all(s.canonical_paper_id != no_source for s in sources)
    assert all(s.version_id in {v.version_id for v in versions} for s in sources)


def test_citation_identity_prefers_canonical_then_doi():
    from citationclaw.core.citation_identity import document_key, relation_key
    assert document_key({"canonical_paper_id": "work:example", "OpenAlex_ID": "W1"}) == "work:example"
    assert document_key({"doi": "https://doi.org/10.9999/a"}) == "doi:10.9999/a"
    assert relation_key({"canonical_target_paper_id": "work:t", "canonical_citing_paper_id": "work:c"}) == "work:t::work:c"


def test_document_cache_keys_keep_explicit_versions_separate():
    from citationclaw.core.citation_identity import document_key
    assert document_key({"canonical_paper_id": "work:same", "version_id": "version:one"}) != document_key({"canonical_paper_id": "work:same", "version_id": "version:two"})
    assert document_key({"doi": "10.9999/a", "arxiv_id": "2201.00001v1"}) != document_key({"doi": "10.9999/a", "arxiv_id": "2201.00001v2"})
