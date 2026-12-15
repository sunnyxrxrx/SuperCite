"""Synthetic cache engineering fixtures; no remote API or real model outputs."""
import asyncio
import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import httpx
import pytest
from citationclaw.core.shared_cache import SharedCache
from citationclaw.core.resource_metrics import ResourceMetrics
from citationclaw.core.fulltext_manager import FullTextManager
from citationclaw.core.fulltext_fetcher import FullTextFetcher
from citationclaw.core.document_schema import PaperIdentity,SourceCandidate,normalize_title
from citationclaw.core.selective_reader import DocumentReader,initial_contexts
from citationclaw.core.evidence_cache import analyze_cached,analysis_version
from citationclaw.core.fulltext_cache import catalog

FIX=Path(__file__).parent/'fixtures'
TITLE='Synthetic scholarly article for offline parser verification'
TARGET={'canonical_paper_id':'doi:10.9999/offline-target','title':'Synthetic Reference for Offline Evaluation','doi':'10.9999/offline-target'}

def run(c):
    loop=asyncio.new_event_loop()
    try:return loop.run_until_complete(c)
    finally:loop.close()

def identity():return PaperIdentity('doi:10.9999/offline-article',TITLE,normalize_title(TITLE),authors=[{'name':'Alice Example'},{'name':'Bob Example'}],doi='10.9999/offline-article',identity_status='resolved')
def candidate(**kw):return SourceCandidate(**dict(source_id='fixture:html',canonical_paper_id=identity().canonical_paper_id,version_id='fixture:v1',provider='fixture',url='https://example.org/article',source_type='html',identity_status='resolved',license='cc-by',**kw))

def make_manager(cache,metrics,requests,**kw):
    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200,content=(FIX/'stage2_article.html').read_bytes(),headers={'content-type':'text/html'})
    fetcher=FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return FullTextManager(fetcher=fetcher,shared_cache=cache,metrics=metrics,**kw)

@pytest.mark.parametrize('layer',['L1','L2','L3','L4','L5'])
def test_cross_instance_cache_and_expiry(tmp_path,layer):
    clock=[100.]
    cache=SharedCache(tmp_path,clock=lambda:clock[0]);cache.put(layer,'key',{'data':'fixture'},ttl=10)
    assert SharedCache(tmp_path,clock=lambda:clock[0]).get(layer,'key')=={'data':'fixture'}
    clock[0]=111
    assert cache.get(layer,'key') is None and cache.stats[layer]['expired']==1

def test_schema_refresh_corruption_and_atomic_payload(tmp_path):
    cache=SharedCache(tmp_path);cache.put('L4','p',{'hello':'fixture'},schema='parser-v1')
    assert cache.get('L4','p',schema='parser-v2') is None
    assert cache.get('L4','p',schema='parser-v1',refresh=True) is None
    with cache.connection() as db:path=db.execute("SELECT path FROM entries WHERE layer='L4'").fetchone()[0]
    (cache.root/path).write_bytes(b'bad')
    assert cache.get('L4','p',schema='parser-v1') is None
    assert cache.stats['L4']['corrupt']==1
    cache.put('L4','p',{'hello':'repaired'},schema='parser-v1')
    assert cache.get('L4','p',schema='parser-v1')['hello']=='repaired'
    assert not list((cache.root/'blobs').rglob('*.tmp'))

def test_failure_separate_bounded_and_not_semantic_empty(tmp_path):
    clock=[100.];cache=SharedCache(tmp_path,clock=lambda:clock[0])
    cache.record_failure('edge',{'type':'TimeoutError'},ttl=99999)
    assert cache.get('L5','edge') is None
    assert cache.failure('edge')['retry_after']==400
    clock[0]=401
    assert cache.failure('edge') is None

