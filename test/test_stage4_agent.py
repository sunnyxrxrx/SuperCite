"""Offline fixtures/fault injection only. Mock policies/models are not live course cases."""
import asyncio,copy,json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import httpx,pytest
from citationclaw.app.config_manager import AppConfig
from citationclaw.skills.base import SkillContext
from citationclaw.skills.phase4_citation_extract import CitationExtractSkill
from citationclaw.core.document_schema import PaperIdentity,PaperVersion,SourceCandidate,normalize_title
from citationclaw.core.shared_cache import SharedCache
from citationclaw.core.resource_metrics import ResourceMetrics
from citationclaw.core.fulltext_fetcher import FullTextFetcher
from citationclaw.core.fulltext_manager import FullTextManager
from citationclaw.core.lazy_reading import LazyReadingSession
from citationclaw.core.agent_runner import InvestigationRunner
from citationclaw.core.agent_policy import ActionProposal,FixedRulePolicy
from citationclaw.core.investigation_tools import ToolRegistry,FetchArgs
from citationclaw.core.investigation_state import InvestigationState,RelationBudget,BudgetExhausted
from citationclaw.core.agent_evidence import relation_outcome,grade_items,confirm_version
from citationclaw.core.investigation_report import render_section

FIX=Path(__file__).parent/'fixtures'

def test_jsonl_keeps_unicode_separators_inside_pdf_text(tmp_path):
    from scripts.read_fulltext import read
    from citationclaw.core.investigation_report import read_jsonl
    path=tmp_path/'documents.jsonl'
    records=[{'text':'a\x85b\u2028c\u2029d'}, {'text':'second'}]
    path.write_bytes(('\r\n'.join(json.dumps(r,ensure_ascii=False) for r in records)).encode('utf-8-sig'))
    assert read(path)==read_jsonl(path)==records

TITLE='Synthetic scholarly article for offline parser verification'
TARGET={'canonical_paper_id':'doi:10.9999/offline-target','title':'Synthetic Reference for Offline Evaluation','doi':'10.9999/offline-target'}
def run(c):
    loop=asyncio.new_event_loop()
    try:return loop.run_until_complete(c)
    finally:loop.close()
def identity():return PaperIdentity('doi:10.9999/offline-article',TITLE,normalize_title(TITLE),[{'name':'Alice Example'},{'name':'Bob Example'}],2024,doi='10.9999/offline-article',identity_status='resolved',versions=['fixture-v1'])
def candidate(sid='html1',kind='html',url='https://example.org/article'):
    return SourceCandidate(sid,identity().canonical_paper_id,'fixture-v1','official_fixture',url,kind,license='cc-by-4.0',identity_status='resolved')
def paper(sources=None):
    version=PaperVersion('fixture-v1',identity().canonical_paper_id,'published','fixture','published',{},[{'data_kind':'offline_fixture','version':'synthetic published version'}])
    return {'Paper_Title':TITLE,'Citing_Paper_ID':identity().canonical_paper_id,'Target_Paper_ID':TARGET['canonical_paper_id'],
        'Citing_Paper':TARGET['title'],'Target_Metadata':TARGET,'PaperIdentity':identity().to_dict(),'PaperVersions':[version.to_dict()],
        'SourceCandidates':[c.to_dict() for c in (sources if sources is not None else [candidate()])],'data_kind':'offline_fixture','Citation_Source':'fixture_database'}
def make_session(tmp,config=None,handler=None):
    config=config or AppConfig(agent_enabled=True,fulltext_enabled=True,agent_decision_mode='fixed',openai_api_key='fixture-not-a-real-key')
    requests=[]
    def default(request):
        requests.append(str(request.url))
        return httpx.Response(200,headers={'content-type':'text/html'},content=(FIX/'stage2_article.html').read_bytes())
    client=httpx.AsyncClient(transport=httpx.MockTransport(handler or default))
    cache=SharedCache(tmp/'shared');metrics=ResourceMetrics()
    manager=FullTextManager(fetcher=FullTextFetcher(client=client),shared_cache=cache,metrics=metrics,output_dir=tmp/'out')
    return LazyReadingSession(config,tmp/'out',manager=manager,cache=cache,metrics=metrics),config,requests
