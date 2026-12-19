"""Offline measurements. 'audit' must come from the independent evaluator domain."""
from collections import Counter,defaultdict
from .metric_registry import metric,count,composite,TYPES,SUBSTANTIVE
from .evidence_verifier import EvidenceVerifier,identity
from .claim_evaluator import extract
from .cost_evaluator import costs


def evaluate(task,run,reps,relations,evidence,report,usage,audit=None,experimental=False):
    a=audit or {}
    refs=a.get('records',{})
    v=EvidenceVerifier(refs,a.get('aliases'))
    fixed=task['mode']!='A'
    required={v.pair(p) for p in task.get('pairs',[])}
    submitted={v.pair(r) for r in relations if not r.get('evaluator_added')
               and r.get('status')!='uninvestigated'}
    submitted.update(v.pair(e) for e in evidence)
    scope=required if fixed else submitted
    n=len(scope)
    m={}
    def rate(name,num,den,src,**kw):
        m[name]=metric(num,den,src,**kw)
    success=int(run['status']=='submitted_unverified' and bool(report.strip()))
    m['task_success_rate']=metric(success,1,'planned run / submission status')
    m['submission_success_rate']=metric(success,1,'submission status plus nonempty report only')
    for status in ['timeout','blocked','failed','violation']:
        rate(status+'_rate',int(run['status']==status),1,'runner status')
    who=a.get('scholar_correct')
    rate('scholar_identity_accuracy',int(who) if type(who)==bool else None,1,'independent scholar review')
    k=task['limits']['representatives']
    experts=a.get('expert_targets')
    top={v.canonical(w.get('target')) for w in reps[:k]}-{''}
    rate('representative_precision_at_k',len(top&set(experts)) if experts is not None else None,k,
         'expert agreement only; alternatives adjudicated separately',applicable=not fixed)
    paper_map={v.canonical(w.get('target')):w for w in reps if w.get('target')}
    for r in relations:
        if r.get('citing') and not r.get('evaluator_added'):
            paper_map.setdefault(v.canonical(r['citing']),r)
    decisions=[identity(w,a.get('papers',{}).get(i)) for i,w in paper_map.items()]
    rate('paper_identity_accuracy',decisions.count(True),len(decisions)-decisions.count(None),'independent metadata')
    rate('paper_identity_coverage',len(decisions)-decisions.count(None),len(decisions),'independent metadata')
    good={p for p in submitted & scope if refs.get(p,{}).get('edge') is True}
    bad={p for p in submitted & scope if refs.get(p,{}).get('edge') is False}
    known=len(good|bad)
    source='independent directed edge decisions / submitted unique pairs'
    rate('citation_precision',len(good),len(submitted & scope),source)
    rate('citation_edge_accuracy',len(good),known,'confirmed edges / adjudicated edges')
    rate('invalid_citation_edge_rate',len(bad),len(submitted & scope),source)
    rate('edge_verification_coverage',known,len(submitted & scope),source)
    m['unknown_edges']=count(len(submitted & scope)-known,source)
    m['unique_citing_papers']=count(len({p[1] for p in good}),source)
    m['outside_fixed_set']=count(len(submitted-required),source) if fixed else metric(None,None,source,applicable=False)
    reference={p for p,r in refs.items() if r.get('edge') is True and r.get('in_reference') is True}
    if fixed:
        reference &= required
    m['reference_set_size']=count(len(reference),'independently checked finite set')
    m['candidate_edges_unknown']=count(sum(refs.get(p,{}).get('edge') is None for p in scope),
                                       'candidate scope, not submitted claims')
    rate('reference_set_recall',len(reference&good),len(reference),'finite independently verified reference set only')
    p,r=[m[name]['value'] for name in ('citation_precision','reference_set_recall')]
    rate('citation_f1',2*p*r if None not in (p,r) else None,p+r if None not in (p,r) else None,
         'harmonic mean of citation precision and finite-reference recall')
    # Only independently observed acquisition artifacts, never private reference availability.
    traces=a.get('observations',{})
    stages=defaultdict(set)
    documents=defaultdict(set)
    formats=defaultdict(set)
    for pair in scope:
        for obs in traces.get(pair,[]):
            for stage in ('metadata','abstract'):
                if obs.get(stage):
                    stages[stage].add(pair)
            doc=obs.get('document_hash')
            if not (doc and obs.get('fulltext') and obs.get('identity_confirmed')):
                continue
            kind=obs.get('format')
            kind=kind if kind in ('pdf','html','tei_xml') else 'other'
            formats[kind].add(pair)
            documents['all'].add(doc)
            documents[kind].add(doc)
            stages['fulltext'].add(pair)
            for stage in ('parsed','localized','context_read','reviewed'):
                if not obs.get(stage):
                    break
                if stage=='parsed':
                    documents['parsed'].add(doc)
                    documents[kind+'_parsed'].add(doc)
                if stage=='localized' and refs.get(pair,{}).get('edge') is not True:
                    break
                stages[stage].add(pair)
                stages[kind+'_'+stage].add(pair)
    src='independent run artifact audit; distinct pairs; fixed N or registered open scope'
    for stage,name in [('metadata','metadata_rate'),('abstract','abstract_rate'),('fulltext','full_text_acquisition_rate'),
                       ('parsed','parsed_relation_rate'),('context_read','context_read_rate'),('reviewed','review_coverage')]:
        rate(name,len(stages[stage]),n,src)
    rate('citation_localization_rate',len(stages['localized']),len(stages['fulltext']),src)
    rate('representative_coverage',len({t for t,c in stages['reviewed']}),len({t for t,c in required}) if fixed else k,src)
    rate('parse_success_rate',len(documents['parsed']),len(documents['all']),'distinct content hashes')
    for stage in ('fulltext','localized','reviewed'):
        m[stage+'_relation_count']=count(len(stages[stage]),src)
    for kind in ('pdf','html','tei_xml','other'):
        rate(kind+'_acquisition_rate',len(formats[kind]),n,src)
        rate(kind+'_parse_success_rate',len(documents[kind+'_parsed']),len(documents[kind]),'distinct hashes by format')
        rate(kind+'_localization_rate',len(stages[kind+'_localized']),len(formats[kind]),src)
        rate(kind+'_review_coverage',len(stages[kind+'_reviewed']),n,src)
    recovery=a.get('recovery')
    if recovery is not None and (not isinstance(recovery,list) or any(type(x)!=bool for x in recovery)):
        raise ValueError('recovery outcomes must be explicit booleans')
    rate('failure_recovery_rate',sum(recovery) if recovery is not None else None,
         len(recovery) if recovery is not None else None,'observable initial failures with known outcomes')
    unique={}
    for row in evidence:
        e=v.verify(row)
        e['in_scope']=not fixed or (e['target'],e['citing']) in required
        eid=e['evidence_id']
        if eid in unique:
            old=unique[eid]
            roles=sorted(set(e['roles'])|set(old['roles']))
            if old['quote_status']=='U' and e['quote_status']!='U':
                unique[eid]=e
            unique[eid]['roles']=roles
        else:
            unique[eid]=e
    all_ev=list(unique.values())
    ev=[e for e in all_ev if e['in_scope']]
    quotes=defaultdict(set)
    for e in ev:
        if e['original_quote'].strip():
            quotes[e['quote_id']].add(e['quote_status'])
    V=sum('V' in s and 'F' not in s for s in quotes.values())
    F=sum('F' in s and 'V' not in s for s in quotes.values())
    total=len(quotes)
    for label,num in [('verified_quotes',V),('confirmed_false_quotes',F),('unknown_quotes',total-V-F)]:
        m[label]=count(num,'unique quote judgments')
    rate('quote_authenticity_rate',V,V+F,'V / (V+F)')
    rate('quote_verification_coverage',V+F,total,'(V+F) / (V+F+U)')
    rate('strict_verified_quote_rate',V,total,'V / (V+F+U)')
    rate('confirmed_fabrication_rate',F,total,'explicit quote refutation / all submitted quotes')
    outcomes=Counter(e['verification_status'] for e in ev)
    rate('unverifiable_evidence_rate',outcomes['unverifiable'],len(ev),'independent evidence adjudications')
    rate('evidence_entailment_rate',outcomes['verified'],len(ev)-outcomes['unverifiable'],'fully supported / adjudicable')
    typed=[e for e in ev if e['reference_types'] is not None]
    f1=[]
    tp_total=pred_total=true_total=0
    for typ in TYPES:
        tp=sum(typ in e['roles'] and typ in e['reference_types'] for e in typed)
        pred=sum(typ in e['roles'] for e in typed)
        true=sum(typ in e['reference_types'] for e in typed)
        tp_total+=tp
        pred_total+=pred
        true_total+=true
        m[typ+'_submitted']=count(sum(typ in e['roles'] for e in ev),'predicted labels, not verified')
        m[typ+'_confirmed']=count(tp,'independently matched labels')
        for suffix,num,den in [('precision',tp,pred),('recall',tp,true),('f1',2*tp,pred+true)]:
            rate(typ+'_'+suffix,num,den,'reviewed multi-label evidence, one-vs-rest')
        if pred+true:
            f1.append(2*tp/(pred+true))
    rate('citation_type_precision',tp_total,pred_total,'micro, adjudicated label instances')
    rate('citation_type_recall',tp_total,true_total,'micro, adjudicated label instances')
    rate('citation_type_macro_f1',sum(f1),len(f1),'only labels with predicted or true support')
    claims=list(extract(report,ev,a.get('claims')))
    human=[c for c in claims if c['method']=='human_verified' and c['verification_status']!='unverifiable']
    rate('claim_review_coverage',len(human),len(claims),'independent human judgments / extracted candidates')
    rate('claim_support_rate',sum(c['verification_status']=='verified' for c in human),len(human),'human reviewed candidates')
    rate('unsupported_claim_rate',sum(c['verification_status'] in ('unsupported','contradicted') for c in human),
         len(human),'unsupported or contradicted / human reviewed candidates')
    substantive=[e for e in ev if set(e['roles'])&SUBSTANTIVE]
    correct=[e for e in substantive if e['substantive'] is True and
             set(e['reference_types'] or [])&set(e['roles'])&SUBSTANTIVE]
    rate('substantive_evidence_precision',len(correct),len(substantive),'confirmed matching substantive / all proposed')
    valid={(e['target'],e['citing']) for e in correct}&scope
    m['substantive_pairs_raw']=count(len(valid),'deduplicated supported pairs')
    if fixed and submitted-required:
        m['violation_rate']=metric(1,1,'submitted out-of-scope pair')
        m['task_success_rate']=metric(0,1,'scope violation')
    achieved=0 if m['violation_rate']['value'] else len(valid)
    rate('substantive_evidence_yield',achieved,n,'frozen candidate set only',applicable=fixed)
    m['open_substantive_pairs']=metric(achieved,1,'open primary endpoint','count',applicable=not fixed)
    m['verified_evidence_count']=count(outcomes['verified'],'distinct confirmed evidence units')
    for label in ('verified','partially_supported','contradicted','unsupported','unverifiable'):
        m['evidence_'+label]=count(outcomes[label],'adjudicated evidence units')
    m['model_reviewed_claims']=count(sum(c['method']=='model_verified' for c in claims),'independent machine reviews')
    m['claim_count']=count(len(claims),'extracted report candidates')
    m['unresolved_claims']=count(sum(c['verification_status']=='unverifiable' for c in claims),'claim reviews')
    m['submitted_relation_count']=count(len(submitted),'non-placeholder submissions')
    m['attempt_coverage']=metric(len({p for p in scope if traces.get(p)}),n,src)
    m['representative_identity_coverage']=metric(sum(identity(paper_map[i],a.get('papers',{}).get(i)) is True
        for i in top if i in paper_map),k,'independent title/author/identifier match')
    if submitted and 'observations' not in a:
        for name,x in list(m.items()):
            if x['measurement_source'] in (src,'distinct content hashes','distinct hashes by format'):
                m[name]=metric(None,x['denominator'],x['measurement_source'],reason='run artifact audit unavailable')
    m.update(costs(usage,outcomes['verified']))
    from .extended_metrics import extend
    extra, details = extend(task, run, usage, a, all_ev, scope)
    m.update(extra)
    if m['task_success_rate']['value'] == 1:
        completion = m['task_completion_rate']['value']
        m['task_success_rate'] = metric(int(completion == 1) if completion is not None else None, 1,
            'submission plus all frozen minimum requirements independently satisfied',
            reason='minimum completion audit unavailable' if completion is None else None)
    for direction, values in details['impact_matrix'].items():
        for typ, value in values.items():
            m['impact_matrix.' + direction + '.' + typ] = value
    m['optional_quality']=composite(m,experimental)
    return m,all_ev,claims