def test_cold_hot_and_parser_change(tmp_path):
    async def exercise():
        requests=[]
        cache=SharedCache(tmp_path/'shared')
        m=make_manager(cache,ResourceMetrics(),requests)
        first=await m.acquire(identity(),[candidate()],target=TARGET,require_target_citations=True)
        assert first.status=='ok' and m.metrics.counts['parse_count']==1
        await m.close()
        metrics=ResourceMetrics();m=make_manager(SharedCache(tmp_path/'shared'),metrics,requests)
        hot=await m.acquire(identity(),[candidate()],target=TARGET,require_target_citations=True)
        assert len(requests)==1 and metrics.counts['document_cache_hits']==1 and metrics.counts['parsed_cache_hits']==1
        assert first.document.document_id==hot.document.document_id
        await m.close()
        metrics=ResourceMetrics();m=make_manager(SharedCache(tmp_path/'shared'),metrics,requests,parser_versions={'html':'upgrade-fixture-v2'})
        changed=await m.acquire(identity(),[candidate()],target=TARGET,require_target_citations=True)
        assert len(requests)==1 and metrics.counts['parse_count']==1 and metrics.counts['document_cache_hits']==1
        assert changed.document.parser_version!=first.document.parser_version
        await m.close()
    run(exercise())

def test_same_document_different_target_separate_evidence(tmp_path):
    from citationclaw.core.unified_citations import citation_contexts
    async def exercise():
        cache=SharedCache(tmp_path/'shared');metrics=ResourceMetrics();calls=[]
        m=make_manager(cache,metrics,[]);result=await m.acquire(identity(),[candidate()]);doc=result.document
        contexts=citation_contexts(doc,TARGET);c=next(c for c in contexts if c.get('match_type')=='direct' and not c.get('joint_citation') and not c.get('table_id'))
        async def analyze():
            calls.append(True)
            return [{'paragraph_id':c['paragraph_id'],'original_quote':c['text'],'purpose':'实验比较','sentiment':'中性','summary':'Offline fixture','verification_status':'verified'}]
        one=await analyze_cached(cache,metrics,doc,TARGET,contexts,'analysis:v1',analyze)
        two=await analyze_cached(cache,metrics,doc,TARGET,contexts,'analysis:v1',analyze)
        assert one[1]=='miss' and two[1]=='hit' and len(calls)==1
        other={**TARGET,'canonical_paper_id':'fixture:another-target'}
        await analyze_cached(cache,metrics,doc,other,contexts,'analysis:v1',analyze)
        await analyze_cached(cache,metrics,doc,TARGET,contexts,'analysis:v2',analyze)
        assert len(calls)==3
        assert metrics.counts['evidence_cache_hits']==1
        await m.close()
    run(exercise())

def test_reader_budget_markers_and_tools(tmp_path):
    async def exercise():
        m=make_manager(SharedCache(tmp_path),ResourceMetrics(),[])
        doc=(await m.acquire(identity(),[candidate()])).document
        reader=DocumentReader(doc,budget=500)
        result=reader.locate_citation(TARGET)
        assert result['used_chars']<=500 and all(c['citation_marker'] in c['text'] for c in result['items'])
        p=doc.paragraphs[0]
        assert DocumentReader(doc).get_paragraph(p['paragraph_id'])['items'][0]['source_locator']==p['source_locator']
        assert DocumentReader(doc).get_section(p['section_id'])['items']
        assert DocumentReader(doc).get_table(doc.tables[0]['table_id'])['items']
        assert DocumentReader(doc).find_reference(TARGET)['items']
        assert DocumentReader(identity=identity().to_dict()).get_document_overview()['items'][0]['fulltext_loaded'] is False
        for level in range(5):assert DocumentReader(doc,budget=300).expand_context(TARGET,level)['used_chars']<=300
        limited,scope=initial_contexts(doc,TARGET,budget=1500)
        assert scope['used_chars']<=1500 and any(c.get('match_type')=='direct' for c in limited)
        await m.close()
    run(exercise())

def test_no_license_no_persistent_fulltext(tmp_path):
    async def exercise():
        cache=SharedCache(tmp_path);requests=[]
        c=candidate();c.license=None
        m=make_manager(cache,ResourceMetrics(),requests);await m.acquire(identity(),[c]);await m.close()
        m=make_manager(SharedCache(tmp_path),ResourceMetrics(),requests);await m.acquire(identity(),[c]);await m.close()
        assert len(requests)==2
        with cache.connection() as db:assert db.execute("SELECT count(*) FROM entries WHERE layer IN ('L3','L4')").fetchone()[0]==0
    run(exercise())

