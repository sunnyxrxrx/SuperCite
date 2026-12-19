"""Exhaustive candidate extraction, not automatic semantic certification."""
import re
from .evidence_verifier import key,norm


def extract(report,evidence,reviews=None):
    if re.search(r'<(?:html|body|div|p|article|table)\b',report,re.I):
        from bs4 import BeautifulSoup
        page=BeautifulSoup(report,'html.parser')
        for tag in page.select('script,style,head,noscript'):
            tag.decompose()
        for tag in page.select('p,li,div,tr,br'):
            tag.insert_after('\n')
        report=page.get_text()
    seen=set()
    for unit in re.split(r'[\n。！？；;]+|(?<=\.)\s+|，(?=并且|同时|此外|但该|而该)',report):
        unit=unit.strip()
        if not unit or not re.search(r'\w',unit):
            continue
        cid=key(unit)
        if cid in seen:
            continue
        seen.add(cid)
        ids=[e['evidence_id'] for e in evidence if e['evidence_id'] in unit or
             (e['claim_text'] and norm(e['claim_text']).rstrip('。')==norm(unit))]
        review=(reviews or {}).get(cid,{})
        ok=(review.get('method') in ('human_verified','model_verified') and review.get('reviewer')
            and review.get('status') in ('verified','partially_supported','unsupported','contradicted','unverifiable'))
        tags=[k for k,rx in [('positive_evaluation','肯定|赞扬|正评|认可'),('method_adoption','使用|采用|沿用'),
              ('method_extension','改进|扩展|拓展'),('background','背景|综述|提及'),
              ('uncertain','未知|无法|未能|不确定')] if re.search(rx,unit)]
        yield dict(claim_id=cid,claim_text=unit,evidence_ids=review.get('evidence_ids',ids) if ok else ids,
                   verification_status=review['status'] if ok else 'unverifiable',
                   rationale=review.get('rationale') if ok else 'pending independent atomization and review',
                   source_url=review.get('source_url') if ok else None,
                   reviewer=review.get('reviewer') if ok else None,
                   method=review['method'] if ok else 'pending',strata=tags or ['other'])
