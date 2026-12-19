"""Supplementary measure for the two archived pilot PDFs only."""
import re
import unicodedata
from .evidence_verifier import match, norm
from .score_smoke import PRIVATE, digest, read

def body(pages):
    """Stop at the verified reference heading in these two PDFs."""
    for number,text in enumerate(pages,1):
        text=unicodedata.normalize('NFKC',text)
        parts=re.split(r'(?im)^\s*(?:\d+\.\s*)?references\s*$',text,maxsplit=1)
        # Keep both a literal whitespace fold and a line-break dehyphenation.
        for variant in dict.fromkeys((norm(parts[0]),' '.join(parts[0].split()))):
            yield number,variant
        if len(parts)>1:
            return
    raise ValueError('reference boundary not found')

def verify(quote,marker,pages):
    q=norm(unicodedata.normalize('NFKC',quote))
    if not re.search(r'\[[\d, ]*\b'+re.escape(marker)+r'\b[\d, ]*\]',q):
        return None
    for page,text in pages:
        if match(q,text)!='no_match':
            return page
    return None

def audit(uid):
    import pymupdf
    src=PRIVATE/'online/20261219T055334415603Z'
    folder=PRIVATE/'docker_reviews'/uid
    evidence={x['id']:x for x in read(folder/'independent.json')['evidence']}
    documents={}
    for eid,file,marker in [('E4','1703.08019.pdf','11'),('E5','karita17_interspeech.pdf','5')]:
        e=evidence[eid]
        if digest(src/file)!=e['sha256']:
            raise ValueError('PDF drift')
        with pymupdf.open(src/file) as doc:
            pages=list(body(page.get_text() for page in doc))
        if not verify(e['quote'],marker,pages):
            raise ValueError('positive passage not found '+eid)
        documents[e['target'],e['citing']]=(marker,pages)
    result={}
    for name in ('citationclaw','codex'):
        quotes={}
        for e in read(folder/(name+'.json'))['evidence']:
            if not e['original_quote'].strip() or not e['in_scope']: continue
            doc=documents.get((e['target'],e['citing']))
            compatible=not e['submitted_version'] or e['submitted_version']==e['reference_version']
            page=verify(e['original_quote'],*doc) if doc and compatible else None
            quotes[e['quote_id']]=dict(citing=e['citing'],page=page,original_match=e['match'],
                status='body_marker_match' if page else 'unknown')
        result[name]=dict(unique=len(quotes),matched=sum(bool(x['page']) for x in quotes.values()),quotes=quotes)
    return result