def test_catalog_uses_resolver_and_no_title_collision(tmp_path):
    cache=SharedCache(tmp_path)
    a={'title':TITLE,'doi':'10.9999/a','pdf_url':'https://example.org/a.pdf'}
    b={'title':TITLE,'doi':'10.9999/b','pdf_url':'https://example.org/b.pdf'}
    first=catalog(cache,[a,b]);second=catalog(cache,[a,b])
    assert len(first[0].identities)==2 and len(second[2])==2
    assert cache.stats['L1']['hit']==2 and cache.stats['L2']['hit']>=2


def test_concurrent_document_singleflight(tmp_path):
    calls=[]
    async def handler(request):
        calls.append(True);await asyncio.sleep(.01)
        return httpx.Response(200,content=(FIX/'stage2_article.html').read_bytes(),headers={'content-type':'text/html'})
    async def exercise():
        managers=[FullTextManager(fetcher=FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler))),shared_cache=SharedCache(tmp_path),metrics=ResourceMetrics()) for _ in range(2)]
        try:
            results=await asyncio.gather(*(m.acquire(identity(),[candidate()]) for m in managers))
            assert all(r.document for r in results) and len(calls)==1
            assert sum(m.metrics.counts['parse_count'] for m in managers)==1
        finally:
            for m in managers:await m.close()
    run(exercise())


def test_technical_http_failure_cooldown_not_permanent(tmp_path):
    calls=[]
    def handler(request):
        calls.append(True)
        return httpx.Response(429) if len(calls)==1 else httpx.Response(200,content=(FIX/'stage2_article.html').read_bytes(),headers={'content-type':'text/html'})
    async def exercise():
        cache=SharedCache(tmp_path)
        for refresh,expected in [(False,'temporarily_failed'),(False,'retry_deferred'),(True,'usable')]:
            m=FullTextManager(fetcher=FullTextFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler))),shared_cache=cache,metrics=ResourceMetrics(),refresh_documents=refresh)
            result=await m.acquire(identity(),[candidate()])
            assert result.attempts[0]['status']==expected
            await m.close()
        assert len(calls)==2
        with cache.connection() as db:assert db.execute("SELECT count(*) FROM entries WHERE layer='L5'").fetchone()[0]==0
    run(exercise())


def test_local_material_reparse_needs_no_content_key(tmp_path):
    material=FIX/'stage2_article.tei.xml'
    c=candidate();c.source_type='tei_xml';c.url='https://content.openalex.org/works/W1.grobid-xml';c.requires_api_key=True;c.license=None
    async def exercise():
        for tag,parse in [('',1),('',0),('new-parser',1)]:
            metrics=ResourceMetrics()
            m=FullTextManager(shared_cache=SharedCache(tmp_path),metrics=metrics,local_materials={c.source_id:{'path':str(material)}},parser_versions={'tei_xml':tag})
            try:
                result=await m.acquire(identity(),[copy.deepcopy(c)])
                assert result.document and m.fetcher.requests==0 and m.content_reserved==0
                assert metrics.counts['parse_count']==parse
            finally:await m.close()
    run(exercise())


def test_broken_sqlite_disables_cache_without_overwriting(tmp_path):
    (tmp_path/'index.sqlite3').write_bytes(b'controlled broken index')
    before=(tmp_path/'index.sqlite3').read_bytes()
    cache=SharedCache(tmp_path)
    assert cache.enabled is False and cache.get('L1','x') is None
    assert (tmp_path/'index.sqlite3').read_bytes()==before


def test_metadata_legacy_facade_uses_identity_not_title(tmp_path):
    from citationclaw.core.metadata_cache import MetadataCache
    async def exercise():
        cache=SharedCache(tmp_path)
        one=MetadataCache(shared_cache=cache)
        await one.update('10.9999/a',TITLE,{'doi':'10.9999/a','authors':['fixture']})
        two=MetadataCache(shared_cache=SharedCache(tmp_path))
        assert (await two.get(doi='10.9999/a'))['doi']=='10.9999/a'
        assert await two.get(doi='10.9999/b',title=TITLE) is None
        assert await two.get(title=TITLE) is None
    run(exercise())