def mock_extract(skill,*,purpose='实验比较',sentiment='中性',need_level=1):
    async def extract(ctx,loader,model,citing,target,contexts):
        audit=ctx.extras['model_audit']
        audit({'event':'model_request','fixture':True});audit({'event':'model_response','response':{'usage':None},'fixture':True})
        audit({'event':'model_request','fixture':True});audit({'event':'model_response','response':{'usage':None},'fixture':True})
        c=next((c for c in contexts if c.get('match_type')=='direct' and not c.get('joint_citation') and not c.get('table_id')),None)
        if c is None:return []
        if need_level>1 and 'surrounding discussion' not in c['text']:return []
        return [{'paragraph_id':c['paragraph_id'],'original_quote':c['text'],'sentence':c['text'],'summary':'Explicit fixture review',
                 'purpose':purpose,'sentiment':sentiment,'verification_status':'verified','attributable_to_target':True}]
    skill._llm_extract=extract

def test_registry_rejects_shell_unknown_and_extra_arguments():
    registry=ToolRegistry();called=[]
    async def fetch(source_id):called.append(source_id);return {'status':'ok'}
    registry.register('fetch_fulltext',FetchArgs,fetch)
    for name,args in [('shell',{'cmd':'whoami'}),('fetch_fulltext',{'source_id':'s','url':'file:///private'}),('fetch_fulltext',{'source_id':7})]:
        with pytest.raises(ValueError):run(registry.execute(name,args))
    assert not called
    assert 'input' in registry.schemas()['fetch_fulltext'] and 'output' in registry.schemas()['fetch_fulltext']

@pytest.mark.parametrize('value',[{'tool_name':'shell','arguments':{},'decision_rationale_summary':'x','budget':999},
    {'tool_name':'verify_evidence','arguments':{},'decision_rationale_summary':''}])
def test_decision_json_strict_schema(value):
    with pytest.raises(ValueError):ActionProposal.model_validate(value)

def test_hard_budget_and_time_are_not_model_controlled():
    state=InvestigationState('i','t','c','t::c',remaining_tool_budget=1,remaining_model_budget=1)
    clock=[0.];budget=RelationBudget(state,sources=1,seconds=2,clock=lambda:clock[0])
    budget.take('tools');budget.take('models');budget.take('sources')
    for k in ['tools','models','sources']:
        with pytest.raises(BudgetExhausted):budget.take(k)
    clock[0]=3
    with pytest.raises(BudgetExhausted):budget.check()

@pytest.mark.parametrize('purpose,sentiment,expected',[
    ('方法采用','中性','verified_substantive_neutral'),('方法扩展','正面','verified_positive'),('局限讨论','负面','verified_negative'),
    ('背景综述','中性','verified_background_only'),('实验比较','中性','verified_comparison_only')])
def test_outcomes_separate_purpose_and_sentiment(purpose,sentiment,expected):
    s=InvestigationState('i','t','c','r');s.accepted_evidence=[{'evidence_grade':'A','purpose':purpose,'sentiment':sentiment}]
    assert relation_outcome(s)==expected

def test_fixed_pipeline_verified_and_hot_evidence_cache(tmp_path):
    async def exercise():
        skill=CitationExtractSkill();mock_extract(skill)
        for name in ['cold','hot']:
            session,config,requests=make_session(tmp_path)
            runner=InvestigationRunner(skill,SkillContext(config,lambda _:None),session,paper(),TARGET)
            state=await runner.run()
            assert state.evidence_grade=='A' and state.investigation_status=='verified_comparison_only',state.to_dict()
            assert not state.accepted_evidence[0]['include_in_positive_findings']
            if name=='hot':assert not requests and session.metrics.counts['evidence_cache_hits']==1 and session.metrics.counts['llm_call_count']==0
            await session.close()
    run(exercise())

def test_bad_source_recovers_to_other_format_without_retry(tmp_path):
    async def exercise():
        seen=[]
        def handler(req):
            seen.append(str(req.url))
            if 'bad' in str(req.url):return httpx.Response(404)
            return httpx.Response(200,headers={'content-type':'application/xml'},content=(FIX/'stage2_article.tei.xml').read_bytes())
        session,config,_=make_session(tmp_path,handler=handler)
        skill=CitationExtractSkill();mock_extract(skill)
        p=paper([candidate(url='https://example.org/bad'),candidate('xml','tei_xml','https://example.org/good.xml')])
        r=InvestigationRunner(skill,SkillContext(config,lambda _:None),session,p,TARGET);s=await r.run()
        assert len(seen)==2 and len(set(seen))==2
        fetches=[d for d in r.decisions if d['selected_action']=='fetch_fulltext']
        assert [d['result_status'] for d in fetches]==['failed','ok']
        assert fetches[0]['error']['http_status']==404
        assert r.tools.doc.source_type=='tei_xml' and s.document_history
        assert all(d['decision_source']=='fixed_rule' for d in r.decisions)
        await session.close()
    run(exercise())

