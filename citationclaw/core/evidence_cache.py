"""L5 is relation+version+content+analysis keyed and admits verified quotes only."""
import hashlib
from pathlib import Path
from citationclaw.core.document_schema import stable_id
from citationclaw.core.evidence_audit import error_record
from citationclaw.core.unified_citations import bind_verified_items


def analysis_version(config,doc,*,reading_budget=8000,tag=""):
    core=Path(__file__).resolve().parent
    root=core.parent
    paths=[*sorted((root/'config/prompts').glob('citation_extract*.txt')),root/'config/prompts/citation_review.txt',
           core/'evidence_audit.py',core/'unified_citations.py',core/'selective_reader.py',
           root/'skills/phase4_citation_extract.py',root/'skills/phase4_unified.py']
    hashes={p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.is_file()}
    model=getattr(config,'dashboard_model','') or config.openai_model
    return stable_id('analysis',model,config.effective_light_base_url(),doc.parser_version,hashes,
                     {'schema':'evidence_v3','reading_level':2,'reading_budget':reading_budget,'tag':tag})


async def analyze_cached(cache,metrics,doc,target,contexts,version,analyze,*,refresh=False,configured=True,secrets=()):
    target_id=target.get('canonical_paper_id') or target.get('_target_id')
    if not target_id:
        items=await analyze()
        return bind_verified_items(items,contexts,doc),'uncached',None
    key=stable_id('evidence',target_id,doc.canonical_paper_id,doc.version_id,doc.content_hash,version,
                  {k:target.get(k) for k in ('title','doi','arxiv_id','authors','year')})
    async with cache.lease(key):
        saved=cache.get('L5',key,schema='verified_evidence_v3',refresh=refresh)
        if saved is not None and (not isinstance(saved,dict) or not isinstance(saved.get('items'),list) or not all(isinstance(i,dict) for i in saved['items'])):
            cache.invalidate('L5',key);saved=None
        if saved:
            items=bind_verified_items(saved.get('items'),contexts,doc)
            if items and all(item.get('verification_status')=='verified' for item in items):
                if metrics:metrics.add('evidence_cache_hits')
                return items,'hit',None
            cache.invalidate('L5',key)
        failure=cache.failure(key) if not refresh else None
        if not configured:return None,'not_configured',None
        if failure:return None,'retry_deferred',failure['error']
        try:
            raw=await analyze()
            if raw is None:
                details=getattr(analyze,'last_error',None) or {'type':'ModelAnalysisFailed','message':'Existing extraction/review returned failure; no semantic empty result was cached'}
                cache.record_failure(key,details)
                return None,'failed',details
            items=bind_verified_items(raw,contexts,doc)
            verified=[item for item in items if item.get('verification_status')=='verified' and item.get('purpose') and item.get('sentiment')
                      and isinstance(item.get('original_quote'),str) and len(item['original_quote'])<=4000]
            if verified and len(verified)==len(items):
                cache.put('L5',key,{'items':verified,'analysis_version':version},schema='verified_evidence_v3',ttl=90*86400)
            cache.clear_failure(key)
            return items,'miss',None
        except Exception as error:
            details=error_record(error,*secrets)
            cache.record_failure(key,details)
            return None,'failed',details