def test_model_errors_and_empty_results_not_cached_as_verified(tmp_path):
    async def exercise():
        m=make_manager(SharedCache(tmp_path),ResourceMetrics(),[])
        doc=(await m.acquire(identity(),[candidate()])).document
        from citationclaw.core.unified_citations import citation_contexts
        contexts=citation_contexts(doc,TARGET);calls=[]
        async def failed():calls.append(True);return None
        a=await analyze_cached(m.shared_cache,m.metrics,doc,TARGET,contexts,'v1',failed)
        b=await analyze_cached(m.shared_cache,m.metrics,doc,TARGET,contexts,'v1',failed)
        assert a[1]=='failed' and b[1]=='retry_deferred' and len(calls)==1
        async def empty():return []
        assert (await analyze_cached(m.shared_cache,m.metrics,doc,TARGET,contexts,'v2',empty))[0]==[]
        with m.shared_cache.connection() as db:assert db.execute("SELECT count(*) FROM entries WHERE layer='L5'").fetchone()[0]==0
        await m.close()
    run(exercise())


def test_lazy_budget_keeps_unknowns_and_never_ranks_praise():
    from citationclaw.core.lazy_reading import plan_relations
    rows=[{'Citing_Paper_ID':'c','Target_Paper_ID':'a','Sentiment':'负向'},
          {'Citing_Paper_ID':'c','Target_Paper_ID':'b','Sentiment':'正向'},
          {'Citing_Paper_ID':'d','Target_Paper_ID':'a','Open_Access':True}]
    plan=plan_relations(rows,fulltext_budget=1)
    assert [p['selected'] for p in plan]==[True,True,False]
    assert plan[2]['reason']=='fulltext_budget' and all(not p['fulltext_checked'] for p in plan)
    assert plan_relations(rows,fulltext_budget=0)[0]['reason']=='fulltext_budget'


def test_resource_tokens_and_cost_unknown_when_not_observed():
    metrics=ResourceMetrics();metrics.model_audit({'event':'model_request'})
    assert metrics.snapshot()['llm_input_tokens'] is None and metrics.snapshot()['api_cost'] is None
    metrics.model_audit({'event':'model_response','response':{'usage':{'prompt_tokens':5,'completion_tokens':3}}})
    assert metrics.snapshot()['llm_input_tokens']==5 and metrics.snapshot()['llm_output_tokens']==3


def test_analysis_fingerprint_changes_model_parser_and_reading_policy(tmp_path):
    from citationclaw.app.config_manager import AppConfig
    async def exercise():
        m=make_manager(SharedCache(tmp_path),ResourceMetrics(),[])
        doc=(await m.acquire(identity(),[candidate()])).document
        config=AppConfig(openai_model='fixture-a',dashboard_model='fixture-a')
        original=analysis_version(config,doc)
        assert original!=analysis_version(config.model_copy(update={'dashboard_model':'fixture-b'}),doc)
        assert original!=analysis_version(config,doc,reading_budget=2000)
        changed=copy.deepcopy(doc);changed.parser_version='parser-2'
        assert original!=analysis_version(config,changed)
        await m.close()
    run(exercise())


def test_phase2_deferred_makes_no_downloader(tmp_path,monkeypatch):
    from citationclaw.skills.phase2_pdf_authors import PDFAuthorsSkill
    from citationclaw.skills.base import SkillContext
    from citationclaw.app.config_manager import AppConfig
    from unittest.mock import AsyncMock
    row={'relation_id':'a::c','paper':{'paper_title':TITLE},'metadata':{'doi':'10.9999/offline-article'},'canonical_title':TARGET['title'],'self_citation':{},'api_authors_snapshot':[]}
    source=tmp_path/'in.jsonl';source.write_text(json.dumps(row)+'\n',encoding='utf-8')
    skill=PDFAuthorsSkill();monkeypatch.setattr(skill,'_prepare',AsyncMock(side_effect=AssertionError('No eager PDF work')))
    result=run(skill.run(SkillContext(AppConfig(fulltext_enabled=True,lazy_fulltext=True),lambda _:None),input_file=source,output_file=tmp_path/'out.jsonl'))
    saved=json.loads((tmp_path/'out.jsonl').read_text(encoding='utf-8'))
    assert saved['fulltext_status']=='deferred_pending_scope' and result.data['pdf_paths']==[None]