@pytest.mark.parametrize('http_status',[401,403,404,429,503])
def test_failed_sources_stop_with_unknown_not_negative(tmp_path,http_status):
    async def exercise():
        session,config,_=make_session(tmp_path,handler=lambda req:httpx.Response(http_status))
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,paper(),TARGET);s=await r.run()
        assert s.investigation_status in {'fulltext_unavailable','budget_exhausted'} and not s.accepted_evidence
        assert len(s.attempted_sources)==1
        assert s.investigation_status not in {'verified_negative','verified_background_only'}
        await session.close()
    run(exercise())

def test_adaptive_reading_expands_then_reverifies(tmp_path):
    async def exercise():
        session,config,_=make_session(tmp_path)
        skill=CitationExtractSkill();mock_extract(skill,need_level=2)
        r=InvestigationRunner(skill,SkillContext(config,lambda _:None),session,paper(),TARGET);s=await r.run()
        assert s.investigation_status=='verified_comparison_only' and s.current_reading_level>=2,s.to_dict()
        assert len([d for d in r.decisions if d['tool_name']=='verify_evidence'])>=2
        assert any(d['tool_name']=='expand_context' for d in r.decisions)
        await session.close()
    run(exercise())

def test_identity_ambiguity_does_not_download(tmp_path):
    async def exercise():
        session,config,requests=make_session(tmp_path);p=paper();p['PaperIdentity']['identity_status']='ambiguous'
        p['PaperIdentity']['doi']=None;p['PaperIdentity']['external_ids']={}
        p['PaperIdentity']['arxiv_id']=None;p['PaperIdentity']['openalex_id']=None
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,p,TARGET);s=await r.run()
        assert s.investigation_status=='ambiguous' and not requests
        await session.close()
    run(exercise())

def test_phase4_agent_outputs_all_states_and_html(tmp_path):
    async def exercise():
        session,config,_=make_session(tmp_path);p=paper();input_file=tmp_path/'input.jsonl'
        input_file.write_text(json.dumps(p)+'\n'+json.dumps(p)+'\n',encoding='utf-8')
        skill=CitationExtractSkill();mock_extract(skill)
        result=await skill.run(SkillContext(config,lambda _:None),input_file=input_file,output_file=tmp_path/'out/result.jsonl',reading_session=session)
        states=[json.loads(l) for l in (tmp_path/'out/investigations.jsonl').read_text(encoding='utf-8').splitlines()]
        assert len(states)==2 and states[1]['investigation_status']=='not_checked' and states[1]['stop_reason']=='duplicate_relation'
        assert result.data['candidate_records']==2 and result.data['citation_relations']==1
        assert (tmp_path/'out/scholar_agent_report.html').exists()
        decisions=[json.loads(l) for l in (tmp_path/'out/decision_log.jsonl').read_text(encoding='utf-8').splitlines()]
        assert all(d['decision_source']=='fixed_rule' and d['data_kind']=='offline_fixture' for d in decisions)
    run(exercise())

def test_report_escapes_untrusted_text_and_keeps_unknowns():
    s=InvestigationState('i','t','<script>','r');s.investigation_status='model_failed';s.stop_reason='<script>alert(1)</script>'
    output=render_section([s.to_dict()],[],{'candidate_records':1})
    assert '<script>' not in output and '&lt;script&gt;' in output and 'model_failed' in output

def test_user_cancellation_is_a_distinct_stop(tmp_path):
    async def exercise():
        session,config,_=make_session(tmp_path)
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None,cancel_check=lambda:True),session,paper(),TARGET)
        s=await r.run();assert s.investigation_status=='cancelled' and not s.accepted_evidence and not s.attempted_sources
        await session.close()
    run(exercise())


