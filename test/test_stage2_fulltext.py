"""Offline synthetic fixtures, HTTP fault injection and regression integration."""
import asyncio
import gzip
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import httpx
import pytest
from citationclaw.core.document_schema import PaperIdentity, PaperVersion, SourceCandidate, normalize_title
from citationclaw.core.unified_document import UnifiedDocument
from citationclaw.core.html_fulltext import HTMLFullTextParser
from citationclaw.core.tei_fulltext import TEIFullTextParser
from citationclaw.core.pdf_document_adapter import PDFDocumentAdapter
from citationclaw.core.fulltext_fetcher import FullTextFetcher, FetchError, check_url
from citationclaw.core.fulltext_manager import FullTextManager, validate_document
from citationclaw.core.unified_citations import citation_contexts, bind_verified_items

FIXTURES = Path(__file__).parent / "fixtures"
TITLE = "Synthetic scholarly article for offline parser verification"
TARGET = {"title": "Synthetic Reference for Offline Evaluation", "doi": "10.9999/offline-target", "year": 2025, "authors": [{"name": "Charlie Example"}], "canonical_paper_id": "doi:10.9999/offline-target"}


def run(coroutine):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coroutine)
    finally:
        loop.close()


def candidate(kind="html", **kw):
    values = dict(source_id="fixture:"+kind, canonical_paper_id="doi:10.9999/offline-article", version_id="version:fixture",
        provider="arxiv" if kind == "html" else "fixture", url="https://example.org/article", source_type=kind, identity_status="resolved")
    return SourceCandidate(**{**values, **kw})


def identity(**kw):
    values = dict(canonical_paper_id="doi:10.9999/offline-article", title=TITLE, normalized_title=normalize_title(TITLE),
        authors=[{"name": "Alice Example"}, {"name": "Bob Example"}], doi="10.9999/offline-article", identity_status="resolved")
    return PaperIdentity(**{**values, **kw})


@pytest.mark.parametrize("suffix,matched", [
    ("", True),
    (" Thanks: The code and pre-trained models are released at: https://github.com/FunAudioLLM/CosyVoice", True),
    ('<span class="ltx_note"><span class="ltx_note_outer">Thanks: project code</span></span>', True),
    (" Extended Experiments Thanks: project code", False),
])
def test_arxiv_title_notes(suffix, matched):
    title = "CosyVoice 2: Scalable Streaming Speech Synthesis with Large Language Models"
    url = "https://arxiv.org/html/2412.10117v3"
    markup = (FIXTURES / "stage2_article.html").read_text(encoding="utf-8")
    markup = markup.replace(f'<meta name="citation_title" content="{TITLE}">', f'<title>{title}</title>')
    markup = markup.replace(f'<meta name="citation_doi" content="10.9999/offline-article">', '')
    markup = markup.replace(TITLE + "</h1>", title + suffix + "</h1>")
    source = candidate(url=url)
    doc = HTMLFullTextParser().parse(markup.encode(), source)
    paper = identity(title=title, normalized_title=normalize_title(title), arxiv_id="2412.10117")
    assert doc.parse_status == "ok" and len(doc.references) == 2
    status, reason = validate_document(doc, paper, source, final_url=url)
    if matched:
        assert doc.title == title and status == "matched"
    else:
        assert (status, reason) == ("identity_mismatch", "document_title_conflicts")


@pytest.mark.parametrize("label,conflict,expected", [
    ("SampleTTS (32 NFE) [1]", False, 1),
    ("OtherTTS [1]", False, 0),
    ("SampleTTS [1]", True, 0),
    ("SampleTTS [3]", False, 0),
])
def test_tei_plain_table_citation(label, conflict, expected):
    data = (FIXTURES / "stage2_article.tei.xml").read_text(encoding="utf-8")
    data = data.replace(TARGET["title"], "SampleTTS: " + TARGET["title"])
    data = data.replace('Fixture baseline <ref type="bibr" target="#b1">[1]</ref>', label)
    if conflict:
        data = data.replace('target="#b1 #b2">[1,2]', 'target="#b2">[1]')
    doc = TEIFullTextParser().parse(data.encode(), candidate("tei_xml"))
    hits = [m for m in doc.citation_mentions if m.get("table_id")]
    assert len(hits) == expected
    if hits:
        assert hits[0]["reference_id"] == "b1"
        assert "row_locator" in hits[0]["source_locator"]


def parsed(kind="html"):
    parser = HTMLFullTextParser() if kind == "html" else TEIFullTextParser()
    return parser.parse((FIXTURES / ("stage2_article.html" if kind == "html" else "stage2_article.tei.xml")).read_bytes(), candidate(kind))