def test_scholar_facade_identity_scopes_success_only(tmp_path):
    from citationclaw.core.scholar_search_cache import ScholarSearchCache
    async def exercise():
        cache=ScholarSearchCache(tmp_path/'legacy.json',shared_cache=SharedCache(tmp_path/'shared'),analysis_version='fixture-model-v1')
        assert await cache.update(TITLE,[],status='ok_empty',canonical_paper_id='paper:a') is True
        assert cache.get_outcome(TITLE,canonical_paper_id='paper:a')['status']=='ok_empty'
        assert cache.get_outcome(TITLE,canonical_paper_id='paper:b') is None
        assert await cache.update(TITLE,[],status='failed',canonical_paper_id='paper:b') is False
        assert cache.get_outcome(TITLE,canonical_paper_id='paper:b') is None
        assert not (tmp_path/'legacy.json').exists()
    run(exercise())


def test_cache_metrics_denominator_excludes_invalid_json_hits(tmp_path):
    cache=SharedCache(tmp_path)
    cache.put_bytes('L1','broken',b'not-json')
    assert cache.get('L1','broken') is None
    assert cache.metrics()['levels']['L1']['hit_rate']==0


def test_phase4_zero_scope_never_fetches(tmp_path,monkeypatch):
    from unittest.mock import AsyncMock
    from citationclaw.core.lazy_reading import LazyReadingSession
    from citationclaw.app.config_manager import AppConfig
    from citationclaw.skills.base import SkillContext
    from citationclaw.skills.phase4_citation_extract import CitationExtractSkill
    config=AppConfig(fulltext_enabled=True,fulltext_budget=0,cache_root=str(tmp_path/'shared'))
    manager=SimpleNamespace(fetcher=SimpleNamespace(logs=[]),logs=[],close=AsyncMock())
    session=LazyReadingSession(config,tmp_path/'out',manager=manager)
    monkeypatch.setattr(session,'document',AsyncMock(side_effect=AssertionError('Excluded record must not read fulltext')))
    source=tmp_path/'input.jsonl';source.write_text(json.dumps({'Paper_Title':TITLE,'Citing_Paper_ID':'c','Target_Paper_ID':'t'})+'\n',encoding='utf-8')
    run(CitationExtractSkill().run(SkillContext(config,lambda _:None),input_file=source,output_file=tmp_path/'out/results.jsonl',reading_session=session))
    saved=json.loads((tmp_path/'out/results.jsonl').read_text(encoding='utf-8'))
    assert saved['Citation_Evidence_Status']=='not_checked' and saved['Citation_Evidence']==[]
    assert (tmp_path/'out/cache_metrics.json').is_file()


def test_metadata_http_observer_is_scoped_and_measured():
    from citationclaw.core.resource_metrics import ACTIVE_METRICS
    from citationclaw.core.http_utils import make_async_client
    async def exercise():
        metrics=ResourceMetrics();token=ACTIVE_METRICS.set(metrics)
        try:client=make_async_client()
        finally:ACTIVE_METRICS.reset(token)
        try:
            for hook in client.event_hooks.get('request',[]):
                await hook(httpx.Request('GET','https://api.openalex.org/works/W1'))
            assert metrics.counts['metadata_api_requests']==1
        finally:await client.aclose()
    run(exercise())