def test_unknown_version_cannot_become_A_or_positive(tmp_path):
    async def exercise():
        session,config,_=make_session(tmp_path);p=paper();p['PaperVersions']=[]
        skill=CitationExtractSkill();mock_extract(skill,purpose='方法采用',sentiment='正面')
        r=InvestigationRunner(skill,SkillContext(config,lambda _:None),session,p,TARGET);s=await r.run()
        assert s.evidence_grade!='A' and s.investigation_status!='verified_positive'
        assert all(not e['include_in_positive_findings'] for e in s.accepted_evidence)
        await session.close()
    run(exercise())

def test_actual_completion_budget_enforced_during_extraction(tmp_path):
    async def exercise():
        config=AppConfig(agent_enabled=True,agent_decision_mode='fixed',agent_model_budget=2,openai_api_key='fixture-key')
        session,_,_=make_session(tmp_path,config=config);calls=[]
        skill=CitationExtractSkill()
        async def extract(ctx,*args):
            for _ in range(3):ctx.extras['model_audit']({'event':'model_request','fixture':True});calls.append('mock_api_invocation')
            return []
        skill._llm_extract=extract
        r=InvestigationRunner(skill,SkillContext(config,lambda _:None),session,paper(),TARGET);s=await r.run()
        assert len(calls)==2 and session.metrics.counts['llm_call_count']==2 and s.remaining_model_budget==0
        assert not s.accepted_evidence
        await session.close()
    run(exercise())

def test_malicious_policy_cannot_call_shell_or_override_budget(tmp_path):
    class MockMaliciousPolicy:
        decision_source='llm_decision';execution_kind='mock_model_fixture'
        async def decide(self,*args):return ActionProposal(tool_name='shell',arguments={'command':'read secrets','remaining_tool_budget':999},decision_rationale_summary='Malicious test fixture')
    async def exercise():
        config=AppConfig(agent_enabled=True,agent_tool_budget=6)
        session,_,_=make_session(tmp_path,config=config)
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,paper(),TARGET,policy=MockMaliciousPolicy())
        s=await r.run()
        assert s.investigation_status=='budget_exhausted' and s.remaining_tool_budget==0
        assert len([d for d in r.decisions if d['result_status']=='blocked'])==2
        assert all(d['data_kind']=='offline_fixture' for d in r.decisions)
        assert not s.accepted_evidence
        await session.close()
    run(exercise())

def test_fixture_model_choice_is_labelled_and_changes_reading_action(tmp_path):
    class ExplicitMockDecision:
        decision_source='llm_decision';execution_kind='mock_model_fixture'
        async def decide(self,obs,actions,schemas,budget):
            return ActionProposal(tool_name='expand_context' if obs['state']['current_reading_level']==1 else 'verify_evidence',
                arguments={'level':2} if obs['state']['current_reading_level']==1 else {},decision_rationale_summary='Explicit synthetic policy response for test only')
    async def exercise():
        session,config,_=make_session(tmp_path);skill=CitationExtractSkill();mock_extract(skill,need_level=2)
        r=InvestigationRunner(skill,SkillContext(config,lambda _:None),session,paper(),TARGET,policy=ExplicitMockDecision())
        s=await r.run()
        choices=[d for d in r.decisions if d['decision_source']=='llm_decision']
        assert choices[0]['tool_name']=='expand_context' and choices[0]['decision_execution_kind']=='mock_model_fixture'
        assert s.investigation_status=='verified_comparison_only' and s.current_reading_level==2
        assert all(d['data_kind']=='offline_fixture' for d in choices)
        await session.close()
    run(exercise())

def test_no_evidence_model_stop_cannot_assert_positive(tmp_path):
    class BadStop:
        decision_source='llm_decision';execution_kind='mock_model_fixture'
        async def decide(self,*args):return ActionProposal(tool_name='stop_investigation',arguments={'reason':'verified_positive'},decision_rationale_summary='Attempt to assert a result without evidence')
    async def exercise():
        session,config,_=make_session(tmp_path,handler=lambda req:httpx.Response(404))
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,paper(),TARGET,policy=BadStop())
        s=await r.run();assert s.investigation_status=='fulltext_unavailable' and not s.accepted_evidence
        await session.close()
    run(exercise())