@pytest.mark.parametrize("kind", ["html", "tei_xml"])
def test_sections_body_references_and_stable_ids(kind):
    doc = parsed(kind)
    assert doc.parse_status == "ok" and doc.completeness_status == "structurally_complete"
    assert len(doc.sections) >= 2 and len(doc.references) == 2
    assert doc.content_hash and doc.retrieved_at is None
    assert doc.document_id == parsed(kind).document_id
    assert all(p["paragraph_id"] and p["source_locator"] for p in doc.paragraphs)
    assert all(p["source_locator"]["page_number"] is None for p in doc.paragraphs)
    assert "Navigation noise" not in " ".join(p["text"] for p in doc.paragraphs)
    assert doc.references[0]["year"] == 2024  # Do not force the target's indexed 2025 year.


@pytest.mark.parametrize("kind", ["html", "tei_xml"])
def test_reference_anchor_and_table_mentions(kind):
    doc = parsed(kind)
    contexts = citation_contexts(doc, TARGET)
    direct = [c for c in contexts if c["section"] != "References"]
    assert len(direct) >= 3
    assert any(c["table_id"] for c in direct)
    assert any(c["joint_citation"] for c in direct)
    assert all(c["matched_reference"]["doi"] == TARGET["doi"] for c in direct)
    assert all(c["citation_marker"] in c["text"] for c in direct)
    assert all(c["source_locator"] for c in direct)


def test_html_figure_caption_is_citable():
    assert any("artificial figure" in c["text"] for c in citation_contexts(parsed(), TARGET))


@pytest.mark.parametrize("html,status", [(b'<html><h1>Abstract</h1><p>Summary only</p></html>', "unsupported_html"),
    (b'<html><input type="password"></html>', "restricted"), (b'<html>Purchase this article</html>', "restricted"),
    (b'<html>Verify you are human</html>', "restricted"), (b'<article class="ltx_document"><p>broken', "malformed_html"),
    (b'\x00broken', "malformed_html")])
def test_html_failure_states(html, status):
    assert HTMLFullTextParser().parse(html, candidate()).parse_status == status


def test_abstract_inside_article_does_not_pass_fulltext():
    html = b'<article class="ltx_document"><h1>Title</h1><div class="ltx_abstract"><p>Only abstract</p></div></article>'
    assert HTMLFullTextParser().parse(html, candidate()).parse_status == "not_fulltext"


@pytest.mark.parametrize("xml,status", [(b'<broken', "malformed_xml"), (b'<feed/>', "unsupported_xml"),
    (b'<!DOCTYPE TEI [<!ENTITY x SYSTEM "file:///private">]><TEI/>', "unsafe_xml"),
    (b'<TEI xmlns="http://www.tei-c.org/ns/1.0"/>', "not_fulltext")])
def test_xml_strict_and_safe(xml, status):
    assert TEIFullTextParser().parse(xml, candidate("tei_xml")).parse_status == status


@pytest.mark.parametrize("kind", ["html", "tei_xml"])
def test_identity_title_authors_and_version_checks(kind):
    doc = parsed(kind)
    assert validate_document(doc, identity(), candidate(kind))[0] == "matched"
    assert validate_document(parsed(kind), identity(title="A different scholarly article entirely"), candidate(kind))[0] == "identity_mismatch"
    assert validate_document(parsed(kind), identity(authors=[{"name": "Different Person"}]), candidate(kind))[0] == "identity_mismatch"
    c = candidate(kind, url="https://arxiv.org/html/2201.00001v1")
    doc.observed_ids["arxiv"] = "2201.00001v2"
    assert validate_document(doc, identity(), c, final_url=c.url)[0] == "version_mismatch"


@pytest.mark.parametrize("kind", ["html", "tei_xml"])
def test_missing_authors_never_invents_affiliations(kind):
    doc = parsed(kind)
    if kind == "html":
        assert all(a["affiliation"] is None for a in doc.authors)
    else:
        assert doc.authors[0]["affiliation"] == "Fixture Institute"
        assert doc.authors[1]["affiliation"] is None


def test_pdf_adapter_real_text_layer_and_pages():
    from citationclaw.core.pdf_parser import fitz
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 40), TITLE)
        page.insert_text((40, 65), "Alice Example and Bob Example")
        page.insert_text((40, 90), "Introduction\nWe compare the synthetic baseline [1].\nReferences\n[1] Charlie Example. 2024c. Synthetic Reference for Offline Evaluation.")
        data = pdf.tobytes()
    doc = PDFDocumentAdapter().parse(data, candidate("pdf"))
    assert doc.parse_status == "partial" and doc.completeness_status == "partial"
    assert all(p["source_locator"]["page_number"] == 1 for p in doc.paragraphs)
    assert doc.paragraphs[0]["source_locator"]["bbox"]
    assert validate_document(doc, identity(), candidate("pdf"))[0] == "matched"
    contexts = citation_contexts(doc, TARGET)
    assert any("synthetic baseline" in c["text"] for c in contexts)


