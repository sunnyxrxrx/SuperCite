"""Explicit scope selection followed by lazy document acquisition, never sentiment ranking."""
import json
from pathlib import Path
from citationclaw.core.document_schema import normalize_doi
from citationclaw.core.citation_identity import relation_key
from citationclaw.core.shared_cache import SharedCache
from citationclaw.core.resource_metrics import ResourceMetrics
from citationclaw.core.fulltext_cache import catalog
from citationclaw.core.fulltext_manager import FullTextManager

DEFAULT_CACHE_ROOT=Path(__file__).resolve().parents[2]/'data/cache/shared_stage3'


def plan_relations(papers,*,fulltext_budget=12,relation_limit=0):
    if fulltext_budget<0 or relation_limit<0:raise ValueError('Scope limits cannot be negative')
    selected,documents,relations=0,set(),set()
    plan=[]
    for index,p in enumerate(papers):
        meta=p.get('Fulltext_Metadata') or p.get('metadata') or {}
        citing=p.get('canonical_citing_paper_id') or meta.get('canonical_paper_id') or normalize_doi(meta.get('doi') or p.get('doi')) or p.get('Citing_Paper_ID')
        relation=relation_key(p)
        version=p.get('required_version_id') or p.get('version_id')
        key=(citing,version)
        reason=None
        if not citing:reason='identity_not_resolved'
        elif p.get('Identity_Status') in {'ambiguous','unresolved'}:reason='identity_not_resolved'
        elif p.get('Is_Self_Citation') is True:reason='self_citation_scope'
        elif relation in relations:reason='duplicate_relation'
        elif relation_limit and selected>=relation_limit:reason='relation_limit'
        elif key not in documents and len(documents)>=fulltext_budget:reason='fulltext_budget'
        if reason is None:
            documents.add(key);relations.add(relation);selected+=1
        plan.append({'input_index':index,'relation_id':relation,'selected':reason is None,
                     'reason':reason or 'within_explicit_input_scope','fulltext_checked':False,
                     'selection_rule':'input order within existing bounded sample; no sentiment, OA status or anticipated praise ranking'})
    return plan


class LazyReadingSession:
    def __init__(self,config,output_dir,*,manager=None,cache=None,metrics=None):
        self.metrics=metrics or ResourceMetrics()
        self.cache=cache or SharedCache(getattr(config,'cache_root','') or DEFAULT_CACHE_ROOT,enabled=getattr(config,'cache_enabled',True))
        self.config,self.output_dir=config,Path(output_dir)
        self.manager=manager or FullTextManager(shared_cache=self.cache,metrics=self.metrics,
            refresh_documents=getattr(config,'refresh_documents',False),output_dir=self.output_dir,
            api_key=getattr(config,'openalex_api_key',None),content_budget_usd=getattr(config,'fulltext_content_budget_usd',0.),
            format_order=getattr(config,'fulltext_format_order',['html','tei_xml','pdf']),max_attempts=getattr(config,'fulltext_max_attempts',4))
        self.plan=[]

    async def document(self,paper):
        if paper.get('PaperIdentity') and paper.get('SourceCandidates') is not None:
            from citationclaw.core.document_schema import PaperIdentity,PaperVersion,SourceCandidate,stable_id
            identity=PaperIdentity(**paper['PaperIdentity'])
            sources=[SourceCandidate(**s) for s in paper['SourceCandidates']]
            versions=[PaperVersion(**v) for v in paper.get('PaperVersions',[])]
            for provider in {s.provider for s in sources} or {'provided'}:
                key=stable_id('metadata',identity.canonical_paper_id,provider)
                if self.cache.get('L1',key,schema='metadata_v2',refresh=self.config.refresh_metadata) is None:
                    self.cache.put('L1',key,{'identity':identity.to_dict()},schema='metadata_v2',ttl=86400)
            from citationclaw.core.fulltext_cache import source_key,save_source
            for i,c in enumerate(sources):
                stored=self.cache.get('L2',source_key(c),schema='source_v1',refresh=self.config.refresh_sources)
                if stored:sources[i]=SourceCandidate(**stored)
                else:save_source(self.cache,c)
            result=await self.manager.acquire(identity,sources,versions=versions,target=paper.get('Target_Metadata'),
                required_version_id=paper.get('required_version_id'),require_target_citations=bool(paper.get('Target_Metadata')))
            paper['Fulltext_Acquisition_Status']=result.status
            return result.document
        meta={**(paper.get('Fulltext_Metadata') or paper.get('metadata') or {})}
        meta.setdefault('title',paper.get('Paper_Title') or paper.get('title') or '')
        meta.setdefault('doi',paper.get('doi'))
        if not meta.get('openalex_id') and str(paper.get('Citing_Paper_ID','')).startswith('openalex:'):
            meta['openalex_id']=paper['Citing_Paper_ID'].split(':',1)[1]
        if not any(meta.get(k) for k in ('doi','openalex_id','s2_id','arxiv_id','canonical_paper_id')):
            return None
        batch,versions,sources=catalog(self.cache,[meta],refresh_metadata=getattr(self.config,'refresh_metadata',False),refresh_sources=getattr(self.config,'refresh_sources',False))
        target=paper.get('Target_Metadata') or {'title':paper.get('Citing_Paper')}
        result=await self.manager.acquire(batch.identities[0],sources,versions=versions,
            required_version_id=paper.get('required_version_id'),target=target,require_target_citations=True)
        paper['Fulltext_Acquisition_Status']=result.status
        return result.document

    def save(self,plan):
        self.output_dir.mkdir(parents=True,exist_ok=True)
        for filename,value in [('cache_metrics.json',self.cache.metrics()),('acquisition_metrics.json',self.metrics.snapshot())]:
            (self.output_dir/filename).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
        for filename,values in [('selection_log.jsonl',plan),('fulltext_acquisition_log.jsonl',self.manager.fetcher.logs+self.manager.logs),('resource_events.jsonl',self.metrics.events),('cache_events.jsonl',self.cache.events)]:
            with (self.output_dir/filename).open('w',encoding='utf-8') as stream:
                for value in values:stream.write(json.dumps(value,ensure_ascii=False)+'\n')

    async def close(self):await self.manager.close()
