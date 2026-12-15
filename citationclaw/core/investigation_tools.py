"""Validated tools bound to one relation; no model-supplied URL, file or code execution."""
import asyncio,copy,json
from pathlib import Path
from urllib.parse import urlsplit
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field
from citationclaw.core.document_schema import PaperIdentity,PaperVersion,SourceCandidate,stable_id
from citationclaw.core.fulltext_cache import catalog,fingerprint
from citationclaw.core.paper_resolver import PaperResolver,normalize_record,match_records
from citationclaw.core.source_discovery import SourceDiscovery
from citationclaw.core.metadata_gateway import MetadataGateway
from citationclaw.core.selective_reader import DocumentReader,initial_contexts
from citationclaw.core.unified_citations import citation_contexts,target_references
from citationclaw.core.investigation_state import BudgetExhausted

class Args(BaseModel):model_config=ConfigDict(extra='forbid',strict=True)
class FetchArgs(Args):source_id:str=Field(min_length=1,max_length=200)
class SearchArgs(Args):provider:Literal['openalex','semantic_scholar','arxiv']
class ParagraphArgs(Args):paragraph_id:str=Field(min_length=1,max_length=200)
class NeighborArgs(ParagraphArgs):radius:int=Field(default=1,ge=0,le=2)
class SectionArgs(Args):section_id:str=Field(min_length=1,max_length=200)
class TableArgs(Args):table_id:str=Field(min_length=1,max_length=200)
class ExpandArgs(Args):level:int=Field(ge=1,le=4)
class StopArgs(Args):reason:str=Field(min_length=1,max_length=120)

class ToolRegistry:
    def __init__(self):self.tools={}
    def register(self,name,args,call):self.tools[name]=(args,call)
    def schemas(self):
        return {name:{'input':args.model_json_schema(),'output':{'type':'object','required':['status','data'],
            'properties':{'status':{'type':'string'},'data':{'type':'object'},'error':{'type':['object','null']}}}} for name,(args,_) in self.tools.items()}
    async def execute(self,name,arguments):
        if name not in self.tools:raise ValueError('Tool is not registered')
        schema,call=self.tools[name];validated=schema.model_validate(arguments)
        data=await call(**validated.model_dump())
        return {'status':data.get('status','ok'),'data':data}