def test_invalid_and_scanned_pdf_are_not_success():
    assert PDFDocumentAdapter().parse(b'broken', candidate("pdf")).parse_status == "parse_failed"
    from citationclaw.core.pdf_parser import fitz
    with fitz.open() as pdf:
        pdf.new_page()
        data = pdf.tobytes()
    assert PDFDocumentAdapter().parse(data, candidate("pdf")).parse_status == "parse_failed"


@pytest.mark.parametrize("status,expected", [(403,"restricted"), (429,"temporarily_failed"), (404,"unavailable"), (500,"temporarily_failed")])
def test_fetch_http_states(status, expected):
    async def exercise():
        f = FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(status))))
        try:
            with pytest.raises(FetchError) as caught:
                await f.fetch(candidate())
            assert caught.value.status == expected
        finally:
            await f.close()
    run(exercise())


def test_fetch_type_size_redirect_gzip_and_encoding():
    data = (FIXTURES / "stage2_article.tei.xml").read_bytes()
    def transport(request):
        if request.url.path == "/article":
            return httpx.Response(302, headers={"location": "/body.xml"})
        return httpx.Response(200, content=gzip.compress(data), headers={"content-type": "application/xml; charset=utf-8", "content-encoding": "gzip"})
    async def exercise():
        f = FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(transport)))
        try:
            result = await f.fetch(candidate("tei_xml"))
            assert result.data == data and result.final_url.endswith("/body.xml") and f.requests == 2
        finally:
            await f.close()
    run(exercise())


@pytest.mark.parametrize("headers,data,expected", [({"content-type":"text/html"}, b'pdf?', "content_type_mismatch"),
    ({"content-type":"application/pdf", "content-length":"1000"}, b'%PDF-', "too_large"),
    ({"content-type":"application/pdf"}, b'%PDF-'+b'x'*100, "too_large")])
def test_fetch_pdf_type_and_size_limits(headers, data, expected):
    async def exercise():
        f = FullTextFetcher(max_bytes=50, client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, headers=headers, content=data))))
        try:
            with pytest.raises(FetchError) as caught:
                await f.fetch(candidate("pdf"))
            assert caught.value.status == expected
        finally:
            await f.close()
    run(exercise())


@pytest.mark.parametrize("url", ["http://127.0.0.1/file", "http://localhost/a", "http://10.1.2.3/a", "file:///a", "https://user:pass@example.org/a"])
def test_private_and_credential_urls_blocked(url):
    with pytest.raises(FetchError):
        check_url(url)


def test_content_key_not_forwarded_to_redirect_host():
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(302, headers={"location":"https://example.org/secret.xml"})
    async def exercise():
        f = FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        try:
            with pytest.raises(FetchError):
                await f.fetch(candidate("tei_xml", url="https://content.openalex.org/works/W1.grobid-xml", requires_api_key=True), api_key="SYNTHETIC")
            assert len(seen) == 1 and "SYNTHETIC" not in json.dumps(f.logs)
        finally:
            await f.close()
    run(exercise())


def test_manager_html_failure_uses_pdf_and_quality_over_format(tmp_path):
    from citationclaw.core.pdf_parser import fitz
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40,40), TITLE+"\nAlice Example and Bob Example\nIntroduction\nWe compare a baseline [1].\nReferences\n[1] Synthetic Reference for Offline Evaluation. 2024c.")
        data = pdf.tobytes()
    def handler(request):
        return httpx.Response(200, content=b'<html>Abstract only</html>' if request.url.path == '/html' else data,
            headers={"content-type":"text/html" if request.url.path == '/html' else "application/pdf"})
    async def exercise():
        f = FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        m = FullTextManager(fetcher=f, output_dir=tmp_path)
        try:
            result = await m.acquire(identity(), [candidate(url="https://example.org/html"), candidate("pdf", url="https://example.org/pdf")], target=TARGET, require_target_citations=True)
            assert result.document.source_type == "pdf" and result.status == "partial"
            assert result.attempts[0]["status"] == "unsupported_html" and len(result.attempts) == 2
        finally:
            await m.close()
    run(exercise())


def test_manager_key_budget_and_version_skip_do_not_block_html(tmp_path):
    async def exercise():
        f = FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=(FIXTURES/'stage2_article.html').read_bytes(), headers={"content-type":"text/html"})) ))
        m = FullTextManager(fetcher=f, api_key="SYNTHETIC", format_order=("tei_xml","html","pdf"), output_dir=tmp_path)
        c = candidate("tei_xml", url="https://content.openalex.org/works/W1.grobid-xml", requires_api_key=True)
        try:
            result = await m.acquire(identity(), [c, candidate()])
            assert result.status == "ok" and result.attempts[0]["status"] == "cost_budget_exhausted"
            assert len(f.logs) == 2 and m.content_reserved == 0
            result = await m.acquire(identity(), [candidate()], required_version_id="version:another")
            assert result.status == "failed" and result.attempts[0]["status"] == "version_mismatch"
        finally:
            await m.close()
    run(exercise())