def test_maximum_reading_level_blocks_neighbor_tool(tmp_path):
    async def exercise():
        config=AppConfig(agent_enabled=True,agent_max_reading_level=1,openai_api_key='fixture-key')
        session,_,_=make_session(tmp_path,config=config)
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,paper(),TARGET)
        with pytest.raises(BudgetExhausted):await r.tools.get_neighbor_paragraphs('fake')
        await session.close()
    run(exercise())

def test_task_metrics_limit_rejects_unbudgeted_completion():
    metrics=ResourceMetrics();metrics.llm_call_limit=1
    metrics.model_audit({'event':'model_request'})
    with pytest.raises(BudgetExhausted):metrics.model_audit({'event':'model_request'})
    assert metrics.counts['llm_call_count']==1

def test_agent_config_implies_unified_lazy_and_validates_budgets():
    config=AppConfig(agent_enabled=True,fulltext_enabled=False,lazy_fulltext=False)
    assert config.fulltext_enabled and config.lazy_fulltext
    with pytest.raises(ValueError):AppConfig(agent_source_attempts=0)
    with pytest.raises(ValueError):AppConfig(agent_max_reading_level=5)

def test_cli_flags_preserve_config_when_omitted():
    import argparse
    from citationclaw.core.agent_cli import add_agent_arguments,agent_updates
    parser=argparse.ArgumentParser();add_agent_arguments(parser,inherit_config=True)
    assert agent_updates(parser.parse_args([]))=={}
    assert agent_updates(parser.parse_args(['--agent','--agent-tool-budget','7']))=={'agent_enabled':True,'agent_tool_budget':7}

def test_combined_cost_cap_never_claims_exact_estimated_billing(tmp_path):
    async def exercise():
        config=AppConfig(agent_enabled=True,agent_total_api_cost_budget_usd=0)
        session,_,requests=make_session(tmp_path,config=config)
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,paper(),TARGET)
        s=await r.run();assert s.investigation_status=='budget_exhausted' and not requests
        assert session.metrics.snapshot()['api_cost'] is None
        await session.close()
    run(exercise())


@pytest.mark.parametrize('has_fragment,grade',[(True,'B'),(False,'C')])
def test_database_only_information_never_grades_A(tmp_path,has_fragment,grade):
    async def exercise():
        session,config,_=make_session(tmp_path);p=paper([])
        if has_fragment:p['database_contexts']=[{'text':'Synthetic database context, not independently verified','provider':'fixture_database'}]
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,p,TARGET)
        s=await r.run();assert s.evidence_grade==grade and not s.accepted_evidence
        await session.close()
    run(exercise())

def test_missing_citation_html_recovers_to_another_source(tmp_path):
    async def exercise():
        seen=[]
        def handler(req):
            seen.append(str(req.url));data=(FIX/'stage2_article.html').read_bytes()
            if 'incomplete' in str(req.url):data=data.replace(b'href="#bib1"',b'href="#bib2"')
            return httpx.Response(200,headers={'content-type':'text/html'},content=data)
        session,config,_=make_session(tmp_path,handler=handler);skill=CitationExtractSkill();mock_extract(skill)
        r=InvestigationRunner(skill,SkillContext(config,lambda _:None),session,
            paper([candidate('first',url='https://example.org/incomplete'),candidate('second',url='https://example.org/complete')]),TARGET)
        s=await r.run();assert len(seen)==2 and s.investigation_status=='verified_comparison_only'
        assert len(s.document_history)==2
        await session.close()
    run(exercise())

def test_unknown_quote_does_not_enter_A_or_L5(tmp_path):
    async def exercise():
        session,config,_=make_session(tmp_path);skill=CitationExtractSkill()
        async def fabricated(ctx,loader,model,citing,target,contexts):
            direct=next(c for c in contexts if c.get('match_type')=='direct')
            return [{'paragraph_id':direct['paragraph_id'],'original_quote':'An invented positive sentence [1].','purpose':'方法采用','sentiment':'正面','verification_status':'verified'}]
        skill._llm_extract=fabricated
        r=InvestigationRunner(skill,SkillContext(config,lambda _:None),session,paper(),TARGET);s=await r.run()
        assert not s.accepted_evidence
        with session.cache.connection() as db:assert db.execute("SELECT COUNT(*) FROM entries WHERE layer='L5'").fetchone()[0]==0
        await session.close()
    run(exercise())