def test_gateway_and_runtime_share_one_request_counter():
    from citationclaw.core.resource_metrics import ACTIVE_METRICS
    from citationclaw.core.metadata_gateway import MetadataGateway
    async def exercise():
        metrics=ResourceMetrics();token=ACTIVE_METRICS.set(metrics)
        gateway=MetadataGateway(metrics=metrics,request_budget=1)
        try:client=gateway.client('openalex')._client
        finally:ACTIVE_METRICS.reset(token)
        try:
            request=httpx.Request('GET','https://api.openalex.org/works/W1')
            for hook in client.event_hooks['request']:await hook(request)
            assert metrics.counts['metadata_api_requests']==1
            assert metrics.counts['source_discovery_requests']==1
            with pytest.raises(RuntimeError,match='budget exhausted'):
                for hook in client.event_hooks['request']:await hook(request)
            assert metrics.counts['metadata_api_requests']==1
        finally:await client.aclose()
    run(exercise())


def test_disabled_unified_metadata_cache_never_loads_legacy_file(tmp_path,monkeypatch):
    from citationclaw.app.config_manager import AppConfig
    from citationclaw.skills.base import SkillContext,SkillResult
    from citationclaw.skills.phase2_metadata import MetadataCollectionSkill
    import citationclaw.core.metadata_cache as module
    legacy=tmp_path/'private_legacy.json';legacy.write_text('preserve corrupt legacy',encoding='utf-8')
    monkeypatch.setattr(module,'CACHE_FILE',legacy)
    config=AppConfig(fulltext_enabled=True,cache_enabled=False,cache_root=str(tmp_path/'disabled'))
    async def prepare(ctx,kwargs,collector,cache):
        assert cache._shared is not None and not cache._shared.enabled
        assert await cache.get(title=TITLE) is None
        await cache.update(TARGET['doi'],TITLE,{'doi':TARGET['doi']})
        return SkillResult(name='phase2_metadata',data={})
    skill=MetadataCollectionSkill();monkeypatch.setattr(skill,'_prepare',prepare)
    run(skill.run(SkillContext(config,lambda _:None)))
    assert legacy.read_text(encoding='utf-8')=='preserve corrupt legacy'
    assert not (tmp_path/'disabled').exists()


def test_bounded_failure_retryability_distinguishes_access_and_rate_limit(tmp_path):
    cache=SharedCache(tmp_path)
    for key,details,retryable in [('rate',{'http_status':429},True),('access',{'http_status':403},False),
            ('missing',{'http_status':404},False),('timeout',{'type':'TimeoutError'},True),
            ('config',{'failure_status':'not_configured'},False)]:
        cache.record_failure(key,details)
        assert cache.failure(key)['retryable'] is retryable


def test_stage3_cli_offline_sdk_optional_and_hot_replay(tmp_path):
    import subprocess,sys
    root=Path(__file__).resolve().parents[1]
    target=tmp_path/'target.json';target.write_text(json.dumps(TARGET),encoding='utf-8')
    for name in ('cold','hot'):
        command=[sys.executable,'-X','utf8',str(root/'scripts/run_cached_study.py'),'--local-manifest',str(root/'test/fixtures/stage2_replay.json'),
            '--target-metadata',str(target),'--cache-root',str(tmp_path/'shared'),'--output-dir',str(tmp_path/name)]
        result=__import__('subprocess').run(command,capture_output=True,text=True,encoding='utf-8',timeout=20)
        assert result.returncode==0,result.stdout+result.stderr
    metrics=json.loads((tmp_path/'hot/acquisition_metrics.json').read_text(encoding='utf-8'))
    assert metrics['document_cache_hits']==1 and metrics['parsed_cache_hits']==1
    assert metrics['llm_call_count']==0 and metrics['html_fetch_count']==0
    analysis=[json.loads(line) for line in (tmp_path/'hot/citation_analysis.jsonl').read_text(encoding='utf-8').splitlines()]
    assert analysis[0]['Citation_Evidence_Status']=='not_configured'