def test_raw_unknown_license_not_saved(tmp_path):
    async def exercise():
        f = FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=(FIXTURES/'stage2_article.html').read_bytes(), headers={"content-type":"text/html"})) ))
        m = FullTextManager(fetcher=f, save_raw=True, output_dir=tmp_path)
        try:
            result = await m.acquire(identity(), [candidate()])
            assert result.document.raw_document_path is None and not (tmp_path/'raw_documents').exists()
        finally:
            await m.close()
    run(exercise())


@pytest.mark.parametrize("kind", ["html", "tei_xml"])
def test_raw_quote_and_joint_attribution_enforced(kind):
    doc = parsed(kind)
    doc.identity_status = "matched"
    contexts = citation_contexts(doc, TARGET)
    joint = next(c for c in contexts if c.get("joint_citation"))
    base = {"paragraph_id":joint["paragraph_id"], "original_quote":joint["text"], "verification_status":"verified"}
    item = bind_verified_items([base], contexts, doc)[0]
    assert item["verification_status"] == "uncertain" and item["include_in_positive_findings"] is False
    assert not bind_verified_items([{**base,"original_quote":"Invented quotation [1]"}], contexts, doc)
    assert not bind_verified_items([{**base,"original_quote":"Prior artificial work"}], contexts, doc)
    confirmed = bind_verified_items([{**base,"attributable_to_target":True}], contexts, doc)[0]
    assert confirmed["verification_status"] == "verified"


@pytest.mark.parametrize("kind", ["html", "tei_xml"])
def test_phase4_shared_flow_and_no_pdf_download(tmp_path, monkeypatch, kind):
    from citationclaw.app.config_manager import AppConfig
    from citationclaw.skills.base import SkillContext
    from citationclaw.skills.phase4_citation_extract import CitationExtractSkill
    doc = parsed(kind)
    doc.identity_status = "matched"
    source = tmp_path/'input.jsonl'
    source.write_text(json.dumps({"Paper_Title":TITLE,"Target_Paper_ID":TARGET['canonical_paper_id'],"Citing_Paper_ID":doc.canonical_paper_id})+'\n',encoding='utf-8')
    async def fake_model(ctx, prompts, model, citing, target, contexts):
        c = next(c for c in contexts if c.get('reference_id') and c.get('match_type')=='direct' and not c.get('joint_citation'))
        return [{"paragraph_id":c['paragraph_id'],"section":c['section'],"sentence":c['text'],"original_quote":c['text'],
                 "summary":"Offline mock comparison","purpose":"实验比较","sentiment":"中性","verification_status":"verified"}]
    skill = CitationExtractSkill()
    monkeypatch.setattr(skill,'_llm_extract',fake_model)
    from citationclaw.core.pdf_downloader import PDFDownloader
    monkeypatch.setattr(PDFDownloader,'download',AsyncMock(side_effect=AssertionError('No PDF allowed')))
    result=run(skill.run(SkillContext(AppConfig(openai_api_key='synthetic-key'),lambda _:None),input_file=source,
        output_file=tmp_path/'out.jsonl',target_title=TARGET['title'],target_metadata_map={TARGET['canonical_paper_id']:TARGET},unified_documents=[doc]))
    row=json.loads((tmp_path/'out.jsonl').read_text(encoding='utf-8'))
    item=row['Citation_Descriptions'][0]
    assert item['source_type']==kind and item['content_hash']==doc.content_hash and item['source_locator']
    assert item['purpose']=='实验比较' and item['include_in_positive_findings'] is False
    assert result.data['extracted']==1


def test_phase4_unconfigured_is_not_empty_success(tmp_path):
    from citationclaw.app.config_manager import AppConfig
    from citationclaw.skills.base import SkillContext
    from citationclaw.skills.phase4_citation_extract import CitationExtractSkill
    source=tmp_path/'input.jsonl';source.write_text(json.dumps({'Paper_Title':TITLE})+'\n',encoding='utf-8')
    run(CitationExtractSkill().run(SkillContext(AppConfig(),lambda _:None),input_file=source,output_file=tmp_path/'out.jsonl',
        target_title=TARGET['title'],unified_documents=[parsed()]))
    row=json.loads((tmp_path/'out.jsonl').read_text(encoding='utf-8'))
    assert row['Citation_Evidence_Status']=='not_configured' and row['Citation_Evidence'] and not row['Citation_Descriptions']


