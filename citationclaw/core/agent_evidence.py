"""Conservative internal evidence grades; these are not external academic standards."""
import copy,re
from pathlib import Path
from citationclaw.core.document_schema import parse_arxiv_id,normalize_doi,stable_id,PaperVersion
from citationclaw.core.fulltext_cache import rebind,fingerprint
from citationclaw.core.evidence_cache import analysis_version

SUBSTANTIVE={'方法采用','方法扩展','资源复用','评测协议','论据支撑'}
BACKGROUND={'背景综述','简要提及'}

def confirm_version(doc,identity,versions):
    raw=doc.observed_ids.get('arxiv') or ''
    # Some actual GROBID headers concatenate the category after a real arXiv ID.
    token=re.fullmatch(r'(?:arxiv:\s*)?(\d{4}\.\d{4,5}v[1-9]\d*)(?:\[[a-zA-Z.\-]+\])?',raw.strip(),re.I)
    aid,revision=parse_arxiv_id(token[1] if token else raw)
    expected=parse_arxiv_id(identity.arxiv_id)[0]
    expected_doi=normalize_doi(identity.doi) or ''
    if not expected and expected_doi.startswith('10.48550/arxiv.'):
        expected=parse_arxiv_id(expected_doi.split('10.48550/arxiv.',1)[1])[0]
    if revision and (not expected or expected==aid) and doc.identity_status=='matched':
        return {'verified':True,'rule':'observed_versioned_arxiv_header','arxiv_id':aid,'revision':revision,'observed_text':raw}
    for evidence in doc.identity_evidence:
        if evidence.get('version_status')=='fixed_revision' and evidence.get('observed_revision'):
            return {'verified':True,'rule':'validated_requested_revision','evidence':evidence}
    version=next((v for v in versions if v.version_id==doc.version_id),None)
    if version and version.version_type in {'published','accepted_manuscript'} and version.version_evidence and normalize_doi(doc.observed_ids.get('doi')):
        expected_dois=set(identity.external_ids.get('doi',[]))|{identity.doi}
        if normalize_doi(doc.observed_ids['doi']) in {normalize_doi(d) for d in expected_dois}:
            return {'verified':True,'rule':'declared_publication_version_with_document_doi','version_id':version.version_id,'evidence':version.version_evidence}
    return {'verified':False,'rule':'document_version_unconfirmed'}

def pin_observed_version(doc,identity,versions):
    proof=confirm_version(doc,identity,versions)
    if proof.get('arxiv_id') and proof['verified']:
        vid=stable_id('version',doc.canonical_paper_id,'observed_arxiv',proof['arxiv_id'],proof['revision'])
        version=PaperVersion(vid,doc.canonical_paper_id,'preprint','document_header',f"v{proof['revision']}",
            {'arxiv':proof['arxiv_id'],'arxiv_version':proof['revision']},[proof])
        if not any(v.version_id==vid for v in versions):versions.append(version)
        if doc.version_id!=vid:
            from types import SimpleNamespace
            c=SimpleNamespace(canonical_paper_id=doc.canonical_paper_id,version_id=vid,provider=doc.source_provider,source_type=doc.source_type,url=doc.source_url)
            status,evidence=doc.identity_status,copy.deepcopy(doc.identity_evidence)
            doc=rebind(doc.to_dict(),c,doc.parser_version,doc.retrieved_at)
            doc.identity_status,doc.identity_evidence=status,evidence
        doc.identity_evidence.append({'version_verification':proof})
    return doc,proof

def grade_items(items,doc,state,*,self_citation=False):
    accepted,rejected=[],[]
    for raw in items:
        item=copy.deepcopy(raw)
        eligible=(item.get('verification_status')=='verified' and doc.identity_status=='matched' and state.version_verified
            and item.get('attributable_to_target') is True
            and state.identity_status not in {'ambiguous','unresolved'} and bool(item.get('citation_marker')) and bool(item.get('matched_reference')))
        if item.get('evidence_scope')=='table' and item.get('purpose') in SUBSTANTIVE:
            eligible=False;item.update(verification_status='uncertain',exclusion_reason='table_cannot_establish_substantive_use')
        item['evidence_grade']='A' if eligible else 'D'
        item['grade_rule_version']='internal_evidence_v1'
        item['include_in_substantive_findings']=bool(eligible and item.get('purpose') in SUBSTANTIVE and not self_citation)
        item['include_in_positive_findings']=bool(item['include_in_substantive_findings'] and item.get('sentiment')=='正面' and raw.get('include_in_positive_findings') is not False)
        if not eligible:item.update(include_in_positive_findings=False,include_in_substantive_findings=False,exclusion_reason=item.get('exclusion_reason') or 'identity_or_version_or_quote_not_fully_verified')
        if item.get('verification_status')=='verified':accepted.append(item)
        else:rejected.append(item)
    return accepted,rejected

def relation_outcome(state):
    good=[e for e in state.accepted_evidence if e.get('evidence_grade')=='A']
    if not good:return None
    substantive=[e for e in good if e.get('purpose') in SUBSTANTIVE]
    positive=any(e.get('sentiment')=='正面' for e in substantive)
    negative=any(e.get('sentiment')=='负面' for e in good)
    if positive and negative:return 'ambiguous'
    if negative:return 'verified_negative'
    if positive:return 'verified_positive'
    if substantive:return 'verified_substantive_neutral'
    if all(e.get('purpose') in BACKGROUND for e in good):return 'verified_background_only'
    if any(e.get('purpose')=='实验比较' for e in good):return 'verified_comparison_only'
    return 'verified_other'

def agent_analysis_version(config,doc,contexts):
    core=Path(__file__).resolve().parent
    files=[core/'agent_evidence.py',core/'agent_runner.py',core/'investigation_tools.py']
    base=analysis_version(config,doc,reading_budget=config.reading_budget,tag=config.analysis_version_tag)
    return stable_id('agent_analysis',base,{p.name:fingerprint(p.read_text(encoding='utf-8')) for p in files},
        {'scope':contexts,'max_reading_level':config.agent_max_reading_level,'grade':'internal_evidence_v1'})
