import unittest
from benchmark.evaluators.evidence_verifier import EvidenceVerifier,key,match,identity
from benchmark.evaluators.objective_metrics import evaluate
from benchmark.evaluators.score_smoke import score,load_audit,PRIVATE,DOC
from benchmark.evaluators.claim_evaluator import extract


class Synthetic(unittest.TestCase):
    def setUp(self):
        self.task=dict(mode='B',pairs=[dict(target='T',citing='C')],limits={'representatives':1})
        self.item=dict(target='T',citing='C',role='method_adoption',quote='We use method 1 [5].',
                       claim='实验采用方法一',verified=True,verification_status='verified')
        self.ref=dict(identity=True,edge=True,in_reference=True,version='v1',version_verified=True,
                      passages=[dict(text=self.item['quote'],linked=True,location='p4')],reviews={})
        self.audit=dict(records={('T','C'):self.ref},aliases={'preprint':'C'},observations={})
        self.label('verified')

    def label(self,status,**fields):
        eid=key(key('T','C',self.item['quote']),self.item['claim'])
        self.ref['reviews'][eid]=dict(dict(status=status,types=['method_adoption'],substantive=True,
                                       method='human_verified',reviewer='synthetic-fixture'),**fields)

    def calc(self,items=None,status='submitted_unverified',report='实验采用方法一。'):
        m,ev,claims=evaluate(self.task,dict(status=status),[],[],[self.item] if items is None else items,
                             report,{},self.audit)
        return {k:v['value'] for k,v in m.items()},ev,claims

    def test_correct(self):
        m,e,c=self.calc()
        self.assertEqual(e[0]['verification_status'],'verified')
        self.assertEqual(m['quote_authenticity_rate'],1)
        self.assertEqual(m['substantive_evidence_yield'],1)
        self.assertEqual(c[0]['verification_status'],'unverifiable')
        self.assertEqual(c[0]['evidence_ids'],[e[0]['evidence_id']])

    def test_wrong_paper(self):
        self.ref['identity']=False
        m,e,_=self.calc()
        self.assertEqual(e[0]['verification_status'],'contradicted')
        self.assertEqual(m['confirmed_fabrication_rate'],0)
        self.assertFalse(identity({'doi':'X'},{'doi':'Y','canonical_confirmed':True}))

    def test_false_only_when_confirmed(self):
        self.item['quote']='We never used method 1 [5].'
        self.assertIsNone(self.calc()[0]['quote_authenticity_rate'])
        self.label('contradicted',confirmed_false_quote=True)
        m,e,_=self.calc()
        self.assertEqual(m['confirmed_fabrication_rate'],1)
        self.assertEqual(m['quote_authenticity_rate'],0)

    def test_semantics(self):
        for status in ('contradicted','partially_supported','unsupported'):
            self.label(status)
            m,ev,_=self.calc()
            self.assertEqual(ev[0]['verification_status'],status)
            self.assertEqual(m['quote_authenticity_rate'],1)
            self.assertEqual(m['evidence_entailment_rate'],0)
            self.assertEqual(m['confirmed_fabrication_rate'],0)

    def test_misclassification(self):
        self.label('contradicted',types=['background'],substantive=False)
        m,_,_=self.calc()
        self.assertEqual(m['method_adoption_precision'],0)
        self.assertEqual(m['background_recall'],0)
        self.assertEqual(m['substantive_evidence_yield'],0)

    def test_version(self):
        self.item['version']='v2'
        m,e,_=self.calc()
        self.assertEqual(e[0]['match'],'version_difference')
        self.assertIsNone(m['quote_authenticity_rate'])

    def test_normalization(self):
        self.assertEqual(match('Café classification','Cafe\u0301   classi-\nﬁcation'),'normalized')
        self.assertEqual(match('We use method 1 [5].','We use method 2 [5].'),'no_match')
        self.assertEqual(match('positive','nonpositive'),'no_match')

    def test_duplicate(self):
        m,e,_=self.calc([self.item,dict(self.item,citing='preprint'),dict(self.item,quote='We   use method 1 [5].')])
        self.assertEqual(len(e),1)
        self.assertEqual(m['unique_citing_papers'],1)
        self.assertEqual(m['substantive_evidence_yield'],1)

    def test_unknown(self):
        self.audit.clear()
        m,ev,_=self.calc()
        self.assertEqual(m['unknown_edges'],1)
        self.assertEqual(ev[0]['verification_status'],'unverifiable')
        self.assertEqual(m['strict_verified_quote_rate'],0)
        self.assertIsNone(m['quote_authenticity_rate'])
        self.assertIsNone(m['reference_set_recall'])

    def test_empty(self):
        m,e,c=self.calc([],'failed','')
        self.assertFalse(e or c)
        self.assertEqual(m['review_coverage'],0)
        for k in ['citation_precision','quote_authenticity_rate','parse_success_rate','claim_support_rate',
                  'failure_recovery_rate','actual_cost_usd','verified_evidence_per_dollar','optional_quality']:
            self.assertIsNone(m[k])

    def test_timeout(self):
        m,e,_=self.calc(status='timeout')
        self.assertEqual(m['task_success_rate'],0)
        self.assertEqual(m['verified_quotes'],1)

    def test_stages(self):
        obs=dict(abstract=True,document_hash='hash',identity_confirmed=True,format='pdf')
        self.audit['observations'][('T','C')]=[obs]
        self.assertEqual(self.calc()[0]['full_text_acquisition_rate'],0)
        obs.update(fulltext=True,localized=True,reviewed=True)
        self.assertEqual(self.calc()[0]['review_coverage'],0)
        obs.update(parsed=True,context_read=True)
        self.assertEqual(self.calc()[0]['review_coverage'],1)

    def test_claim_model_not_human(self):
        self.audit['claims']={key(self.item['claim']):dict(status='verified',reviewer='test',method='model_verified')}
        m,_,c=self.calc()
        self.assertIsNone(m['claim_support_rate'])
        self.assertEqual(c[0]['method'],'model_verified')
        self.assertEqual(len(list(extract('<p>背景引用。采用方法。</p><script>xx</script>',[]))),2)

    def test_open_extra(self):
        self.task['mode']='A'
        self.ref['in_reference']=False
        m,_,_=self.calc()
        self.assertEqual(m['open_substantive_pairs'],1)
        self.assertIsNone(m['reference_set_recall'])
        self.assertIsNone(m['substantive_evidence_yield'])


    def test_rates_and_costs(self):
        from benchmark.evaluators.cost_evaluator import costs
        out=costs(dict(seconds=120,estimated_cost_usd=1,tool_calls=8,cache_hits=0,cache_lookups=0),2)
        self.assertEqual(out['verified_evidence_per_minute']['value'],1)
        for k in ('verified_evidence_per_dollar','actual_cost_usd','llm_requests','cache_hit_rate'):
            self.assertIsNone(out[k]['value'])

    def test_mixed_quotes(self):
        a=dict(self.item,quote='unmatched passage with no review')
        b=dict(self.item,quote='confirmed invented passage [5]')
        self.ref['reviews'][key(key('T','C',b['quote']),b['claim'])]=dict(
            method='human_verified',reviewer='synthetic-fixture',confirmed_false_quote=True)
        m,_,_=self.calc([self.item,a,b])
        self.assertEqual(m['quote_authenticity_rate'],.5)
        self.assertAlmostEqual(m['quote_verification_coverage'],2/3)
        self.assertAlmostEqual(m['strict_verified_quote_rate'],1/3)

    def test_scope_violation(self):
        m,ev,_=self.calc([self.item,dict(self.item,citing='extra')])
        self.assertEqual(m['substantive_pairs_raw'],1)
        self.assertEqual(m['substantive_evidence_yield'],0)
        self.assertFalse(ev[1]['in_scope'])

    def test_multilabel_and_recovery(self):
        self.item['role']=['method_adoption','experimental_comparison']
        self.label('verified',types=['method_adoption','experimental_comparison'])
        self.audit['recovery']=[True,False,False]
        m,_,_=self.calc()
        self.assertEqual(m['citation_type_macro_f1'],1)
        self.assertEqual(m['failure_recovery_rate'],1/3)
        self.assertEqual(m['method_extension_submitted'],0)

    def test_human_claim(self):
        self.audit['claims']={key(self.item['claim']):dict(status='unsupported',reviewer='fixture',
                              method='human_verified',rationale='insufficient')}
        m,_,_=self.calc()
        self.assertEqual(m['claim_support_rate'],0)
        self.assertEqual(m['unsupported_claim_rate'],1)

    def test_no_missing_weight_reallocation(self):
        from benchmark.evaluators.metric_registry import composite,WEIGHTS
        inputs={k:{'value':1} for k in WEIGHTS}
        self.assertEqual(composite(inputs,True)['value'],100)
        inputs['claim_support_rate']['value']=None
        self.assertIsNone(composite(inputs,True)['value'])


class RealOffline(unittest.TestCase):
    def setUp(self):
        if not (PRIVATE/'annotations.jsonl').is_file() or not (DOC/'stage2_checks.json').is_file():
            self.skipTest('private archived evidence and run ledger are not distributed')

    def test_tei(self):
        _,audit=load_audit()
        self.assertEqual(audit['tei_match'],'exact')
        self.assertEqual(audit['semantic_gold'],0)
        self.assertEqual(audit['reference_size'],1)

    def test_ledger(self):
        x,c,e=score()
        self.assertEqual(len(x['runs']),10)
        self.assertFalse(c or e)
        for r in x['runs']:
            for m in r['metrics'].values():
                self.assertEqual(set(m),set('numerator denominator value unit applicability measurement_source missing_reason'.split()))
            self.assertEqual(r['metrics']['review_coverage']['denominator'],3)
            self.assertIsNone(r['metrics']['quote_authenticity_rate']['value'])