def test_phase2_supplied_document_skips_legacy_pdf(tmp_path, monkeypatch):
    from citationclaw.app.config_manager import AppConfig
    from citationclaw.skills.base import SkillContext
    from citationclaw.skills.phase2_pdf_authors import PDFAuthorsSkill
    record={'relation_id':'t::c','paper':{'paper_title':TITLE},'metadata':{'authors':[{'name':'Alice Example','affiliation':'Reliable database affiliation'}]},
            'canonical_title':TARGET['title'],'self_citation':{},'api_authors_snapshot':[]}
    source=tmp_path/'input.jsonl';source.write_text(json.dumps(record)+'\n',encoding='utf-8')
    skill=PDFAuthorsSkill();monkeypatch.setattr(skill,'_prepare',AsyncMock(side_effect=AssertionError('PDF should not be requested')))
    result=run(skill.run(SkillContext(AppConfig(),lambda _:None),input_file=source,output_file=tmp_path/'out.jsonl',unified_documents=[parsed()]))
    row=json.loads((tmp_path/'out.jsonl').read_text(encoding='utf-8'))
    assert row['unified_document']['source_type']=='html' and result.data['pdf_paths']==[None]
    assert row['metadata']['authors'][0]['affiliation']=='Reliable database affiliation'


def test_html_locators_refer_to_original_dom_before_noise_removal():
    from bs4 import BeautifulSoup
    data=(FIXTURES/'stage2_article.html').read_bytes().replace(b'<article class="ltx_document">',b'<div class="ads">advert</div><div class="ltx_document">').replace(b'</article>',b'</div>')
    doc=HTMLFullTextParser().parse(data,candidate())
    original=BeautifulSoup(data,'html.parser')
    for paragraph in doc.paragraphs:
        node=original.select_one(paragraph['source_locator']['css_path'])
        assert node is not None
        assert ' '.join(node.get_text(' ',strip=True).split())==paragraph['text']


def test_publisher_structured_profile_and_unknown_profile():
    data=(FIXTURES/'stage2_article.html').read_bytes().replace(b'class="ltx_document"',b'class="article-body"')
    assert HTMLFullTextParser().parse(data,candidate()).parse_status=='ok'
    data=data.replace(b'class="article-body"',b'class="unknown-layout"')
    assert HTMLFullTextParser().parse(data,candidate()).parse_status=='unsupported_html'


@pytest.mark.parametrize('kind',['html','tei_xml'])
def test_dangling_citations_mark_partial(kind):
    path=FIXTURES/('stage2_article.html' if kind=='html' else 'stage2_article.tei.xml')
    data=path.read_bytes().replace(b'#bib1',b'#bib_missing') if kind=='html' else path.read_bytes().replace(b'#b1',b'#missing')
    parser=HTMLFullTextParser() if kind=='html' else TEIFullTextParser()
    doc=parser.parse(data,candidate(kind))
    assert doc.parse_status=='partial' and doc.completeness_status=='partial'
    assert any(w.startswith('unresolved_bibliography') for w in doc.warnings)


def test_fetch_follows_no_subresources_and_raw_gzip_limit():
    data=(FIXTURES/'stage2_article.tei.xml').read_bytes()
    calls=[]
    def handler(request):
        calls.append(str(request.url));return httpx.Response(200,content=gzip.compress(data),headers={'content-type':'application/xml'})
    async def exercise():
        f=FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        try:
            assert (await f.fetch(candidate('tei_xml'))).data==data
            assert len(calls)==1
            f.max_bytes=1000
            with pytest.raises(FetchError) as caught:
                await f.fetch(candidate('tei_xml'))
            assert caught.value.status=='too_large'
        finally:await f.close()
    run(exercise())


def test_fetch_redirect_limit_and_request_budget():
    async def exercise():
        f=FullTextFetcher(max_redirects=1,client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(302,headers={'location':'/other'}))))
        try:
            with pytest.raises(FetchError) as caught:await f.fetch(candidate())
            assert caught.value.status=='redirect_failed' and f.requests==2
            f.max_requests=2
            with pytest.raises(FetchError) as caught:await f.fetch(candidate())
            assert caught.value.status=='budget_exhausted'
        finally:await f.close()
    run(exercise())


