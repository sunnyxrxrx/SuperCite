"""Cache adapters around the existing Stage 1 catalog and Stage 2 fetchers/parsers."""
import copy
import hashlib
import json
from pathlib import Path
from citationclaw.core.document_schema import stable_id, parse_arxiv_id, SourceCandidate, PaperVersion
from citationclaw.core.unified_document import UnifiedDocument
from citationclaw.core.fulltext_fetcher import FetchResult, FetchError
from citationclaw.core.paper_resolver import PaperResolver
from citationclaw.core.source_discovery import SourceDiscovery


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def source_key(c):
    return stable_id("source_cache",c.canonical_paper_id,c.version_id,c.provider,c.source_id)


def save_source(cache,c):
    ttl=300 if c.access_status in {"restricted","unavailable","temporarily_failed"} else 86400
    cache.put("L2",source_key(c),c.to_dict(),schema="source_v1",ttl=ttl)


def catalog(cache,items,*,refresh_metadata=False,refresh_sources=False):
    # Reuse resolver and discovery; this function never invents an API request.
    batch=PaperResolver().resolve(items)
    all_versions,all_sources=[],[]
    for identity in batch.identities:
        records=[r for r in batch.records if batch.record_to_paper[r.record_id]==identity.canonical_paper_id]
        for record in records:
            key=stable_id("metadata",identity.canonical_paper_id,record.provider)
            previous=cache.get("L1",key,schema="metadata_v2",refresh=refresh_metadata)
            if previous is None or previous.get("record_hash")!=fingerprint(record.raw):
                cache.put("L1",key,{"identity":identity.to_dict(),"record":record.raw,"record_hash":fingerprint(record.raw)},schema="metadata_v2",ttl=86400)
        index_key=stable_id("source_index",identity.canonical_paper_id,[(r.provider,fingerprint(r.raw)) for r in records])
        index=cache.get("L2",index_key,schema="source_index_v1",refresh=refresh_sources)
        if index is not None and (not isinstance(index,dict) or not isinstance(index.get('keys'),list) or not isinstance(index.get('versions'),list)):
            cache.invalidate('L2',index_key);index=None
        sources=[cache.get("L2",k,schema="source_v1",refresh=refresh_sources) for k in index["keys"]] if index else []
        if index is not None and all(s is not None for s in sources):
            versions=[PaperVersion(**v) for v in index["versions"]]
            sources=[SourceCandidate(**s) for s in sources]
        else:
            one=PaperResolver().resolve([{"record_id":r.record_id,"provider":r.provider,"record":r.raw} for r in records])
            versions,sources,_=SourceDiscovery().discover(one)
            for c in sources:save_source(cache,c)
            cache.put("L2",index_key,{"keys":[source_key(c) for c in sources],"versions":[v.to_dict() for v in versions]},schema="source_index_v1",ttl=86400)
        identity.versions=sorted({v.version_id for v in versions})
        all_versions.extend(versions);all_sources.extend(sources)
    return batch,all_versions,all_sources


class CachedFetcher:
    def __init__(self,inner,cache,metrics,*,refresh=False,materials=None):
        self.inner,self.cache,self.metrics=inner,cache,metrics
        self.refresh,self.refreshed=refresh,set()
        self.materials=materials or {}
        self.memory={}
        self.content_authorizer=None
        inner.metrics=metrics

    @property
    def logs(self):return self.inner.logs
    @property
    def requests(self):return self.inner.requests
    @property
    def timeout(self):return self.inner.timeout
    @timeout.setter
    def timeout(self,value):self.inner.timeout=value

    def allowed(self,c):
        return bool(c.source_id in self.materials or c.license and c.license.casefold().startswith(("cc-","cc0","public-domain")))

    async def fetch(self,c,*,api_key=None):
        key=stable_id("document_lookup",c.canonical_paper_id,c.version_id,c.provider,c.url,c.source_type)
        refresh=self.refresh and key not in self.refreshed
        if not refresh and key in self.memory:
            if self.metrics:self.metrics.add("document_cache_hits",scope="memory")
            return self.memory[key]
        async with self.cache.lease(key):
            pointer=self.cache.get("L3",key,schema="document_pointer_v1",refresh=refresh)
            if pointer is not None and not isinstance(pointer,dict):
                self.cache.invalidate('L3',key);pointer=None
            result=None
            if pointer:
                if pointer.get("material_path"):
                    try:
                        data=Path(pointer["material_path"]).read_bytes()
                        if hashlib.sha256(data).hexdigest()!=pointer["content_hash"]:raise ValueError("Local material hash changed")
                    except (OSError,ValueError):
                        self.cache.invalidate("L3",key);data=None
                else:
                    data=self.cache.get_bytes("L3",pointer["payload_key"],schema="raw_document_v1")
                if data is not None and hashlib.sha256(data).hexdigest()==pointer["content_hash"]:
                    result=FetchResult(data,pointer["source_url"],pointer.get("retrieved_at"),pointer.get("encoding"),pointer.get("content_type",""))
                    if self.metrics:self.metrics.add("document_cache_hits",scope="shared")
            if result is None:
                failure=self.cache.failure(key) if not refresh else None
                if failure:
                    raise FetchError("retry_deferred", "Recent technical acquisition failure; retry after bounded cooldown")
                try:
                    material=self.materials.get(c.source_id)
                    if material:
                        data=Path(material["path"]).read_bytes()
                        if len(data)>20_000_000:raise ValueError("Local material exceeds byte limit")
                        if material.get("sha256") and hashlib.sha256(data).hexdigest()!=material["sha256"]:
                            raise ValueError("Registered replay material hash differs")
                        result=FetchResult(data,c.url,material.get("retrieved_at"),None,"local_replay")
                        if self.metrics:self.metrics.add("local_material_reads")
                        self.logs.append({"event":"local_material_read","source_id":c.source_id,"bytes":len(data),"network_request":False})
                    else:
                        if c.requires_api_key:
                            if not self.content_authorizer:raise FetchError('not_configured','No Content cost authorizer')
                            self.content_authorizer(c)
                        result=await self.inner.fetch(c,api_key=api_key)
                    if self.allowed(c):
                        digest=hashlib.sha256(result.data).hexdigest()
                        raw_key=stable_id("document",c.canonical_paper_id,c.version_id,c.provider,c.url,digest)
                        ttl=365*86400 if parse_arxiv_id(c.url)[1] else 6*3600
                        pointer={"payload_key":raw_key,"content_hash":digest,"source_url":result.final_url,
                                 "retrieved_at":result.retrieved_at,"encoding":result.encoding,"content_type":result.content_type,
                                 "persistence_basis":"user_authorized_local_replay" if material else "declared_license", "license":c.license}
                        if material:pointer["material_path"]=str(Path(material["path"]).resolve())
                        else:self.cache.put_bytes("L3",raw_key,result.data,schema="raw_document_v1",ttl=ttl)
                        self.cache.put("L3",key,pointer,schema="document_pointer_v1",ttl=ttl)
                    self.cache.clear_failure(key)
                except Exception as error:
                    from citationclaw.core.evidence_audit import error_record
                    details=error_record(error,api_key)
                    details['failure_status']=getattr(error,'status',None)
                    self.cache.record_failure(key,details)
                    raise
            self.refreshed.add(key);self.memory[key]=result
            return result

    async def close(self):await self.inner.close()


