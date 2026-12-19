"""Synthetic unit fixtures only. No network calls or published benchmark scores."""
import csv
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from benchmark.evaluators.extended_metrics import extend, overall_score
from benchmark.evaluators.metric_registry import WEIGHTS, metric
from benchmark.evaluators.cost_evaluator import costs
from benchmark.evaluators.judge_aggregation import aggregate_cases
from benchmark.evaluators.single_report import assess_single, summarize
from benchmark.evaluators.llm_judge import DIMS, validate, call
from benchmark.evaluators.human_calibration import compare_csv
from benchmark.evaluators.run_statistics import summarize_runs
from benchmark.evaluators.metric_suite import combine_results, CATALOG


def point(level=3):
    return dict(dimension_scores={k:dict(score=level,reason='Supported by paragraph P1',refs=['P1']) for k in DIMS},
        supporting_evidence_ids=['E1'],major_strengths=[],major_errors=[],unsupported_claims=[],
        uncertainty='Independent review required',evaluation_rationale='Synthetic contract fixture')


def diagnostics():
    return {k:dict(label=label, reason='Independent controlled passage',refs=['E1']) for k,label in
            [('wrong_citation',True),('fabrication',False),('background_vs_substantive','background')]}


class Extended(unittest.TestCase):
    def setUp(self):
        self.task=dict(research_directions=['ASR','TTS','Dialogue'], limits={'wall_seconds':60})
        self.ev=dict(target='T',citing='C',in_scope=True,verification_status='verified',
            quote_status='V',method='human_verified',substantive=True,
            roles=['method_adoption'],reference_types=['method_adoption'])
        self.scope={('T','C')}
        self.audit=dict(direction_labels=[dict(target='T',citing='C',directions=['ASR'])])

    def calc(self,**kw):
        args=dict(task=self.task,run={'status':'submitted_unverified'},usage={'seconds':30},
                  audit=self.audit,evidence=[self.ev],scope=self.scope)
        args.update(kw)
        return extend(**args)

    def test_direction_and_matrix(self):
        m,d=self.calc()
        self.assertEqual(m['research_direction_coverage']['value'],1/3)
        self.assertEqual(d['impact_matrix']['ASR']['method_adoption']['value'],1)
        self.assertEqual(d['impact_matrix']['TTS']['method_adoption']['value'],0)

    def test_missing_directions(self):
        self.assertIsNone(self.calc(audit={})[0]['research_direction_coverage']['value'])
        self.task.pop('research_directions')
        self.assertIsNone(self.calc()[0]['research_direction_coverage']['value'])

    def test_missing_direction_pair_not_zero(self):
        self.audit['direction_labels']=[]
        self.assertIsNone(self.calc()[0]['research_direction_coverage']['value'])

    def test_alias_direction(self):
        self.audit['aliases']={'pre':'C'}
        self.audit['direction_labels'][0]['citing']='pre'
        self.assertEqual(self.calc()[0]['research_direction_coverage']['value'],1/3)

    def test_invalid_direction(self):
        self.task['research_directions']=['ASR','ASR']
        with self.assertRaises(ValueError): self.calc()
        self.task['research_directions']=['TTS']
        with self.assertRaises(ValueError): self.calc()

    def test_verified_pair_count_deduplicates(self):
        self.assertEqual(self.calc(evidence=[self.ev,self.ev])[0]['verified_method_adoption_count']['value'],1)

    def test_unverified_not_counted(self):
        for field,value in [('quote_status','U'),('verification_status','unsupported'),
                            ('method','model_verified'),('in_scope',False)]:
            row=dict(self.ev,**{field:value})
            self.assertEqual(self.calc(evidence=[row])[0]['verified_method_adoption_count']['value'],0)

    def test_wrong_role_not_counted(self):
        row=dict(self.ev,reference_types=['background'])
        self.assertEqual(self.calc(evidence=[row])[0]['verified_method_adoption_count']['value'],0)

    def test_abstention(self):
        self.audit['abstentions']=[dict(id='a',method='human_verified',reviewer='human-fixture',
            should_abstain=True,did_abstain=True),dict(id='b',method='human_verified',reviewer='human-fixture',
            should_abstain=True,did_abstain=False),dict(id='c',method='human_verified',reviewer='human-fixture',
            should_abstain=False,did_abstain=False)]
        self.assertEqual(self.calc()[0]['appropriate_abstention_rate']['value'],.5)

    def test_abstention_missing_and_no_positive(self):
        self.assertIsNone(self.calc()[0]['appropriate_abstention_rate']['value'])
        self.audit['abstentions']=[]
        self.assertIsNone(self.calc()[0]['appropriate_abstention_rate']['value'])

    def test_machine_abstention_rejected(self):
        self.audit['abstentions']=[dict(id='a',method='model_verified',reviewer='fixture',
            should_abstain=True,did_abstain=True)]
        with self.assertRaises(ValueError): self.calc()

    def test_budget(self):
        self.assertEqual(self.calc()[0]['budget_compliance']['value'],1)
        self.assertEqual(self.calc(usage={'seconds':61})[0]['budget_compliance']['value'],0)
        self.assertIsNone(self.calc(usage={})[0]['budget_compliance']['value'])
        self.assertEqual(self.calc(run={'status':'timeout'},usage={})[0]['budget_compliance']['value'],0)

    def test_budget_all_caps(self):
        self.task['limits']['tokens']=100
        self.assertIsNone(self.calc()[0]['budget_compliance']['value'])
        self.assertEqual(self.calc(usage={'seconds':30,'tokens':101})[0]['budget_compliance']['value'],0)

    def test_invalid_budget(self):
        self.task['limits']['tokens']=float('nan')
        with self.assertRaises(ValueError): self.calc()

    def test_reference_recall_retains_omitted_pair(self):
        self.audit['impact_labels']=[dict(target='T',citing=c,labels=['method_adoption'],
            method='human_verified',reviewer='fixture') for c in ['C','D']]
        m,_=self.calc(scope={('T','C'),('T','D')})
        self.assertEqual(m['relation_method_adoption_recall']['value'],.5)
        self.assertEqual(m['relation_method_adoption_precision']['value'],1)

    def test_incomplete_reference_not_misleading_recall(self):
        self.audit['impact_labels']=[]
        m,_=self.calc()
        self.assertEqual(m['impact_label_coverage']['value'],0)
        self.assertIsNone(m['relation_method_adoption_recall']['value'])

    def test_model_reference_rejected(self):
        self.audit['impact_labels']=[dict(target='T',citing='C',labels=['method_adoption'],
            method='model_verified',reviewer='fixture')]
        with self.assertRaises(ValueError): self.calc()