def test_content_api_requires_key_then_charges_local_budget(tmp_path):
    data=(FIXTURES/'stage2_article.tei.xml').read_bytes()
    async def exercise():
        f=FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=data,headers={'content-type':'application/xml'}))))
        m=FullTextManager(fetcher=f,content_budget_usd=.01,output_dir=tmp_path)
        c=candidate('tei_xml',url='https://content.openalex.org/works/W1.grobid-xml',requires_api_key=True)
        try:
            result=await m.acquire(identity(),[c]);assert result.attempts[0]['status']=='not_configured' and f.requests==0
            m.api_key='SYNTHETIC'
            result=await m.acquire(identity(),[c]);assert result.status=='ok' and m.content_reserved==.01
            assert c.access_status=='available' and c.fulltext_verified
            result=await m.acquire(identity(),[c]);assert result.attempts[0]['status']=='cost_budget_exhausted' and f.requests==1
            assert 'SYNTHETIC' not in json.dumps(m.logs+f.logs)
        finally:await m.close()
    run(exercise())


def test_manager_prefers_pdf_with_target_over_html_without_target(tmp_path):
    from citationclaw.core.pdf_parser import fitz
    with fitz.open() as pdf:
        page=pdf.new_page();page.insert_text((40,40),TITLE+'\nAlice Example and Bob Example\nIntroduction\nWe compare the baseline [1].\nReferences\n[1] Synthetic Reference for Offline Evaluation. 2024c.')
        pdf_data=pdf.tobytes()
    html=(FIXTURES/'stage2_article.html').read_bytes().replace(b'Synthetic Reference for Offline Evaluation',b'Unrelated Reference Title')
    def handler(r):return httpx.Response(200,content=html if r.url.path=='/html' else pdf_data,headers={'content-type':'text/html' if r.url.path=='/html' else 'application/pdf'})
    async def exercise():
        f=FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        m=FullTextManager(fetcher=f,output_dir=tmp_path)
        try:
            # A different explicit DOI prevents a title-only false match.
            other_target={k:v for k,v in TARGET.items() if k!='doi'}
            result=await m.acquire(identity(),[candidate(url='https://example.org/html'),candidate('pdf',url='https://example.org/pdf')],target=other_target,require_target_citations=True)
            assert result.document.source_type=='pdf' and len(result.attempts)==2
        finally:await m.close()
    run(exercise())


def test_phase4_pdf_uses_same_extraction_and_binds_marker(tmp_path,monkeypatch):
    from citationclaw.core.pdf_parser import fitz
    from citationclaw.skills.phase4_citation_extract import CitationExtractSkill
    from citationclaw.skills.base import SkillContext
    from citationclaw.app.config_manager import AppConfig
    with fitz.open() as pdf:
        page=pdf.new_page();page.insert_text((40,40),TITLE+'\nAlice Example and Bob Example\nIntroduction\nWe compare the baseline [1].\nReferences\n[1] Charlie Example. 2024c. Synthetic Reference for Offline Evaluation.')
        doc=PDFDocumentAdapter().parse(pdf.tobytes(),candidate('pdf'))
    doc.identity_status='matched'
    skill=CitationExtractSkill()
    async def fake(ctx,prompts,model,citing,target,contexts):
        c=next(c for c in contexts if c.get('match_type')=='direct')
        return [{'paragraph_id':c['paragraph_id'],'section':c['section'],'sentence':c['text'],'original_quote':c['text'],
                 'summary':'Mock comparison','purpose':'实验比较','sentiment':'中性','verification_status':'verified'}]
    monkeypatch.setattr(skill,'_llm_extract',fake)
    source=tmp_path/'in.jsonl';source.write_text(json.dumps({'Paper_Title':TITLE})+'\n',encoding='utf-8')
    result=run(skill.run(SkillContext(AppConfig(openai_api_key='fixture'),lambda _:None),input_file=source,output_file=tmp_path/'out.jsonl',target_title=TARGET['title'],unified_documents=[doc]))
    item=json.loads((tmp_path/'out.jsonl').read_text(encoding='utf-8'))['Citation_Descriptions'][0]
    assert item['source_type']=='pdf' and item['citation_marker']=='[1]' and item['page_number']==1
    assert item['include_in_positive_findings'] is False and result.data['extracted']==1


def test_unified_document_roundtrip_required_fields():
    doc=parsed()
    restored=UnifiedDocument.from_dict(json.loads(json.dumps(doc.to_dict())))
    assert restored.to_dict()==doc.to_dict()
    expected={'document_id','canonical_paper_id','version_id','title','authors','source_provider','source_type','source_url','retrieved_at','content_hash','parser_version','parse_status','completeness_status','abstract','sections','paragraphs','tables','references','citation_mentions','raw_document_path'}
    assert expected <= doc.to_dict().keys()


