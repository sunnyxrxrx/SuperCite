"""Observe/Decide/Act/Verify loop. All budgets and accepted conclusions are code-owned."""
import asyncio,copy,json,os,tempfile
from dataclasses import replace
from citationclaw.core.agent_policy import ActionProposal,FixedRulePolicy,LLMDecisionPolicy
from citationclaw.core.agent_evidence import agent_analysis_version,grade_items,relation_outcome
from citationclaw.core.investigation_state import BudgetExhausted,RelationBudget,new_state
from citationclaw.core.investigation_tools import InvestigationTools
from citationclaw.core.citation_identity import relation_key
from citationclaw.core.document_schema import now,stable_id,sanitize_metadata
from citationclaw.core.evidence_audit import error_record,enrich_evidence
from citationclaw.core.evidence_cache import analyze_cached
from citationclaw.core.unified_citations import bind_verified_items
from citationclaw.config.prompt_loader import PromptLoader

class InvestigationRunner:
    def __init__(self,skill,ctx,session,paper,target,*,policy=None,task_budget=None):
        self.skill,self.ctx,self.session,self.paper,self.target=skill,ctx,session,paper,target
        target_id=target.get('canonical_paper_id') or paper.get('Target_Paper_ID')
        citing_id=paper.get('canonical_citing_paper_id') or paper.get('Citing_Paper_ID')
        if not target_id or not citing_id:raise ValueError('Investigation requires explicit target and citing IDs')
        self.state=new_state(target_id,citing_id,relation_key(paper),ctx.config,str(session.output_dir.resolve()))
        self.state.data_kind=paper.get('data_kind','unspecified_input')
        self.state.database_sources=copy.deepcopy(paper.get('database_sources') or ([paper['Citation_Source']] if paper.get('Citation_Source') else []))
        self.state.evidence_grade='B' if paper.get('database_contexts') and self.state.database_sources else 'C' if self.state.database_sources else 'D'
        self.budget=RelationBudget(self.state,sources=ctx.config.agent_source_attempts,seconds=ctx.config.agent_time_budget_seconds)
        self.task_budget=task_budget if task_budget is not None else {'models_remaining':ctx.config.agent_task_model_budget}
        self.tools=InvestigationTools(paper,target,session,self.state,self.budget,ctx.config,verify=self.verify,cancel=ctx.cancel_check)
        self.decisions=[];self.model_events=[];self.tool_events=[];self.fixed=FixedRulePolicy()
        self.policy=policy or (LLMDecisionPolicy(ctx.config,audit=self.audit,timeout=ctx.config.agent_model_timeout_seconds) if ctx.config.agent_decision_mode=='llm' else self.fixed)
        self.policy_failed=False;self.last_result={};self.used_actions=set();self.last_analysis_version=None

    def journal(self,name,value):
        self.session.output_dir.mkdir(parents=True,exist_ok=True)
        text=json.dumps(sanitize_metadata(value),ensure_ascii=False)
        secret=self.ctx.config.effective_light_api_key()
        if secret:text=text.replace(secret,'[REDACTED]')
        with (self.session.output_dir/name).open('a',encoding='utf-8') as stream:
            stream.write(text+'\n');stream.flush()

    def checkpoint(self):
        folder=self.session.output_dir/'checkpoints';folder.mkdir(parents=True,exist_ok=True)
        path=folder/(self.state.investigation_id.split(':')[-1]+'.json')
        descriptor,temp=tempfile.mkstemp(dir=folder,suffix='.tmp')
        try:
            with os.fdopen(descriptor,'w',encoding='utf-8') as stream:
                json.dump(sanitize_metadata(self.state.to_dict()),stream,ensure_ascii=False);stream.flush();os.fsync(stream.fileno())
            os.replace(temp,path)
        except BaseException:
            # A leftover task-owned temp file is preferable to deleting an uncertain path.
            raise

    def audit(self,event):
        if event.get('event')=='model_request':
            if event.get('purpose')!='agent_decision':self.budget.take('models')
            if self.task_budget['models_remaining']<=0:raise BudgetExhausted('task_model_budget')
            self.task_budget['models_remaining']-=1
        self.session.metrics.model_audit(event)
        self.model_events.append({'investigation_id':self.state.investigation_id,'timestamp':now(),**sanitize_metadata(event)})
        self.journal('agent_model_events.raw.jsonl',self.model_events[-1]);self.checkpoint()
        callback=self.ctx.extras.get('model_audit')
        if callback:callback(event)

    async def verify(self,tools,*,cache_only=False):
        doc=tools.doc;target={**self.target,'_target_id':self.state.target_paper_id}
        version=agent_analysis_version(self.ctx.config,doc,tools.contexts);self.last_analysis_version=version
        async def analyze():
            model_ctx=replace(self.ctx,extras={**self.ctx.extras,'model_audit':self.audit,'model_max_retries':0,
                'model_max_tokens':self.ctx.config.agent_model_max_tokens,
                'model_timeout_seconds':min(self.ctx.config.agent_model_timeout_seconds,self.budget.remaining()),'model_include_reasoning':False})
            items=await asyncio.wait_for(self.skill._llm_extract(model_ctx,PromptLoader(),self.ctx.config.dashboard_model or self.ctx.config.openai_model,
                self.paper.get('Paper_Title') or doc.title,self.target['title'],copy.deepcopy(tools.contexts)),timeout=self.budget.remaining())
            analyze.last_error=getattr(self.skill,'last_model_error',None)
            if self.state.remaining_model_budget<=0 and items is None:raise BudgetExhausted('models_budget')
            return items
        items,status,error=await analyze_cached(self.session.cache,self.session.metrics,doc,target,tools.contexts,version,analyze,
            refresh=self.ctx.config.refresh_evidence,configured=not cache_only and bool(self.ctx.config.effective_light_api_key()),secrets=(self.ctx.config.effective_light_api_key(),))
        if cache_only and status!='hit':return {'status':'cache_miss','cache_status':status}
        if items is None:
            self.state.unresolved_questions=['用途/态度分析没有通过；保留未知，不推断学术影响不存在']
            if error:self.state.model_errors.append(error)
            return {'status':'model_failed' if status!='not_configured' else 'not_configured','cache_status':status,'error':error}
        bound=bind_verified_items(items,tools.contexts,doc)
        provenance={'target_paper_id':self.state.target_paper_id,'citing_paper_id':self.state.citing_paper_id,'relation_id':self.state.relation_id,
                    'document_id':doc.document_id,'source_type':doc.source_type,'source_url':doc.source_url,'version_id':doc.version_id,'content_hash':doc.content_hash,
                    'document_version':doc.version_id,'document_hash':doc.content_hash}
        bound=[enrich_evidence(i,provenance) for i in bound]
        accepted,rejected=grade_items(bound,doc,self.state,self_citation=self.paper.get('Is_Self_Citation') is True)
        for item in accepted+rejected:item['evidence_id']=stable_id('evidence',self.state.relation_id,doc.document_id,item.get('paragraph_id'),item.get('original_quote'),version)
        self.state.accepted_evidence=accepted;self.state.rejected_evidence.extend(rejected)
        if any(i['evidence_grade']=='A' for i in accepted):self.state.evidence_grade='A'
        self.state.unresolved_questions=[] if relation_outcome(self.state) not in {None,'ambiguous'} else ['证据归因、身份版本或具体用途尚不充分，需有针对性补查或停止']
        return {'status':'verified' if accepted else 'no_verified_evidence','cache_status':status,'accepted_evidence':accepted,'rejected_evidence':rejected,'analysis_version':version}

    def unread_tables(self):
        if not self.tools.doc:return []
        return [v['table_id'] for v in self.tools.doc.tables
                if self.action_key('get_table',{'table_id':v['table_id']}) not in self.used_actions]

    def available_actions(self):
        t,s=self.tools,self.state
        actions=['stop_investigation']
        if s.identity_status in {'ambiguous','unresolved'} or 'resolve_paper_identity' not in t.actions_done:
            if 'resolve_paper_identity' not in t.actions_done:actions.append('resolve_paper_identity')
        elif 'discover_fulltext_sources' not in t.actions_done:actions.append('discover_fulltext_sources')
        if s.identity_status not in {'ambiguous','unresolved'} and t.untried_sources() and self.budget.sources_used<self.budget.sources:actions.append('fetch_fulltext')
        if self.ctx.config.agent_online_search and not self.paper.get('local_replay_only') and len(t.searches)<3:actions.append('search_metadata')
        if t.doc:
            for name in ['get_document_overview','find_reference']:
                if self.action_key(name,{}) not in self.used_actions:actions.append(name)
            if 'locate_citation' not in t.actions_done:actions.append('locate_citation')
            if s.citation_candidates:
                if t.verified_revision!=t.revision and (s.remaining_model_budget>=2 or self.last_result.get('cache_status')=='hit'):actions.append('verify_evidence')
                if t.read_used<self.ctx.config.reading_budget:
                    if self.ctx.config.agent_max_reading_level>=2:actions.extend(['get_paragraph','get_neighbor_paragraphs'])
                    if self.ctx.config.agent_max_reading_level>=2 and self.unread_tables():actions.append('get_table')
                    if self.ctx.config.agent_max_reading_level>=3 and t.doc.sections:actions.append('get_section')
                    if s.current_reading_level<self.ctx.config.agent_max_reading_level:actions.append('expand_context')
        return sorted(set(actions))

    def action_key(self,name,arguments):
        scope=None
        if name in {'resolve_paper_identity','discover_fulltext_sources'}:scope=len(self.tools.records)
        elif self.tools.doc and name in {'get_document_overview','find_reference','locate_citation','get_paragraph','get_neighbor_paragraphs','get_section','get_table','expand_context','verify_evidence'}:
            scope=[self.tools.doc.document_id,self.tools.doc.source_url]
            if name=='verify_evidence':scope.append(self.tools.revision)
        return (name,json.dumps(arguments if scope is None else [arguments,scope],sort_keys=True))

    def observe(self):
        self.budget.remaining();t=self.tools
        state=self.state.to_dict()
        # Keep evidence observable while bounding the decision prompt size.
        for field in ['accepted_evidence','rejected_evidence','citation_candidates']:
            state[field]=[{**{k:v for k,v in e.items() if k not in {'text','original_quote','matched_reference'}},
                'text':(e.get('original_quote') or e.get('text') or '')[:1200]} for e in state[field][:6]]
        state['available_sources']=[{k:c.get(k) for k in ['source_id','provider','source_type','access_status','version_id','last_error']} for c in state['available_sources'][:20]]
        state['attempted_sources']=[{'source_id':a['source_id'],'status':a['status'],'attempts':a['attempts']} for a in state['attempted_sources']]
        return {'state':state,'document_loaded':t.doc is not None,'verification_attempted':t.verification_attempted,
            'untried_sources':[c.to_dict() for c in t.untried_sources()[:12]],'unsearched_providers':[p for p in ['arxiv','semantic_scholar','openalex'] if p not in t.searches],
            'max_reading_level':self.ctx.config.agent_max_reading_level,'remaining_reading_chars':self.ctx.config.reading_budget-t.read_used,
            'reading_context':[{'paragraph_id':c.get('paragraph_id'),'section':c.get('section'),'text':c.get('text','')[:1200],
                'evidence_eligible':c.get('evidence_eligible',True)} for c in t.contexts[:10]],
            'reference_matches':t.reference_matches[:4],
            'sections':[{'section_id':v['section_id'],'title':v.get('title')} for v in t.doc.sections] if t.doc else [],
            'table_ids':self.unread_tables(),
            'last_action':self.decisions[-1]['selected_action'] if self.decisions else None,
            'last_result':{k:v for k,v in self.last_result.items() if k in {'status','cache_status','error','reason','used_chars','budget_exhausted'}}}

    def log(self,proposal,source,observation,result,*,status='ok',error=None):
        entry={'decision_id':stable_id('decision',self.state.investigation_id,len(self.decisions)),
            'investigation_id':self.state.investigation_id,'relation_id':self.state.relation_id,'timestamp':now(),
            'trigger_type':'fulltext_failure' if self.state.attempted_sources and self.state.attempted_sources[-1]['status']=='failed' else 'intermediate_citation_evidence' if self.state.citation_candidates else 'citation_not_located' if self.tools.doc else 'initial_or_metadata_state',
            'observation':observation,'evidence_ids':[e.get('evidence_id') for e in self.state.accepted_evidence],
            'data_kind':self.state.data_kind,'decision_execution_kind':getattr(self.policy if source=='llm_decision' else self.fixed,'execution_kind','injected_policy'),
            'available_actions':observation.get('available_actions',self.available_actions()),'selected_action':proposal.tool_name,'decision_source':source,
            'decision_rationale_summary':proposal.decision_rationale_summary,'tool_name':proposal.tool_name,
            'tool_arguments_redacted':sanitize_metadata(proposal.arguments),'tool_result_summary':{k:v for k,v in result.items() if k in {'status','cache_status','reason','error','document'}},
            'result_status':status,'remaining_budget':self.budget.snapshot(),'next_state':{'identity_status':self.state.identity_status,'document_status':self.state.document_status,
                'reading_level':self.state.current_reading_level,'evidence_grade':self.state.evidence_grade,'investigation_status':self.state.investigation_status},
            'stop_reason':self.state.stop_reason,'error':error}
        self.decisions.append(entry)
        self.journal('decision_log.raw.jsonl',entry)
        self.journal('decision_log.jsonl',entry);self.checkpoint()

    async def act(self,proposal,source,*,available=None,cached_result=None):
        observation=self.observe();allowed=available or self.available_actions()
        observation['available_actions']=allowed
        self.budget.take('tools')
        try:
            if proposal.tool_name not in allowed:raise ValueError('Action not permitted in current state')
            key=self.action_key(proposal.tool_name,proposal.arguments)
            if key in self.used_actions:raise ValueError('Repeated identical action is blocked')
            # Validate even cache fast paths against the same tool schema.
            self.tools.registry.tools[proposal.tool_name][0].model_validate(proposal.arguments)
            self.used_actions.add(key)
            result=cached_result if cached_result is not None else (await asyncio.wait_for(self.tools.registry.execute(proposal.tool_name,proposal.arguments),timeout=self.budget.remaining()))['data']
            self.budget.check()
            self.last_result=result
            self.tool_events.append({'decision_index':len(self.decisions),'investigation_id':self.state.investigation_id,'timestamp':now(),
                'tool_name':proposal.tool_name,'result':sanitize_metadata(result)})
            self.journal('agent_tool_results.raw.jsonl',self.tool_events[-1])
            if proposal.tool_name=='fetch_fulltext' and result.get('status')=='failed':
                attempts=result.get('attempts') or []
                failure=attempts[-1].get('error') if attempts else None
                if failure:self.last_result={**result,'error':failure}
                self.log(proposal,source,observation,self.last_result,status='failed',error=failure)
            else:
                self.log(proposal,source,observation,result)
            return result
        except BudgetExhausted:raise
        except asyncio.TimeoutError as e:
            if self.budget.remaining()<=0:
                self.log(proposal,source,observation,{'status':'cancelled','reason':'relation_time_budget'},status='failed')
                raise BudgetExhausted('relation_time_budget') from e
            details=error_record(e,self.ctx.config.effective_light_api_key())
            result={'status':'temporarily_failed','error':details};self.last_result=result
            self.log(proposal,source,observation,result,status='failed',error=details);return result
        except Exception as e:
            details=error_record(e,self.ctx.config.effective_light_api_key());result={'status':'blocked','error':details};self.last_result=result
            self.log(proposal,source,observation,result,status='blocked',error=details);return result

    def finish(self,reason,forced=None):
        outcome=relation_outcome(self.state)
        if forced:self.state.investigation_status=forced
        elif outcome:self.state.investigation_status=outcome
        elif self.state.identity_status in {'ambiguous','unresolved'}:self.state.investigation_status='ambiguous'
        elif self.tools.doc is None:self.state.investigation_status='parse_failed' if self.state.document_status=='parse_failed' else 'fulltext_unavailable'
        elif not self.state.citation_candidates:self.state.investigation_status='citation_not_located'
        elif not self.ctx.config.effective_light_api_key():
            self.state.investigation_status='model_not_configured'
            self.state.unresolved_questions.append('未配置/未启用用途分析模型；未进行模型推断')
        elif self.state.model_errors:self.state.investigation_status='model_failed'
        else:self.state.investigation_status='ambiguous'
        self.state.stop_reason=reason;self.budget.remaining()
        if not self.decisions or self.decisions[-1]['tool_name']!='stop_investigation' or self.decisions[-1]['result_status']=='failed':
            proposal=ActionProposal(tool_name='stop_investigation',arguments={'reason':reason},decision_rationale_summary='Program-enforced stop: '+reason[:250])
            self.log(proposal,'human_intervention' if forced=='cancelled' else 'fixed_rule',self.observe(),{'status':'stopped','reason':reason},status='stopped')
            self.decisions[-1]['control_stop_without_tool_execution']=True
        self.decisions[-1]['stop_reason']=reason;self.decisions[-1]['next_state']['investigation_status']=self.state.investigation_status
        return self.state

    async def cache_probe(self):
        if not self.tools.doc or not self.state.citation_candidates or self.ctx.config.refresh_evidence or self.tools.verified_revision==self.tools.revision:return False
        result=await self.verify(self.tools,cache_only=True)
        if result['status']=='cache_miss':return False
        self.tools.verification_attempted=True;self.tools.verified_revision=self.tools.revision
        proposal=ActionProposal(tool_name='verify_evidence',arguments={},decision_rationale_summary='Reuse matching verified evidence, then recheck source binding and current grade rules')
        await self.act(proposal,'fixed_rule',available=['verify_evidence'],cached_result=result)
        return relation_outcome(self.state) is not None

    async def run(self):
        try:
            if self.ctx.cancel_check and self.ctx.cancel_check():return self.finish('user_cancelled','cancelled')
            if self.ctx.config.agent_total_api_cost_budget_usd is not None:
                return self.finish('Exact combined API pricing is not configured; paid model use blocked by requested USD cap','budget_exhausted')
            for name in ['resolve_paper_identity','discover_fulltext_sources']:
                await self.act(ActionProposal(tool_name=name,arguments={},decision_rationale_summary='Fixed identity/source preparation; no autonomous choice claimed'),'fixed_rule',available=[name])
            if self.tools.identity.identity_status not in {'ambiguous','unresolved'} and self.tools.untried_sources():
                await self.act(ActionProposal(tool_name='fetch_fulltext',arguments={'source_id':self.tools.untried_sources()[0].source_id},decision_rationale_summary='Fixed first-ranked source attempt; model chooses subsequent recovery when necessary'),'fixed_rule')
            while True:
                if self.ctx.cancel_check and self.ctx.cancel_check():return self.finish('user_cancelled','cancelled')
                self.budget.check()
                if self.tools.doc and 'locate_citation' not in self.tools.actions_done:
                    await self.act(ActionProposal(tool_name='locate_citation',arguments={},decision_rationale_summary='Locate actual target markers before exposing bounded evidence to the policy'),'fixed_rule')
                if await self.cache_probe():return self.finish('sufficient_verified_cached_evidence')
                outcome=relation_outcome(self.state)
                if outcome and outcome!='ambiguous':return self.finish('sufficient_verified_evidence')
                if self.state.remaining_tool_budget<=0:raise BudgetExhausted('tools_budget')
                if self.budget.sources_used>=self.budget.sources and not self.tools.doc:return self.finish('source_attempt_budget','budget_exhausted')
                allowed=self.available_actions()
                if allowed==['stop_investigation']:return self.finish('legal_sources_or_new_context_exhausted')
                selected_policy=self.fixed if self.policy_failed else self.policy
                # A successful targeted table read already supplied the requested context.
                # Spend the next calls on extraction/review, not another routing decision.
                last=self.decisions[-1]
                if (last['decision_source']=='llm_decision' and last['selected_action']=='get_table'
                        and last['result_status']=='ok' and self.last_result.get('used_chars',0)>0
                        and 'verify_evidence' in allowed and self.task_budget['models_remaining']>=2
                        and self.state.remaining_model_budget>=2
                        and any(c.get('table_id')==last['tool_arguments_redacted'].get('table_id')
                                for c in self.state.citation_candidates)):
                    await self.act(ActionProposal(tool_name='verify_evidence',arguments={},
                        decision_rationale_summary='Verify the citation after the model requested its comparison table'),
                        'fixed_rule',available=allowed)
                    continue
                try:
                    if selected_policy.decision_source=='llm_decision' and (self.state.remaining_model_budget<=0 or self.task_budget['models_remaining']<=0):raise BudgetExhausted('model_decision_budget')
                    proposal=await selected_policy.decide(self.observe(),allowed,self.tools.registry.schemas(),self.budget)
                    if not isinstance(proposal,ActionProposal):proposal=ActionProposal.model_validate(proposal)
                except BudgetExhausted:raise
                except Exception as e:
                    details=error_record(e,self.ctx.config.effective_light_api_key());self.state.model_errors.append(details)
                    proposal=ActionProposal(tool_name='stop_investigation',arguments={'reason':'decision_model_failed'},decision_rationale_summary='Decision call failed or returned invalid JSON; fixed-rule fallback is explicitly labelled')
                    self.log(proposal,'fixed_rule',self.observe(),{'status':'model_failed','error':details},status='failed',error=details)
                    self.policy_failed=True
                    continue
                result=await self.act(proposal,selected_policy.decision_source,available=allowed)
                if proposal.tool_name=='search_metadata' and result.get('records'):
                    # Rebuild candidates before the policy sees an obsolete empty list.
                    for name in ('resolve_paper_identity','discover_fulltext_sources'):
                        if name not in self.available_actions():break
                        refreshed=await self.act(ActionProposal(tool_name=name,arguments={},
                            decision_rationale_summary='Recheck identity and refresh sources from supplementary metadata'),
                            'fixed_rule')
                        if refreshed.get('status') in {'blocked','temporarily_failed'}:break
                    continue
                if (selected_policy.decision_source=='llm_decision' and result.get('status')=='blocked'
                        and self.action_key(proposal.tool_name,proposal.arguments) in self.used_actions):
                    # The rejected choice stays in the audit. Never charge for an identical loop.
                    self.policy_failed=True
                if proposal.tool_name=='stop_investigation' and result.get('status')=='stop_requested':return self.finish(result['reason'])
        except BudgetExhausted as e:return self.finish(str(e),'budget_exhausted')
        except asyncio.CancelledError:
            return self.finish('user_cancelled','cancelled')
        finally:await self.tools.close()