def test_phase5_supplement_preserves_dashboard_and_disables_extra_model(tmp_path,monkeypatch):
    from citationclaw.core.investigation_report import supplement_dashboard
    state=InvestigationState('i','t','c','r');state.investigation_status='model_not_configured'
    (tmp_path/'investigations.jsonl').write_text(json.dumps(state.to_dict())+'\n',encoding='utf-8')
    path=tmp_path/'dashboard.html';path.write_text('<html><body><div id="original">Existing dashboard</div></body></html>',encoding='utf-8')
    supplement_dashboard(path);content=path.read_text(encoding='utf-8')
    assert 'id="original"' in content and 'id="citationclaw-agent-audit"' in content and 'model_not_configured' in content
    supplement_dashboard(path);assert path.read_text(encoding='utf-8').count('id="citationclaw-agent-audit"')==1

def test_replay_only_does_not_add_constructed_network_sources(tmp_path):
    async def exercise():
        session,config,_=make_session(tmp_path);p=paper();p['local_replay_only']=True;p['PaperIdentity']['arxiv_id']='2410.12345'
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,p,TARGET)
        await r.tools.resolve_paper_identity();await r.tools.discover_fulltext_sources()
        assert len(r.tools.sources)==1 and r.tools.sources[0].url=='https://example.org/article'
        assert 'search_metadata' not in r.available_actions()
        await session.close()
    run(exercise())

@pytest.mark.parametrize('url',['https://ar5iv.labs.arxiv.org/html/2410.12345','https://ar5iv.org/html/2410.12345',
    'https://github.com/example/paper','https://huggingface.co/example/paper'])
def test_stage4_does_not_enter_excluded_P1_channels(tmp_path,url):
    async def exercise():
        session,config,requests=make_session(tmp_path)
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,paper([candidate(url=url)]),TARGET)
        s=await r.run();assert not requests and s.source_exclusions[0]['reason']=='P1_channel_out_of_scope'
        await session.close()
    run(exercise())

def test_grade_A_requires_explicit_individual_attribution_even_single_reference():
    state=InvestigationState('i','t','c','r',identity_status='resolved',version_verified=True)
    doc=SimpleNamespace(identity_status='matched')
    base={'verification_status':'verified','purpose':'方法采用','sentiment':'正面','citation_marker':'[1]','matched_reference':{'reference_id':'r'}}
    for attribution in [None,False]:
        accepted,_=grade_items([{**base,'attributable_to_target':attribution}],doc,state)
        assert accepted[0]['evidence_grade']=='D' and not accepted[0]['include_in_positive_findings']

def test_identity_tool_can_run_again_after_new_metadata(tmp_path):
    async def exercise():
        session,config,_=make_session(tmp_path)
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,paper(),TARGET)
        proposal=ActionProposal(tool_name='resolve_paper_identity',arguments={},decision_rationale_summary='Fixture metadata resolution')
        first=await r.act(proposal,'fixed_rule',available=['resolve_paper_identity'])
        r.tools.records.append({'provider':'provided','record_id':'new_record','record':r.tools.identity.to_dict()})
        second=await r.act(proposal,'fixed_rule',available=['resolve_paper_identity'])
        assert first['status']=='resolved' and second['status']=='resolved'
        await session.close()
    run(exercise())

def test_standalone_cli_preserves_configured_cost_cap_when_flag_omitted(tmp_path,monkeypatch):
    from scripts import run_cached_study as cli
    config=AppConfig(agent_total_api_cost_budget_usd=0)
    monkeypatch.setattr(cli,'ConfigManager',lambda:SimpleNamespace(get=lambda:config))
    target=tmp_path/'target.json';target.write_text(json.dumps(TARGET),encoding='utf-8')
    code=cli.main(['--agent','--local-manifest',str(FIX/'stage2_replay.json'),'--target-metadata',str(target),
        '--cache-root',str(tmp_path/'shared'),'--output-dir',str(tmp_path/'out')])
    assert code==0
    states=[json.loads(line) for line in (tmp_path/'out/investigations.jsonl').read_text(encoding='utf-8').splitlines()]
    assert states and all(s['investigation_status']=='budget_exhausted' for s in states)
    assert json.loads((tmp_path/'out/acquisition_metrics.json').read_text(encoding='utf-8'))['llm_call_count']==0