def test_stage2_cli_offline_and_no_overwrite(tmp_path):
    import subprocess,sys
    root=Path(__file__).resolve().parents[1]
    manifest=tmp_path/'manifest.json'
    manifest.write_text(json.dumps([{'identity':identity().to_dict(),'candidate':candidate().to_dict(),'path':str(FIXTURES/'stage2_article.html'),'data_kind':'offline_fixture'}]),encoding='utf-8')
    target=tmp_path/'target.json';target.write_text(json.dumps(TARGET),encoding='utf-8')
    cmd=[sys.executable,'-X','utf8',str(root/'scripts/read_fulltext.py'),'--local-manifest',str(manifest),'--target-metadata',str(target),'--output-dir',str(tmp_path/'out')]
    result=subprocess.run(cmd,capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    for name in ['unified_documents.jsonl','fulltext_acquisition_log.jsonl','citation_contexts.jsonl','citation_evidence.jsonl']:
        assert (tmp_path/'out'/name).is_file()
    status=json.loads((tmp_path/'out/run_manifest.jsonl').read_text(encoding='utf-8'))
    assert status['pdf_download_requests']==0 and status['mode']=='local_replay'
    assert not (tmp_path/'out/citation_evidence.jsonl').read_text(encoding='utf-8')
    assert subprocess.run(cmd,capture_output=True,timeout=15).returncode!=0


def test_table_quote_cannot_alone_establish_adoption():
    doc=parsed();doc.identity_status='matched'
    contexts=citation_contexts(doc,TARGET)
    table=next(c for c in contexts if c.get('table_id'))
    items=bind_verified_items([{'paragraph_id':table['paragraph_id'],'original_quote':table['text'],
        'purpose':'方法采用','sentiment':'正向','verification_status':'verified','attributable_to_target':True}],contexts,doc)
    assert items[0]['purpose']=='方法采用'  # Preserve the mocked model label for audit.
    assert items[0]['include_in_positive_findings'] is False
    assert items[0]['exclusion_reason']=='table_only_requires_supporting_prose'


def test_existing_two_round_model_review_preserves_structured_ids(monkeypatch):
    import openai
    from citationclaw.skills.phase4_citation_extract import CitationExtractSkill
    from citationclaw.skills.base import SkillContext
    from citationclaw.app.config_manager import AppConfig
    from citationclaw.config.prompt_loader import PromptLoader
    doc=parsed();contexts=citation_contexts(doc,TARGET)
    context=next(c for c in contexts if c.get('reference_id') and not c.get('joint_citation') and c.get('match_type')=='direct')
    pid=context['paragraph_id'];calls=[]
    payloads=[{'items':[{'paragraph_id':pid,'sentence':context['text'],'summary':'离线模拟比较','citation_key':'[1]'}]},
              {'reviews':[{'paragraph_id':pid,'verdict':'accept','purpose':'实验比较','sentiment':'中性','summary':'离线模拟比较','attributable_to_target':True}]}]
    class FakeClient:
        def __init__(self,**kw):
            self.http=kw['http_client'];self.chat=SimpleNamespace(completions=SimpleNamespace(create=self.ask))
        async def ask(self,**kw):
            calls.append(kw)
            payload=payloads[min(len(calls)-1,1)]
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload,ensure_ascii=False)))])
        async def close(self):await self.http.aclose()
    monkeypatch.setattr(openai,'AsyncOpenAI',FakeClient)
    items=run(CitationExtractSkill()._llm_extract(SkillContext(AppConfig(openai_api_key='fixture'),lambda _:None),PromptLoader(),'fixture-model',TITLE,TARGET['title'],contexts))
    assert len(calls)==2 and items[0]['paragraph_id']==pid and items[0]['verification_status']=='verified'
    assert items[0]['original_quote'] in context['text']
    assert 'attributable_to_target' in calls[1]['messages'][0]['content']


def test_document_reference_scope_hash_and_phase4_loading(tmp_path):
    from citationclaw.skills.phase4_unified import load_document_ref
    from citationclaw.skills.phase4_citation_extract import CitationExtractSkill
    from citationclaw.skills.base import SkillContext
    from citationclaw.app.config_manager import AppConfig
    doc=parsed();doc.identity_status='matched'
    index=tmp_path/'documents.jsonl';index.write_text(json.dumps(doc.to_dict())+'\n',encoding='utf-8')
    ref={'index_path':str(index),'document_id':doc.document_id,'content_hash':doc.content_hash}
    assert load_document_ref(ref,tmp_path)['document_id']==doc.document_id
    with pytest.raises(ValueError,match='hash'):load_document_ref({**ref,'content_hash':'wrong'},tmp_path)
    with pytest.raises(ValueError,match='directory'):load_document_ref(ref,tmp_path/'subdirectory')
    source=tmp_path/'input.jsonl';source.write_text(json.dumps({'Paper_Title':TITLE,'UnifiedDocumentRef':ref})+'\n',encoding='utf-8')
    run(CitationExtractSkill().run(SkillContext(AppConfig(),lambda _:None),input_file=source,output_file=tmp_path/'out.jsonl',target_title=TARGET['title']))
    row=json.loads((tmp_path/'out.jsonl').read_text(encoding='utf-8'))
    assert row['Citation_Evidence_Status']=='not_configured' and row['Citation_Evidence']