class CompositeAndCosts(unittest.TestCase):
    def test_combine_provenance(self):
        objective=dict(inputs={'normalized\\report.md':'report-hash'},task_sha256='task-hash',
                       metrics={k:{'value':1} for k in WEIGHTS})
        judge=dict(source_report_sha256='report-hash',task_sha256='task-hash',
                   pointwise={'total_score':{'mean':100}})
        self.assertEqual(combine_results(objective,judge,True)['overall_score']['value'],100)
        for field in ('source_report_sha256','task_sha256'):
            with self.assertRaises(ValueError): combine_results(objective,dict(judge,**{field:'wrong'}),True)

    def test_catalog_objective_endpoints_exist(self):
        from benchmark.evaluators.objective_metrics import evaluate
        m,_,_=evaluate(dict(mode='B',pairs=[{'target':'T','citing':'C'}],limits={'representatives':1}),
                       {'status':'failed'},[],[],[],'',{}, {})
        for group in ('retrieval','fulltext','evidence','impact','efficiency','robustness'):
            self.assertTrue(set(CATALOG[group]) <= m.keys(), (group,set(CATALOG[group])-m.keys()))
        json.dumps(m,allow_nan=False)

    def test_completion_distinct_from_submission(self):
        from benchmark.evaluators.objective_metrics import evaluate
        task=dict(mode='B',pairs=[{'target':'T','citing':'C'}],limits={'representatives':1},
                  completion_requirements=['report','coverage'])
        def calc(checks):
            return evaluate(task,{'status':'submitted_unverified'},[],[],[],'A report',{},
                            {'completion_checks':checks})[0]
        self.assertEqual(calc([])['submission_success_rate']['value'],1)
        self.assertIsNone(calc([])['task_success_rate']['value'])
        checks=[dict(id=k,passed=True,method='human_verified',reviewer='fixture') for k in ('report','coverage')]
        self.assertEqual(calc(checks)['task_success_rate']['value'],1)
        checks[1]['passed']=False
        self.assertEqual(calc(checks)['task_success_rate']['value'],0)
        self.assertEqual(calc(checks)['task_completion_rate']['value'],.5)

    def test_optional_composite(self):
        m={k:{'value':.8} for k in WEIGHTS}
        self.assertIsNone(overall_score(m,100)['value'])
        self.assertEqual(overall_score(m,100,True)['value'],88)
        m['claim_support_rate']['value']=None
        self.assertIsNone(overall_score(m,100,True)['value'])

    def test_invalid_score(self):
        for v in (-1,101,float('nan'),float('inf'),True):
            with self.assertRaises(ValueError): overall_score({k:{'value':1} for k in WEIGHTS},v,True)

    def test_resource_measurements(self):
        m=costs(dict(seconds=120,actual_cost_usd=2,input_tokens=10,output_tokens=20,
                     tokens=30,cache_hits=1,cache_lookups=4),4)
        self.assertEqual(m['verified_evidence_per_minute']['value'],2)
        self.assertEqual(m['verified_evidence_per_dollar']['value'],2)
        self.assertEqual(m['cache_hit_rate']['value'],.25)

    def test_nonfinite_resource_unavailable(self):
        m=costs(dict(seconds=float('nan'),tokens=True,actual_cost_usd=float('inf')),2)
        for k in ('wall_time_seconds','total_tokens','actual_cost_usd','verified_evidence_per_minute'):
            self.assertIsNone(m[k]['value'])

    def test_invalid_cache(self):
        with self.assertRaises(ValueError): costs(dict(cache_hits=2,cache_lookups=1),0)

    def test_zero_time_not_unknown(self):
        m=costs({'seconds':0},1)
        self.assertEqual(m['wall_time_seconds']['value'],0)
        self.assertEqual(m['verified_evidence_per_minute']['missing_reason'],'zero denominator')

    def test_metric_rejects_invalid_even_zero_denominator(self):
        for v in (-1,float('nan'),float('inf'),'1'):
            with self.assertRaises(ValueError): metric(v,0,'fixture')