def test_model_table_read_triggers_review_and_exports_evidence(tmp_path, monkeypatch):
    from citationclaw.core.agent_policy import LLMDecisionPolicy
    calls=[]
    async def choose(self,obs,actions,schemas,budget):
        calls.append(obs)
        table=next(c['table_id'] for c in obs['state']['citation_candidates'] if c.get('table_id'))
        return ActionProposal(tool_name='get_table',arguments={'table_id':table},
                              decision_rationale_summary='Inspect the cited comparison row')
    monkeypatch.setattr(LLMDecisionPolicy,'decide',choose)
    async def exercise():
        config=AppConfig(agent_enabled=True,fulltext_enabled=True,agent_decision_mode='llm',openai_api_key='fixture')
        session,_,_=make_session(tmp_path,config=config)
        input_file=tmp_path/'input.jsonl'
        input_file.write_text(json.dumps(paper())+'\n',encoding='utf-8')
        skill=CitationExtractSkill();mock_extract(skill)
        result=await skill.run(SkillContext(config,lambda _:None),input_file=input_file,
            output_file=tmp_path/'out/result.jsonl',reading_session=session)
        decisions=[json.loads(l) for l in (tmp_path/'out/decision_log.jsonl').read_text(encoding='utf-8').splitlines()]
        assert len(calls)==1
        table,review=decisions[4:6]
        assert table['selected_action']=='get_table' and table['result_status']=='ok'
        assert table['tool_arguments_redacted']['table_id'] not in review['observation']['table_ids']
        assert review['selected_action']=='verify_evidence' and review['decision_source']=='fixed_rule'
        assert review['tool_result_summary']['status']=='verified'
        assert Path(result.data['citation_evidence_file']).read_text(encoding='utf-8').strip()
    run(exercise())


def test_prefer_pinned_arxiv_at_equal_rank():
    unpinned=candidate('a',url='https://arxiv.org/html/2412.10117')
    pinned=candidate('b',url='https://arxiv.org/html/2412.10117v3')
    manager=SimpleNamespace(format_order=('html','tei_xml','pdf'))
    assert FullTextManager.rank(manager,[unpinned,pinned])[0] is pinned
    unpinned.priority=pinned.priority-1
    assert FullTextManager.rank(manager,[unpinned,pinned])[0] is unpinned

def test_review_retries_missing_bound_table_without_global_key(monkeypatch):
    import openai
    from citationclaw.config.prompt_loader import PromptLoader
    prompts=[]
    intro='We discuss SampleTTS [1].'
    cell='SampleTTS (32 NFE) [1]'
    def item(key, text):
        return dict(paragraph_id=key,sentence=text,summary='fixture',citation_key='[1]')
    def review(key):
        return dict(paragraph_id=key,verdict='accept',summary='fixture',purpose='实验比较',
                    sentiment='中性',attributable_to_target=True)
    responses=iter([{'items':[item('intro',intro)]},{'reviews':[review('intro')]},
                    {'items':[item('tab',cell)]},{'reviews':[review('tab')]}])
    async def create(**kwargs):
        prompts.append(kwargs['messages'][0]['content'])
        message=SimpleNamespace(content=json.dumps(next(responses)))
        return SimpleNamespace(choices=[SimpleNamespace(message=message,finish_reason='stop')])
    monkeypatch.setattr(openai,'AsyncOpenAI',lambda **kw:SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),close=kw['http_client'].aclose))
    ctx=SkillContext(AppConfig(agent_enabled=True,openai_api_key='fixture'),lambda _:None)
    base=dict(reference_id='b1',citation_marker='[1]',match_type='direct')
    contexts=[dict(section='References',match_type='matched_reference',text='SampleTTS',citation_key=''),
              dict(base,paragraph_id='intro',section='Intro',text=intro),
              dict(base,paragraph_id='tab',table_id='t1',section='Comparison',text=cell)]
    items=run(CitationExtractSkill()._llm_extract(ctx,PromptLoader(),'fixture','Paper','SampleTTS',contexts))
    assert [x['original_quote'] for x in items]==[intro,cell]
    assert len(prompts)==4 and 'tab: 该段含目标引用标识' in prompts[2]
    assert all('表格引用候选' in prompt for prompt in prompts)