@pytest.mark.parametrize('kind',['html','tei_xml'])
def test_new_evidence_survives_existing_report_flow(kind,tmp_path):
    import pandas as pd
    from citationclaw.core.evidence_audit import enrich_evidence
    from citationclaw.core.citation_identity import merge_descriptions
    from citationclaw.core.dashboard_generator import DashboardGenerator
    from citationclaw.core.work_citation_report import build_work_analyses
    doc=parsed(kind);doc.identity_status='matched'
    ctx=next(c for c in citation_contexts(doc,TARGET) if c.get('match_type')=='direct' and not c.get('joint_citation') and not c.get('table_id'))
    item=bind_verified_items([{'paragraph_id':ctx['paragraph_id'],'section':ctx['section'],'sentence':ctx['text'],'original_quote':ctx['text'],
        'summary':'Fixture comparison','purpose':'实验比较','sentiment':'中性','verification_status':'verified'}],[ctx],doc)[0]
    item['source_url']='https://example.org/paper?arnumber=123&api_key=SYNTHETIC'
    item=enrich_evidence(item)
    assert item['source_url']=='https://example.org/paper?arnumber=123'
    row={'Target_Paper_ID':'target','Citing_Paper_ID':'citing','Citing_Paper':TARGET['title'],'Paper_Title':TITLE,'Paper_Link':'https://example.org/paper','PDF_Download':False,
         'citing_desc_source':kind,'Citing_Description':'Fixture comparison','Citation_Descriptions':[item]}
    frame=merge_descriptions(pd.DataFrame([row]),[row])
    generator=DashboardGenerator.__new__(DashboardGenerator);generator.log=lambda _:None
    pairs=generator._load_citing_data(tmp_path/'unused.xlsx',frame=frame)[3]
    assert len(pairs)==1 and pairs[0]['source_locator']==item['source_locator']
    works=build_work_analyses([row],pairs)
    saved=works[0]['evidence'][0]
    for field in ['document_id','source_type','version_id','content_hash','source_locator','matched_reference','citation_marker','source_url']:
        assert saved[field]==item[field]
    assert saved['include_in_positive_findings'] is False


def test_fetch_total_deadline_cancels_stalled_stream():
    closed=[]
    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'<html>'
            await asyncio.get_running_loop().create_future()
        async def aclose(self):closed.append(True)
    async def exercise():
        f=FullTextFetcher(timeout=.01,client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,stream=Stalled(),headers={'content-type':'text/html'}))))
        try:
            with pytest.raises(FetchError) as caught:await f.fetch(candidate())
            assert caught.value.status=='temporarily_failed' and 'total timeout' in str(caught.value)
            assert closed
        finally:await f.close()
    run(exercise())


def test_content_auth_requires_https_before_any_transport():
    calls=[]
    async def exercise():
        f=FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r:calls.append(r))))
        try:
            with pytest.raises(FetchError):
                await f.fetch(candidate('tei_xml',url='http://content.openalex.org/works/W1.grobid-xml',requires_api_key=True),api_key='SYNTHETIC')
            assert calls==[]
        finally:await f.close()
    run(exercise())


@pytest.mark.parametrize('alias,arxiv,expected',[(True,None,True),(False,'2201.00001v1',True),(False,None,False)])
def test_reference_matching_respects_known_version_ids(alias,arxiv,expected):
    from citationclaw.core.unified_citations import target_references
    doc=parsed();doc.references[0]['doi']='10.9999/known-preprint'
    doc.references[0]['arxiv_id']=arxiv
    target={**TARGET,'arxiv_id':'2201.00001','external_ids':{'doi':['10.9999/known-preprint']} if alias else {}}
    assert bool(target_references(doc,target)) is expected


def test_bibliography_only_pdf_does_not_satisfy_target_evidence(tmp_path):
    from citationclaw.core.pdf_parser import fitz
    with fitz.open() as pdf:
        page=pdf.new_page();page.insert_text((40,40),TITLE+'\nAlice Example and Bob Example\nIntroduction\nThis is a description without any citation in the body.\nReferences\n[1] Charlie Example. 2024c. Synthetic Reference for Offline Evaluation.')
        data=pdf.tobytes()
    async def exercise():
        f=FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=data,headers={'content-type':'application/pdf'}))))
        m=FullTextManager(fetcher=f,output_dir=tmp_path)
        try:
            result=await m.acquire(identity(),[candidate('pdf')],target=TARGET,require_target_citations=True)
            assert result.document is not None
            assert result.attempts[0]['target_citation_found'] is False
            assert result.status=='partial'
        finally:await m.close()
    run(exercise())