class DiagnosticsAndSingle(unittest.TestCase):
    def test_single_cli_failed_provider_preserved_without_network(self):
        from benchmark.evaluators.single_report import main
        from benchmark.evaluators.judge_providers import ProviderError
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'report.md').write_text('Report [E1]',encoding='utf8')
            (root/'common.json').write_text(json.dumps(dict(task={'mode':'B'},original_public_task='Review task',
                evidence=[{'id':'E1'}],checks=[],reference_labels=[])),encoding='utf8')
            (root/'providers.json').write_text(json.dumps({'judges':[{'judge_id':'fixture'}]}))
            argv=['single_report','--report',str(root/'report.md'),'--common',str(root/'common.json'),
                  '--providers',str(root/'providers.json'),'--output',str(root/'out')]
            with patch('benchmark.evaluators.single_report.PRIVATE',root),patch('sys.argv',argv),\
                 patch('benchmark.evaluators.judge_providers.OpenAICompatibleJudge',side_effect=ProviderError()):
                main()
            result=json.loads((root/'out/pointwise_results.json').read_bytes())
            self.assertEqual(result['valid_pointwise_coverage']['value'],0)
            self.assertTrue(result['source_report_sha256'])
            self.assertTrue((root/'out/frozen/evaluators/single_report.py').exists())
            # The real calibration CLI consumes the generated blank single form.
            # Empty human rows must remain uncalibrated, including failed judges.
            from benchmark.evaluators.human_calibration import main as calibrate_main
            args=['human_calibration','--ratings',str(root/'out/human_ratings.csv'),
                  '--packet',str(root/'out/input.json'),'--single-results',str(root/'out/pointwise_results.json'),
                  '--output',str(root/'out/calibration.json')]
            with patch('sys.argv',args):
                calibrate_main()
            calibration=json.loads((root/'out/calibration.json').read_bytes())
            self.assertEqual(calibration['fixture']['status'],'uncalibrated')

    def test_diagnostics_schema(self):
        p=point(); p['assessment_labels']=diagnostics()
        self.assertTrue(validate(json.dumps(p),'pointwise',{'P1','E1'},{'E1'})['assessment_labels']['wrong_citation']['label'])

    def test_diagnostics_unsupported_and_bad_label(self):
        for label,refs in [(1,['E1']),(True,[]),(True,['made-up'])]:
            p=point(); p['assessment_labels']=diagnostics()
            p['assessment_labels']['wrong_citation'].update(label=label,refs=refs)
            with self.assertRaises(ValueError): validate(json.dumps(p),'pointwise',{'P1','E1'},{'E1'})

    def test_diagnostic_unknown_permitted(self):
        p=point(); p['assessment_labels']=diagnostics()
        p['assessment_labels']['wrong_citation'].update(label=None,refs=[])
        validate(json.dumps(p),'pointwise',{'P1','E1'},{'E1'})

    def test_single_no_opponent_or_pairwise(self):
        class Fake:
            judge_id='synthetic'; family='Fixture'; info={}
            def complete(self,system,user,context,limit):
                p=point(); p['assessment_labels']=diagnostics()
                return json.dumps(p),dict(limit_reached=False)
        with tempfile.TemporaryDirectory() as d:
            result=assess_single([Fake()],'dev',dict(task={'mode':'B'},evidence=[{'id':'E1'}]),
                'A report paragraph [E1]',Path(d))
            rows=[json.loads(l) for l in (Path(d)/'judge_raw_results.jsonl').read_text().splitlines()]
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['kind'],'pointwise')
            self.assertTrue(rows[0]['prompt_version'].endswith('+diagnostics-v1'))
            self.assertEqual(result['pointwise']['total_score']['mean'],60)

    def test_single_failure_slots_not_removed(self):
        self.assertEqual(summarize({'a':None},['a'])['valid_pointwise_coverage']['value'],0)
        with self.assertRaises(ValueError): summarize({},['a'])

    def test_single_family_sensitivity(self):
        p=point();p.update(total_score=60,rubric_version='fixture')
        out=summarize({'one':p,'two':None},['one','two'],{'one':'FamilyA','two':'FamilyB'},['FamilyA'])
        self.assertTrue(out['family_information_complete'])
        alt=out['excluding_known_participant_families']
        self.assertIsNone(alt['pointwise']['total_score']['mean'])
        self.assertEqual(alt['valid_pointwise_coverage']['value'],0)

    def test_explicit_diagnostics_required_on_opt_in(self):
        class Fake:
            judge_id='synthetic';info={}
            def complete(self,*args): return json.dumps(point()),dict(limit_reached=False)
        with tempfile.TemporaryDirectory() as d:
            result=call(Fake(),'pointwise',dict(task={'mode':'B'},evidence=[{'id':'E1'}]),
                {'R':[{'id':'P1','text':'data'}]},Path(d)/'raw','dev/R',diagnostics=True)
            self.assertIsNone(result)

    def test_calibration_diagnostic_labels_connected(self):
        p=point();p.update(total_score=60,assessment_labels=diagnostics())
        packet=dict(case='dev',common={'evidence':[{'id':'E1'}]},docs={'X':[{'id':'P1'}],'Y':[]})
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'ratings.csv'
            fields=['split','case','anonymous_report_id','reviewer',*DIMS,'refs','rationale',
                    'pair_winner_X_Y_tie_insufficient','wrong_citation','fabrication','background_vs_substantive']
            with path.open('w',newline='',encoding='utf8') as f:
                writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
                writer.writerow(dict(split='dev',case='dev',anonymous_report_id='X',reviewer='synthetic-human',
                    **{k:3 for k in DIMS},refs='E1',rationale='Synthetic fixture only',
                    pair_winner_X_Y_tie_insufficient='X',wrong_citation='true',fabrication='false',
                    background_vs_substantive='background'))
            out=compare_csv(path,[dict(judge_id='j',points={'X':p},outcome='X')],packet)['j']
            self.assertEqual(out['mae'],0)
            self.assertEqual(out['wrong_citation_recall']['value'],1)
            self.assertEqual(out['background_vs_substantive_agreement']['value'],1)