def test_controlled_source_timeout_only_applies_once(tmp_path):
    async def exercise():
        config=AppConfig(agent_enabled=True,fulltext_enabled=True,agent_decision_mode='fixed',
                         agent_first_http_timeout_seconds=1,agent_http_timeout_seconds=180,
                         agent_time_budget_seconds=420,agent_source_attempts=2)
        session,_,_=make_session(tmp_path,config=config)
        seen=[]
        from citationclaw.core.fulltext_fetcher import FetchError
        async def failed(c,**kw):
            seen.append((c.url,session.manager.fetcher.timeout))
            raise FetchError('temporarily_failed','synthetic timeout')
        session.manager.fetcher.inner.fetch=failed
        url='https://arxiv.org/html/2412.10117'
        p=paper([candidate('pinned',url=url+'v3'),candidate('base',url=url)])
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,p,TARGET)
        await r.run()
        assert seen==[(url,1),(url+'v3',180)]
        await session.close()
    run(exercise())

def test_no_content_budget_skips_uncached_paid_sources(tmp_path):
    async def exercise():
        session,config,_=make_session(tmp_path)
        paid=candidate('paid','tei_xml','https://content.openalex.org/works/W1.grobid-xml')
        paid.requires_api_key=True
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,paper([paid,candidate()]),TARGET)
        assert [s.source_id for s in r.tools.untried_sources()]==['html1']
        session.manager.fetcher.materials['paid']={'path':'fixture'}
        assert r.tools.untried_sources()[0].source_id=='paid'
        await session.close()
    run(exercise())

def test_relation_deadline_records_interrupted_download(tmp_path):
    async def exercise():
        session,config,_=make_session(tmp_path)
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,paper(),TARGET)
        async def stall(*args,**kwargs):
            await asyncio.sleep(5)
        session.manager.fetcher.inner.fetch=stall
        r.budget.deadline=r.budget.clock()+0.3
        await r.run()
        assert r.state.stop_reason=='relation_time_budget'
        assert r.state.attempted_sources[-1]['attempts'][0]['status']=='cancelled'
        assert any(d['selected_action']=='fetch_fulltext' and d['result_status']=='failed' for d in r.decisions)
        assert not r.state.document_history
        await session.close()
    run(exercise())

def test_idle_read_timeout_is_bounded():
    async def exercise():
        def handler(request):
            assert request.extensions['timeout']['read']==60
            assert request.extensions['timeout']['connect']==300
            return httpx.Response(200,headers={'content-type':'text/html'},content=b'<html>ok</html>')
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await FullTextFetcher(client=client,timeout=300).fetch(candidate())
    run(exercise())

def test_supplement_refreshes_sources_before_next_model_decision(tmp_path):
    from citationclaw.core.investigation_tools import stable_id,fingerprint
    observations=[]
    class Policy:
        decision_source='llm_decision'
        execution_kind='mock_model_fixture'
        async def decide(self,obs,actions,*args):
            observations.append(obs)
            if len(observations)==1:
                return ActionProposal(tool_name='search_metadata',arguments={'provider':'arxiv'},decision_rationale_summary='Search for pinned version')
            return ActionProposal(tool_name='stop_investigation',arguments={'reason':'fixture'},decision_rationale_summary='End fixture')
    async def exercise():
        config=AppConfig(agent_enabled=True,agent_online_search=True)
        session,_,_=make_session(tmp_path,config=config)
        p=paper([])
        p['PaperIdentity']['arxiv_id']='2410.12345'
        r=InvestigationRunner(CitationExtractSkill(),SkillContext(config,lambda _:None),session,p,TARGET,policy=Policy())
        key=stable_id('agent_metadata',r.state.citing_paper_id,'arxiv',fingerprint(r.tools.seed))
        rec={'provider':'arxiv','record_id':'new','record':dict(p['PaperIdentity'],arxiv_version_id='2410.12345v2',arxiv_version=2)}
        session.cache.put('L1',key,{'records':[rec]},schema='agent_metadata_v1',ttl=86400)
        await r.run()
        await session.close()
        assert len(observations)==2
        assert any(c['url'].endswith('/html/2410.12345v2') for c in observations[1]['untried_sources'])
        assert [x['selected_action'] for x in r.decisions if x['decision_source']=='fixed_rule'][-2:]==['resolve_paper_identity','discover_fulltext_sources']
    run(exercise())