class InvestigationTools:
    def __init__(self,paper,target,session,state,budget,config,*,verify,cancel=None):
        self.paper,self.target,self.session,self.state,self.budget,self.config=paper,target,session,state,budget,config
        self.verify_callback,self.cancel=verify,cancel
        self.doc=None;self.contexts=[];self.read_used=0;self.verification_attempted=False
        self.reference_matches=[]
        self.revision=0;self.verified_revision=-1;self.actions_done=set();self.searches=set()
        self.records=[];self.versions=[];self.sources=[];self.identity=None;self.raw_metadata=[]
        meta=copy.deepcopy(paper.get('Fulltext_Metadata') or paper.get('metadata') or {})
        meta.setdefault('title',paper.get('Paper_Title') or '')
        meta.setdefault('doi',paper.get('doi'))
        if paper.get('PaperIdentity'):
            self.identity=PaperIdentity(**paper['PaperIdentity'])
            # Missing optional metadata must not erase the known DOI/authors in
            # the supplied identity when supplementary records are resolved.
            meta={**self.identity.to_dict(),**{k:v for k,v in meta.items() if v is not None and v!='' and v!=[]}}
        self.seed={'provider':'provided','record_id':'bound_seed','record':meta}
        self.records=[self.seed]
        self.sources=[SourceCandidate(**c) for c in paper.get('SourceCandidates',[])]
        self.versions=[PaperVersion(**v) for v in paper.get('PaperVersions',[])]
        if self.identity is None:
            batch=PaperResolver().resolve([self.seed]);self.identity=batch.identities[0]
        self.state.identity_status=self.identity.identity_status
        self.gateways=[]
        self.registry=ToolRegistry()
        for name,args,method in [('resolve_paper_identity',Args,self.resolve_paper_identity),('discover_fulltext_sources',Args,self.discover_fulltext_sources),
            ('search_metadata',SearchArgs,self.search_metadata),('fetch_fulltext',FetchArgs,self.fetch_fulltext),
            ('get_document_overview',Args,self.get_document_overview),('find_reference',Args,self.find_reference),('locate_citation',Args,self.locate_citation),
            ('get_paragraph',ParagraphArgs,self.get_paragraph),('get_neighbor_paragraphs',NeighborArgs,self.get_neighbor_paragraphs),
            ('get_section',SectionArgs,self.get_section),('get_table',TableArgs,self.get_table),('expand_context',ExpandArgs,self.expand_context),
            ('verify_evidence',Args,self.verify_evidence),('stop_investigation',StopArgs,self.stop_investigation)]:
            self.registry.register(name,args,method)

    def _bind_canonical(self,identity):
        original=identity.canonical_paper_id
        if original!=self.state.citing_paper_id:
            identity.identity_evidence.append({'rule':'relation_bound_alias','resolved_canonical_id':original,'relation_citing_id':self.state.citing_paper_id})
            identity.canonical_paper_id=self.state.citing_paper_id
        return identity

    async def resolve_paper_identity(self):
        self.actions_done.add('resolve_paper_identity')
        if len(self.records)==1 and self.identity.identity_status not in {'ambiguous','unresolved'}:
            self.identity=self._bind_canonical(self.identity)
        else:
            batch=PaperResolver().resolve(self.records)
            seed=batch.record_to_paper.get('bound_seed')
            identity=next((p for p in batch.identities if p.canonical_paper_id==seed),None)
            if identity:self.identity=self._bind_canonical(identity)
        self.state.identity_status=self.identity.identity_status
        return {'status':self.state.identity_status,'identity':self.identity.to_dict()}

    async def discover_fulltext_sources(self):
        self.actions_done.add('discover_fulltext_sources')
        if self.identity.identity_status in {'ambiguous','unresolved'}:
            return {'status':'identity_unresolved','sources':[]}
        accepted=[];seed=normalize_record({'provider':'provided','record':self.identity.to_dict()})
        for record in self.records:
            proof=match_records(seed,normalize_record(record))
            if proof['decision']=='match':accepted.append(record)
        if accepted:
            batch,versions,sources=catalog(self.session.cache,accepted,refresh_metadata=self.config.refresh_metadata,refresh_sources=self.config.refresh_sources)
            for c in sources:c.canonical_paper_id=self.state.citing_paper_id
            for v in versions:v.canonical_paper_id=self.state.citing_paper_id
            if not self.paper.get('local_replay_only'):
                self.sources.extend(sources);self.versions.extend(versions)
        self.sources=list({c.source_id:c for c in self.sources}.values())
        from citationclaw.core.fulltext_cache import source_key
        for index,c in enumerate(self.sources):
            saved=self.session.cache.get('L2',source_key(c),schema='source_v1',refresh=self.config.refresh_sources)
            if saved and saved.get('canonical_paper_id')==c.canonical_paper_id and saved.get('url')==c.url:
                self.sources[index]=SourceCandidate(**saved)
        self.versions=list({v.version_id:v for v in self.versions}.values())
        self.identity.versions=sorted(set(self.identity.versions)|{c.version_id for c in self.sources})
        self.state.available_sources=[c.to_dict() for c in self.sources]
        self.state.source_exclusions=[{'source_id':c.source_id,'reason':'P1_channel_out_of_scope'} for c in self.sources if self.out_of_scope(c)]
        return {'status':'ok','sources':self.state.available_sources}

    async def search_metadata(self,provider):
        if self.paper.get('local_replay_only'):raise ValueError('Local replay cannot perform supplementary network acquisition')
        if not self.config.agent_online_search:raise ValueError('Online metadata search is disabled')
        if provider in self.searches:raise ValueError('This provider was already searched in this relation')
        self.searches.add(provider)
        key=stable_id('agent_metadata',self.state.citing_paper_id,provider,fingerprint(self.seed))
        saved=self.session.cache.get('L1',key,schema='agent_metadata_v1',refresh=self.config.refresh_metadata)
        records=saved.get('records',[]) if saved else None
        logs=[]
        if records is None:
            cooling=self.session.cache.failure(key)
            if cooling:return {'status':'retry_deferred','error':cooling['error']}
            out=self.session.output_dir/'metadata'/self.state.investigation_id.replace(':','_')
            out.mkdir(parents=True,exist_ok=True)
            gateway=MetadataGateway(config=self.config,output_dir=out,timeout=min(12.,self.budget.remaining()),request_budget=1,metrics=self.session.metrics)
            self.gateways.append(gateway)
            if provider=='openalex':
                identifier=self.identity.openalex_id or self.identity.doi
                found=await gateway.call(provider,'get_discovery_work',identifier=identifier) if identifier else await gateway.call(provider,'search_discovery_works',title=self.identity.title,limit=3)
            elif provider=='arxiv':
                found=await gateway.call(provider,'discovery_records',**({'arxiv_id':self.identity.arxiv_id} if self.identity.arxiv_id else {'title':self.identity.title,'limit':3}))
            else:
                identifier=self.identity.semantic_scholar_id or ('DOI:'+self.identity.doi if self.identity.doi else 'ARXIV:'+self.identity.arxiv_id if self.identity.arxiv_id else None)
                if not identifier:return {'status':'identifier_missing','records':[]}
                found=await gateway.call(provider,'get_discovery_paper',identifier=identifier)
            logs=gateway.logs
            records=[{'provider':provider,'record_id':stable_id('agent_record',provider,r),'record':r} for r in found]
            failed=next((e for e in reversed(logs) if e.get('status')=='failed'),None)
            if failed:
                self.session.cache.record_failure(key,failed['error'])
                return {'status':failed.get('failure_status','temporarily_failed'),'error':failed['error'],'events':logs}
            if records:self.session.cache.put('L1',key,{'records':records},schema='agent_metadata_v1',ttl=86400)
        self.records.extend(records);self.raw_metadata.extend(records)
        if records:
            self.actions_done.discard('resolve_paper_identity');self.actions_done.discard('discover_fulltext_sources')
        return {'status':'ok','records':records,'cache_hit':saved is not None,'events':logs}

    def untried_sources(self):
        tried={e['source_id'] for e in self.state.attempted_sources}
        urls={e['url'] for e in self.state.attempted_sources}
        required=self.paper.get('required_version_id')
        ranked=self.session.manager.rank(self.sources,required)
        if getattr(self.config,'agent_first_http_timeout_seconds',None) is not None and not tried:
            # In a controlled first-request test, leave pinned HTML for recovery.
            from citationclaw.core.document_schema import parse_arxiv_id
            ranked.sort(key=lambda c: 0 if c.source_type=='html' and
                        parse_arxiv_id(c.url)[0] and not parse_arxiv_id(c.url)[1] else 1)
        material_ids=getattr(self.session.manager.fetcher,'materials',{})
        manager=self.session.manager
        if getattr(manager,'content_budget',None)==0:
            # Never offer a paid-only request that the local budget cannot authorize.
            # Retain local replay and possible shared-cache hits.
            def possible(c):
                if not c.requires_api_key or c.source_id in material_ids:return True
                cache=getattr(manager,'shared_cache',None)
                if not cache or getattr(manager.fetcher,'refresh',False):return False
                key=stable_id("document_lookup",c.canonical_paper_id,c.version_id,c.provider,c.url,c.source_type)
                return key in getattr(manager.fetcher,'memory',{}) or cache.has_entry('L3',key,schema='document_pointer_v1')
            ranked=[c for c in ranked if possible(c)]
        # Explicit replay materials are available without another HTTP request.
        ranked.sort(key=lambda c:0 if c.source_id in material_ids else 1)
        return [c for c in ranked if c.source_id not in tried and c.url not in urls
            and not self.out_of_scope(c)
            and c.source_type in {'html','tei_xml','pdf'} and c.access_status not in {'restricted','unavailable'}
            and c.identity_status not in {'ambiguous','unresolved'} and (not required or c.version_id==required)]

    @staticmethod
    def out_of_scope(candidate):
        host=(urlsplit(candidate.url).hostname or '').casefold()
        return any(host==domain or host.endswith('.'+domain) for domain in {'ar5iv.org','ar5iv.labs.arxiv.org','github.com','githubusercontent.com','huggingface.co'})

    async def fetch_fulltext(self,source_id):
        candidate=next((c for c in self.untried_sources() if c.source_id==source_id),None)
        if candidate is None:raise ValueError('Source is not an untried permitted candidate')
        self.budget.take('sources')
        timeout=min(self.config.agent_http_timeout_seconds,self.budget.remaining())
        first_cap=getattr(self.config,'agent_first_http_timeout_seconds',None)
        if self.budget.sources_used==1 and first_cap is not None:
            timeout=min(timeout,first_cap)
        self.session.manager.fetcher.timeout=timeout
        try:
            result=await self.session.manager.acquire(self.identity,[candidate],versions=self.versions,
                required_version_id=self.paper.get('required_version_id'),target=self.target,require_target_citations=True)
        except asyncio.CancelledError:
            self.state.attempted_sources.append(dict(source_id=source_id,url=candidate.url,
                version_id=candidate.version_id,timeout_seconds=timeout,status='failed',
                attempts=[dict(source_id=source_id,status='cancelled')]))
            raise
        attempt={'source_id':candidate.source_id,'url':candidate.url,'version_id':candidate.version_id,'attempts':copy.deepcopy(result.attempts),'status':result.status}
        attempt['timeout_seconds']=timeout
        self.state.attempted_sources.append(attempt)
        if result.document:
            self.doc=result.document
            from citationclaw.core.agent_evidence import pin_observed_version
            self.doc,proof=pin_observed_version(self.doc,self.identity,self.versions)
            self.state.version_verified=proof['verified']
            self.state.document_status='partial' if result.status=='partial' or self.doc.completeness_status!='structurally_complete' else 'available'
            self.state.current_document_version=self.doc.version_id
            self.state.document_history.append({'document_id':self.doc.document_id,'content_hash':self.doc.content_hash,'source_type':self.doc.source_type,
                'source_url':self.doc.source_url,'version_id':self.doc.version_id,'identity_status':self.doc.identity_status,'completeness_status':self.doc.completeness_status})
            self.state.document_history[-1]['target_citation_found']=any(e.get('target_citation_found') for e in result.attempts)
            self.contexts=[];self.revision+=1;self.verification_attempted=False
            self.actions_done.discard('locate_citation');self.state.citation_candidates=[];self.state.current_reading_level=0
        elif self.doc is None:
            statuses=[a.get('status') for a in result.attempts]
            self.state.document_status='parse_failed' if any(s in {'parse_failed','unsupported_html','invalid_xml','empty_document'} for s in statuses) else 'unavailable'
        self.state.available_sources=[c.to_dict() for c in self.sources]
        return {'status':result.status,'attempts':result.attempts,'document':self.state.document_history[-1] if result.document else None}

    def reader(self):
        remaining=self.config.reading_budget-self.read_used
        if remaining<=0:raise BudgetExhausted('reading_character_budget')
        return DocumentReader(self.doc,identity=self.identity.to_dict(),budget=remaining)

    def add_units(self,result,*,candidates=None):
        self.read_used+=result.get('used_chars',0)
        if self.doc is None:return result
        direct=candidates if candidates is not None else citation_contexts(self.doc,self.target)
        existing={c.get('paragraph_id') or 'ref:'+str(c.get('reference_id')):c for c in self.contexts}
        for unit in result.get('items',[]):
            if not unit.get('text'):continue
            matches=[c for c in direct if c.get('section')!='References' and (c.get('paragraph_id')==unit.get('paragraph_id') or c.get('table_id') and c.get('table_id')==unit.get('table_id'))
                     and (c.get('citation_marker') or '') in unit['text'] and (unit['text'] in c['text'] or c['text'] in unit['text'])]
            values=[{**c,'text':unit['text'] if unit['text'] in c['text'] else c['text']} for c in matches]
            if not values:
                values=[{**unit,'paragraph_id':unit.get('paragraph_id') or stable_id('context',self.doc.document_id,unit),'section':unit.get('section_title') or 'Unknown',
                    'match_type':'context','evidence_eligible':False}]
            for value in values:
                key=value['paragraph_id'];old=existing.get(key)
                if old is None or len(value['text'])>len(old['text']):existing[key]=value
        self.contexts=list(existing.values());self.revision+=1
        self.state.current_reading_level=max(self.state.current_reading_level,result.get('level',0))
        self.state.citation_candidates=[copy.deepcopy(c) for c in self.contexts if c.get('match_type')=='direct']
        return result

    async def locate_citation(self):
        if self.doc is None:raise ValueError('No acquired document')
        self.actions_done.add('locate_citation')
        contexts,scope=initial_contexts(self.doc,self.target,budget=max(1,self.config.reading_budget-self.read_used),level=1)
        self.read_used+=scope['used_chars'];self.contexts=contexts;self.revision+=1
        self.state.current_reading_level=1
        self.state.citation_candidates=[copy.deepcopy(c) for c in contexts if c.get('match_type')=='direct']
        return {'status':'located' if self.state.citation_candidates else 'citation_not_located','items':contexts,'scope':scope}
    async def get_document_overview(self):return self.add_units(self.reader().get_document_overview())
    async def find_reference(self):
        result=self.reader().find_reference(self.target);self.read_used+=result['used_chars']
        self.reference_matches=result['items']
        if len(self.reference_matches)>1:self.state.unresolved_questions.append('Multiple bibliography entries match; individual target identity remains uncertain')
        return {'status':'ok',**result}
    async def get_paragraph(self,paragraph_id):
        if self.config.agent_max_reading_level<2:raise BudgetExhausted('maximum_reading_level')
        return self.add_units(self.reader().get_paragraph(paragraph_id))
    async def get_neighbor_paragraphs(self,paragraph_id,radius=1):
        if self.config.agent_max_reading_level<2:raise BudgetExhausted('maximum_reading_level')
        return self.add_units(self.reader().get_neighbor_paragraphs(paragraph_id,radius))
    async def get_section(self,section_id):
        if self.config.agent_max_reading_level<3:raise BudgetExhausted('maximum_reading_level')
        return self.add_units(self.reader().get_section(section_id))
    async def get_table(self,table_id):
        if self.config.agent_max_reading_level<2:raise BudgetExhausted('maximum_reading_level')
        return self.add_units(self.reader().get_table(table_id))
    async def expand_context(self,level):
        if level>self.config.agent_max_reading_level:raise BudgetExhausted('maximum_reading_level')
        if level<=self.state.current_reading_level:raise ValueError('Reading scope must expand')
        reader=self.reader()
        if level==2:
            parts=[]
            for c in self.state.citation_candidates:
                parts.extend(reader.get_table(c['table_id'])['items'] if c.get('table_id') else reader.get_paragraph(c['paragraph_id'])['items'])
                if not c.get('table_id'):parts.extend(reader.get_neighbor_paragraphs(c['paragraph_id'])['items'])
            result={'items':parts,'level':2,'used_chars':reader.used,'budget_chars':reader.budget}
        else:result=reader.expand_context(self.target,level)
        self.state.current_reading_level=level
        return self.add_units(result)
    async def verify_evidence(self):
        if self.doc is None or not self.state.citation_candidates:raise ValueError('No source-bound citation to verify')
        if self.verified_revision==self.revision:raise ValueError('This exact reading scope was already verified')
        self.verification_attempted=True;self.verified_revision=self.revision
        return await self.verify_callback(self)
    async def stop_investigation(self,reason):return {'status':'stop_requested','reason':reason}
    async def close(self):
        for gateway in self.gateways:await gateway.close()
