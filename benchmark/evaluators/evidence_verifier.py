"""Only reviewer-controlled records may supply proof. No participant imports."""
import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET


def norm(s):
    s=unicodedata.normalize('NFC',s or '').replace('\u00ad','')
    s=s.translate(str.maketrans({'ﬁ':'fi','ﬂ':'fl','ﬀ':'ff','ﬃ':'ffi','ﬄ':'ffl'}))
    s=re.sub(r'(?<=[A-Za-z])[-‐][ \t]*\r?\n[ \t]*(?=[a-z])','',s)
    return ' '.join(s.split())


def key(*parts):
    return hashlib.sha256('\x1f'.join(norm(p) for p in parts).encode()).hexdigest()


def match(quote,passage):
    if not norm(quote) or not passage:
        return 'no_match'
    # Literal passage or a bounded continuous span; no edit distance.
    for q,p,mode in [(quote,passage,'exact'),(norm(quote),norm(passage),'normalized')]:
        if q==p or (len(q)>=12 and re.search(r'(?<![A-Za-z0-9])'+re.escape(q)+r'(?![A-Za-z0-9])',p)):
            return mode
    return 'no_match'


def tei_passage(path,sha,ordinal):
    data=path.read_bytes()
    if hashlib.sha256(data).hexdigest()!=sha or ordinal<1:
        raise ValueError('invalid document or location')
    p=ET.fromstring(data).findall('.//{*}body//{*}p')[ordinal-1]
    return ''.join(p.itertext()).strip()


def identity(submitted,reference):
    """Compare only independently known fields. Absence is not a contradiction."""
    if not reference:
        return None
    checked=set()
    for field in ('doi','title','authors','version'):
        x,y=submitted.get(field),reference.get(field)
        if not x or not y:
            continue
        if field=='authors':
            if not isinstance(x,list) or not all(isinstance(v,str) for v in x):
                return None
            x,y='|'.join(x),'|'.join(y)
        if not isinstance(x,str) or not isinstance(y,str):
            return None
        x,y=[norm(v).casefold() for v in (x,y)]
        if field=='doi':
            x,y=[v.removeprefix('https://doi.org/') for v in (x,y)]
        if x!=y:
            return None if field=='version' or not reference.get('canonical_confirmed') else False
        checked.add(field)
    required={k for k in ('title','authors','doi','version') if reference.get(k)}
    return True if {'title','authors'}<=checked and required<=checked else None


class EvidenceVerifier:
    def __init__(self,records=None,aliases=None):
        self.records=records or {}
        self.aliases=aliases or {}

    def canonical(self,x):
        x=str(x or '').removeprefix('openalex:').removeprefix('https://openalex.org/')
        return self.aliases.get(x,x)

    def pair(self,r):
        return self.canonical(r.get('target')),self.canonical(r.get('citing'))

    def verify(self,r):
        pair=self.pair(r)
        ref=self.records.get(pair,{})
        raw=r.get('quote') if isinstance(r.get('quote'),str) else ''
        claim=r.get('claim') if isinstance(r.get('claim'),str) else ''
        qid=key(*pair,raw)
        eid=key(qid,claim)
        # Reviews are keyed to the exact normalized quote and claim, never just to the paper.
        review=ref.get('reviews',{}).get(eid,{})
        trusted=review.get('method')=='human_verified' and bool(review.get('reviewer'))
        version=r.get('source_version') or r.get('version')
        diff=bool(version and ref.get('version') and version!=ref['version'])
        passages=ref.get('passages',[])
        def passage_match(p):
            marker=p.get('required_marker')
            q=unicodedata.normalize('NFKC',raw) if marker else raw
            if marker and not re.search(r'\[[\d, ]*\b'+re.escape(marker)+r'\b[\d, ]*\]',q):
                return 'no_match'
            return match(q,p['text'])
        found=next(((p,how) for p in passages if p.get('linked') is True
                    and (how:=passage_match(p))!='no_match'),(None,'no_match'))
        passage,how=found
        result='unverifiable'
        quote_status='U'
        why='no independently linked passage'
        if not raw.strip():
            how='missing_quote'
        if ref.get('identity') is False or ref.get('edge') is False:
            result,why='contradicted','independent identity or edge refutation'
        elif diff:
            how,why='version_difference','different or unresolved version'
        elif ref.get('identity') is True and ref.get('edge') is True:
            if passage and ref.get('version_verified') is True:
                quote_status='V'
                why='text matches; independent semantic review missing'
                if trusted and claim.strip() and review.get('status') in ('verified','contradicted','partially_supported','unsupported'):
                    result,why=review['status'],review.get('rationale') or 'independent adjudication'
            elif trusted and review.get('confirmed_false_quote') is True and raw and ref.get('version_verified') is True:
                quote_status,result,why='F','contradicted','independently refuted quotation'
        else:
            why='identity or edge not independently confirmed'
        roles=r.get('role') or []
        if isinstance(roles,str):
            roles=[roles]
        roles=sorted({v for v in roles if isinstance(v,str)}) if isinstance(roles,list) else []
        return dict(target=pair[0],citing=pair[1],evidence_id=eid,quote_id=qid,original_quote=raw,
                    claim_text=claim,match=how,quote_status=quote_status,verification_status=result,
                    rationale=why,roles=roles,reviewer=review.get('reviewer') if trusted else None,
                    reference_text=passage['text'] if passage else None,source_url=ref.get('source_url'),
                    document_hash=ref.get('document_hash'),location=passage.get('location') if passage else None,
                    submitted_version=version,reference_version=ref.get('version'),
                    reference_types=review.get('types') if trusted and quote_status=='V' else None,
                    substantive=review.get('substantive') if trusted and result=='verified' else None,
                    method='human_verified' if trusted and result!='unverifiable' else 'independent_text_or_metadata')