class RepeatedAndAgreement(unittest.TestCase):
    def test_incomplete_rounds_cannot_count_as_valid(self):
        from benchmark.evaluators.judge_aggregation import rates
        v=self.vote('c','j','incomplete');v['rounds']=[]
        result=rates([v])
        self.assertIsNone(result['position_consistency']['value'])
        self.assertEqual(result['valid_judgment_coverage']['value'],0)
    def vote(self,case,judge,outcome):
        return dict(case=case,judge_id=judge,family='Fixture',rubric_version='fixture-v1',
            outcome=outcome,rounds=[{'winner':'A'},{'winner':'B'}],points={})

    def test_alpha_multicase(self):
        votes=[self.vote(c,j,w) for c,w in [('c1','X'),('c2','Y')] for j in ('a','b','c')]
        result=aggregate_cases(votes,[],{c:{'X':'global1','Y':'global2'} for c in ('c1','c2')})
        self.assertEqual(result['reliability']['nominal_krippendorff_alpha']['value'],1)

    def test_global_win_rate_corrects_random_identity(self):
        votes=[self.vote('c1','a','X'),self.vote('c2','a','Y')]
        result=aggregate_cases(votes,[],{'c1':{'X':'one','Y':'two'},'c2':{'X':'two','Y':'one'}})
        self.assertEqual(result['rates']['win_rate']['one']['value'],1)
        self.assertEqual(result['rates']['win_rate']['two']['value'],0)

    def test_identity_required(self):
        with self.assertRaises(ValueError): aggregate_cases([self.vote('c','a','X')],[],{})

    def test_versions_cannot_mix(self):
        votes=[self.vote(c,'a','X') for c in ('c1','c2')];votes[1]['rubric_version']='other'
        with self.assertRaises(ValueError):
            aggregate_cases(votes,[],{c:{'X':'one','Y':'two'} for c in ('c1','c2')})

    def row(self,id,value,status='submitted_unverified',cache='cold'):
        return dict(run_id=id,group=dict(task_id='t',mode='B',system='s',cache=cache,
            protocol_version='p',metric_version='m'),status=status,metrics={'x':{'value':value}})

    def test_repeated_variance_failed_and_missing(self):
        result=summarize_runs([self.row('a',1),self.row('b',3,'timeout'),self.row('c',None,'failed')],
                              ['a','b','c','d'])
        m=result['groups'][0]['metrics']['x']
        self.assertEqual(m['sample_variance'],2)
        self.assertEqual(m['missing'],1)
        self.assertEqual(result['missing_run_ids'],['d'])
        self.assertEqual(result['groups'][0]['statuses']['timeout'],1)

    def test_caches_never_pooled(self):
        result=summarize_runs([self.row('a',1),self.row('b',2,cache='warm')],['a','b'])
        self.assertEqual(len(result['groups']),2)

    def test_unplanned_or_duplicate_run_rejected(self):
        for rows in [[self.row('a',1)]*2,[self.row('z',1)]]:
            with self.assertRaises(ValueError): summarize_runs(rows,['a'])


if __name__ == '__main__': unittest.main()
