"""Anonymous paired submission intake. All paths below belong to the evaluator."""
import hashlib,json,random
from pathlib import Path
from .llm_judge import assess,check,append,ROOT,RUBRIC,POLICY,sha
from .judge_aggregation import aggregate
from .human_calibration import calibration
from .report_normalizer import ReportNormalizer,IDENTITY,LOCAL,SECRET
from .score_smoke import PRIVATE,RUNS,read,digest,rows

DEST=PRIVATE/'stage4'


def intake(case,submissions,providers,independent,out,families):
    check(len(submissions)==2,'pair')
    first,second=submissions
    check(first['agent']!=second['agent'],'same agent')
    for k in ['task_id','mode','repeat','dataset_hash','protocol_hash','prompt_hash','cache','limits','backend']:
        check(first[k]==second[k],'unmatched '+k)
    check(first['task']==second['task'],'different task')
    check(len({j.judge_id for j in providers})==len(providers),'duplicate judge')
    seed=POLICY['seed']+int(sha(case)[:8],16)
    labels=['X','Y']
    random.Random(seed).shuffle(labels)
    assignment=dict(zip(labels,submissions))
    append(out/'mapping.jsonl',dict(case=case,mapping={k:v['agent'] for k,v in assignment.items()}))
    missing=[k for k,v in assignment.items() if not v['report'].strip()]
    if missing:
        for label in ('X','Y','round1','round2'):
            append(out/'judge_raw_results.jsonl',dict(case=case,slot=label,missing=missing,
                   status='not_called',reason='incomplete report pair',raw=None))
        return dict(case=case,status='missing_report',missing=missing,
                    outcome='insufficient_evidence',calls=0,score=None)
    check(bool(providers),'no judge configured')
    normalizer=ReportNormalizer()
    docs={k:normalizer.normalize(v['report'],POLICY['chunk_chars']) for k,v in assignment.items()}
    common=dict(task=first['task'],evidence=independent['evidence'],
                checks=independent.get('checks',[]),reference_labels=independent.get('reference_labels',[]))
    shared=json.dumps(common,ensure_ascii=False)
    check(not (IDENTITY.search(shared) or SECRET.search(shared) or LOCAL.search(shared)),'identity in context')
    ballots=[]
    for j in providers:
        ballots.append(assess(j,case,common,docs,out,seed+int(sha(j.judge_id)[:8],16)))
    return dict(case=case,status='processed',aggregate=aggregate(ballots,families))


def stage2(out):
    metrics=read(PRIVATE/'stage3/objective_metrics.json')
    check(digest(PRIVATE/'stage3/objective_metrics.json')==
          read(PRIVATE/'stage3/evaluation_manifest.json')['outputs']['objective_metrics.json'],'metrics drift')
    records=metrics['runs']
    results=[]
    mapping=[]
    for uid in sorted({r['run_id'] for r in records}):
        pair=[]
        for record in records:
            if record['run_id']!=uid:
                continue
            d=RUNS/uid/str(record['repeat'])/record['agent']
            m=read(d/'normalized/run_manifest.json')
            check(digest(d/'workspace/task.md')==m['prompt_hash'],'prompt drift')
            report=d/'normalized/report.md'
            if report.exists():
                check(digest(report)==record['normalized_hashes']['report.md'],'report drift')
            pair.append(dict(m,task=read(d/'workspace/public.json'),
                        report=report.read_text(encoding='utf8') if report.exists() else ''))
        case='smoke-'+str(len(results)+1)
        mapping.append(dict(case=case,run_id=uid))
        # The sealed Stage 2 ledger contains no reports. Never use other reports in their place.
        results.append(intake(case,pair,[],{},out,[]))
    (out/'case_lookup.json').write_text(json.dumps(mapping,indent=2),encoding='utf8')
    return dict(cases=results,planned=len(results),callable=0,actual_model_calls=0,
                valid_judgment_coverage={'numerator':0,'denominator':len(results),'value':0},
                win_rate=None,tie_rate=None,position_bias=None,position_consistency=None,
                conclusion='insufficient_evidence')


def finalize(tags):
    out=DEST/'summary'
    out.mkdir(exist_ok=False,parents=True)
    official=stage2(out)
    experiments=[]
    partial=DEST/'dev01'/'judge_raw_results.jsonl'
    if partial.exists() and not (partial.parent/'votes.json').exists():
        for rec in rows(partial):
            append(out/'judge_raw_results.jsonl',dict(rec,experiment='dev01',data_kind='constructed_dev_real_tei'))
        experiments.append(dict(tag='dev01',status='interrupted_after_first_invalid_response',
            real_model_calls=len(rows(partial)),outcome='incomplete',family='Qwen',
            reason='CPU offload; interrupt after 305s; no vote; see raw logs'))
    for tag in tags:
        d=DEST/tag
        vote=read(d/'votes.json')
        raw=rows(d/'judge_raw_results.jsonl')
        for rec in raw:
            append(out/'judge_raw_results.jsonl',dict(rec,experiment=tag,data_kind='constructed_dev_real_tei'))
        experiments.append(dict(tag=tag,real_model_calls=len(raw),
            usage_totals={k:sum(x['usage'][k] for x in raw if 'usage' in x)
                          for k in ['input_tokens','output_tokens']},
            result=aggregate([vote],['DeepSeek',None])))
    obj=dict(version=RUBRIC['version'],stage2=official,development_probes=experiments,
             calibration=calibration([]),formal=False)
    (out/'judge_aggregated_results.json').write_text(json.dumps(obj,indent=2,ensure_ascii=False),encoding='utf8')
    manifest={str(p.relative_to(ROOT)):digest(p) for p in [
        ROOT/'configs/judge_rubric.yaml',*sorted((ROOT/'prompts').glob('judge*.md')),
        *sorted((ROOT/'evaluators').glob('*.py'))]}
    manifest.update({p.name:digest(p) for p in out.glob('*') if p.is_file()})
    (out/'judge_manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf8')


if __name__=='__main__':
    import sys
    finalize(sys.argv[1:])