def test_level1_cell_and_level3_section_include_table(tmp_path):
    async def exercise():
        m=make_manager(SharedCache(tmp_path),ResourceMetrics(),[])
        doc=(await m.acquire(identity(),[candidate()])).document
        cells=[c for c in DocumentReader(doc).locate_citation(TARGET)['items'] if c.get('table_id')]
        assert cells and cells[0]['reading_unit']=='table_cell' and '0.5' not in cells[0]['text']
        section=DocumentReader(doc).get_section(doc.tables[0]['section_id'])
        assert any(u.get('table_id') for u in section['items'])
        tiny=DocumentReader(doc,budget=1).locate_citation(TARGET)
        assert not tiny['items'] and tiny['budget_exhausted']
        await m.close()
    run(exercise())


def test_corrupt_raw_is_refetched_but_parsed_content_reused(tmp_path):
    async def exercise():
        requests=[];cache=SharedCache(tmp_path)
        m=make_manager(cache,ResourceMetrics(),requests);await m.acquire(identity(),[candidate()]);await m.close()
        with cache.connection() as db:
            rows=db.execute("SELECT key,path FROM entries WHERE layer='L3' AND schema='raw_document_v1'").fetchall()
        assert len(rows)==1
        (cache.root/rows[0][1]).write_bytes(b'controlled raw corruption')
        metrics=ResourceMetrics();m=make_manager(SharedCache(tmp_path),metrics,requests)
        result=await m.acquire(identity(),[candidate()])
        assert result.document and len(requests)==2 and metrics.counts['parsed_cache_hits']==1
        await m.close()
    run(exercise())


def test_metadata_alias_reuses_known_doi_across_id_lookup(tmp_path):
    from citationclaw.core.metadata_cache import MetadataCache
    async def exercise():
        cache=MetadataCache(shared_cache=SharedCache(tmp_path))
        await cache.update('10.9999/a',TITLE,{'doi':'10.9999/a','s2_id':'fixture-s2-id'})
        assert (await cache.get(canonical_paper_id='fixture-s2-id'))['doi']=='10.9999/a'
    run(exercise())


def test_different_versions_share_parse_but_not_evidence(tmp_path):
    from citationclaw.core.unified_citations import citation_contexts
    async def exercise():
        calls=[];network=[];metrics=ResourceMetrics();cache=SharedCache(tmp_path)
        m=make_manager(cache,metrics,network)
        docs=[]
        for version in ('v1','v2'):
            c=candidate();c.version_id=version
            doc=(await m.acquire(identity(),[c])).document;docs.append(doc)
            contexts=citation_contexts(doc,TARGET)
            context=next(x for x in contexts if x.get('match_type')=='direct' and not x.get('joint_citation') and not x.get('table_id'))
            async def analyze():
                calls.append(version)
                return [{'paragraph_id':context['paragraph_id'],'original_quote':context['text'],'purpose':'实验比较','sentiment':'中性','summary':'Fixture','verification_status':'verified'}]
            await analyze_cached(cache,metrics,doc,TARGET,contexts,'fixed-analysis',analyze)
        assert docs[0].document_id!=docs[1].document_id and docs[0].version_id!=docs[1].version_id
        assert len(calls)==2 and metrics.counts['parse_count']==1
        await m.close()
    run(exercise())


def test_verified_evidence_cache_can_be_read_without_key(tmp_path):
    from citationclaw.core.unified_citations import citation_contexts
    async def exercise():
        cache=SharedCache(tmp_path);metrics=ResourceMetrics();m=make_manager(cache,metrics,[])
        doc=(await m.acquire(identity(),[candidate()])).document
        contexts=citation_contexts(doc,TARGET);c=next(c for c in contexts if c.get('match_type')=='direct' and not c.get('joint_citation') and not c.get('table_id'))
        async def analyze():return [{'paragraph_id':c['paragraph_id'],'original_quote':c['text'],'purpose':'实验比较','sentiment':'中性','summary':'Fixture','verification_status':'verified'}]
        await analyze_cached(cache,metrics,doc,TARGET,contexts,'v1',analyze)
        async def forbidden():raise AssertionError('A hot evidence read must not invoke the model')
        result=await analyze_cached(cache,metrics,doc,TARGET,contexts,'v1',forbidden,configured=False)
        assert result[1]=='hit' and result[0]
        await m.close()
    run(exercise())