def rebind(parsed,c,version,retrieved_at=None):
    doc=UnifiedDocument.from_dict(copy.deepcopy(parsed))
    old=doc.document_id
    new=stable_id("document",c.canonical_paper_id,c.version_id,doc.content_hash,version)
    mapping={}
    if new!=old:
        for namespace,values,field in [("section",doc.sections,"section_id"),("paragraph",doc.paragraphs,"paragraph_id"),("table",doc.tables,"table_id"),("mention",doc.citation_mentions,"mention_id")]:
            for value in values:
                if value.get(field):mapping[value[field]]=stable_id(namespace,new,value[field])
    def walk(value):
        if isinstance(value,dict):
            for k,v in value.items():
                if (k.endswith("_id") or k=="citation_mentions") and isinstance(v,str):value[k]=mapping.get(v,v)
                elif k=="citation_mentions" and isinstance(v,list) and all(isinstance(s,str) for s in v):value[k]=[mapping.get(s,s) for s in v]
                else:walk(v)
        elif isinstance(value,list):
            for item in value:walk(item)
    data=doc.to_dict();walk(data);doc=UnifiedDocument.from_dict(data)
    doc.document_id,doc.canonical_paper_id,doc.version_id=new,c.canonical_paper_id,c.version_id
    doc.source_provider,doc.source_type,doc.source_url=c.provider,c.source_type,c.url
    doc.parser_version,doc.retrieved_at=version,retrieved_at
    doc.identity_status,doc.identity_evidence="not_checked",[]
    doc.raw_document_path=None
    return doc


class CachedParser:
    def __init__(self,inner,cache,fetcher,metrics,version_tag=""):
        self.inner,self.cache,self.fetcher,self.metrics=inner,cache,fetcher,metrics
        module=Path(__import__(type(inner).__module__,fromlist=['x']).__file__)
        dependencies=[module,module.parent/'community_links.py',module.parent/'unified_document.py',module.parent/'document_schema.py',module.parent/'pdf_parser.py']
        import importlib.metadata
        libraries={}
        for name in ('beautifulsoup4','lxml','PyMuPDF'):
            try:libraries[name]=importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:libraries[name]='not_installed'
        self.version=fingerprint({"name":type(inner).__name__,"code":{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in dependencies},"libraries":libraries,"tag":version_tag,"schema":"unified-v1.0"})
        self.memory={}

    def parse(self,data,c,**kwargs):
        key=stable_id("parsed",hashlib.sha256(data).hexdigest(),type(self.inner).__name__,self.version)
        if key in self.memory:
            if self.metrics:self.metrics.add("parsed_cache_hits",scope="memory")
            return rebind(self.memory[key],c,self.version,kwargs.get("retrieved_at"))
        with self.cache.sync_lease(key):
            parsed=self.cache.get("L4",key,schema="unified_cache_v1")
            if parsed is not None:
                try:
                    doc=UnifiedDocument.from_dict(parsed)
                    if doc.content_hash!=hashlib.sha256(data).hexdigest() or not all(isinstance(parsed.get(k),list) for k in ('paragraphs','sections','references','tables','citation_mentions')):
                        raise ValueError('Parsed cache schema/content hash mismatch')
                except (ValueError,TypeError,KeyError):self.cache.invalidate("L4",key);parsed=None
            if parsed is None:
                if self.metrics:self.metrics.add("parse_count")
                doc=self.inner.parse(data,c,**kwargs)
                parsed=doc.to_dict()
                if doc.parse_status in {"ok","partial"} and self.fetcher.allowed(c):
                    self.cache.put("L4",key,parsed,schema="unified_cache_v1",ttl=365*86400)
            elif self.metrics:self.metrics.add("parsed_cache_hits",scope="shared")
            self.memory[key]=parsed
            return rebind(parsed,c,self.version,kwargs.get("retrieved_at"))
