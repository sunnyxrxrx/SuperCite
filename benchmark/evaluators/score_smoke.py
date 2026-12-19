"""Offline re-evaluation of the complete Stage 2 smoke ledger only."""
import hashlib
import json
import sys
import datetime
from pathlib import Path
from .metric_registry import VERSION,metric
from .objective_metrics import evaluate
from .evidence_verifier import tei_passage,match

ROOT=Path(__file__).resolve().parents[2]
RUNS=ROOT.parent/'Benchmark-runs'
PRIVATE=ROOT.parent/'CitationClaw-evaluator/private'
OUT=PRIVATE/'stage3'
DOC=ROOT/'docs/benchmark'


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def read(p):
    return json.loads(p.read_bytes())


def rows(p):
    return [json.loads(line) for line in p.read_bytes().splitlines()] if p.exists() else []


def require(cond,msg):
    if not cond:
        raise ValueError(msg)


def load_audit():
    rev=read(PRIVATE/'review_manifest.json')
    path=PRIVATE/'annotations.jsonl'
    require(digest(path)==rev['hashes'][path.name],'private evidence drift')
    annotations=rows(path)
    # Frozen development file is not an adjudication channel.
    require(all(r['annotation_status'] in ('machine_annotated','pending') for r in annotations),
            'new labels require separate freeze')
    aliases=PRIVATE/'snapshot/aliases.json'
    require(digest(aliases)==read(ROOT/'benchmark/datasets/dataset_manifest.json')['inputs']['aliases.json'],'aliases')
    real=next(r for r in annotations if r['document_hash'])
    paragraph=tei_passage(PRIVATE/'W4415085369.xml',real['document_hash'],86)
    # Earlier independent API response, not the participant's relation table or the sampling projection.
    prior=ROOT.parent/'runs/openalex_cache/1c8bbe316dab5fd3f625eb030919f0174d84266e31618e9503d76a3d141cc5a4.json'
    require(digest(prior)=='5dfdfdd97785970e7e4e4dc5a93c0eacf2988c74dbfbaec7ff3322a1b1dc15ca','reference drift')
    candidates=read(ROOT/'benchmark/datasets/public/T4_B.json')['pairs'][:3]
    records={}
    for row in read(prior)['results']:
        for p in candidates:
            if (row['id']=='https://openalex.org/'+p['citing'] and row['title']==p['title']
                    and row['doi']==p['doi'] and 'https://openalex.org/'+p['target'] in row['referenced_works']):
                records[audit_pair(p)]=dict(edge=True,in_reference=True,source_url=row['id'])
    return {'aliases':read(aliases)['mapping'],'records':records},dict(reference_size=len(records),
        candidate_edges_unknown=len(candidates)-len(records),reference_hash=digest(prior),excluded_machine=sum(r['annotation_status']=='machine_annotated'
        for r in annotations),pending=sum(r['annotation_status']=='pending' for r in annotations),
        tei_match=match(real['original_quote'],paragraph),semantic_gold=0,annotation_hash=digest(path))


def score():
    audit,sources=load_audit()
    ledger=read(DOC/'stage2_checks.json')['runs']
    results=[]
    claims=[]
    evidence=[]
    public=ROOT/'benchmark/datasets/public/T4_B.json'
    data=ROOT/'benchmark/datasets/dataset_manifest.json'
    require(digest(public)==read(data)['public_sha256'][public.name],'public drift')
    for item in ledger:
        uid,name=item['id'],item['agent']
        base=RUNS/uid
        plan=read(base/'plan.json')
        require([1,name] in plan['order'] and plan['data_kind']=='real_smoke','unexpected run')
        a=base/'1'/name
        n=a/'normalized'
        require(digest(a/'inventory.json')==item['inventory_sha256'],'archive drift')
        inputs={}
        for rel,h in read(a/'inventory.json').items():
            if not (rel.endswith('.bin') or rel.endswith('public.json') or rel.endswith('task.md')
                    or rel.endswith('events.jsonl')):
                continue
            f=a/rel
            require(f.resolve().is_relative_to(a.resolve()) and digest(f)==h,'raw drift')
            inputs[rel]=h
        task=read(a/'workspace/public.json')
        run=read(n/'run_manifest.json')
        require(run['status']==item['status'] and run['dataset_hash']==digest(data) and
                run['protocol_hash']==digest(ROOT/'benchmark/releases/0.1.0.json') and
                item['prompt']==digest(base/'task.md')==digest(a/'workspace/task.md') and
                task['pairs']==read(public)['pairs'][:3],'scope drift')
        usage=read(n/'usage.json')
        raw=a/'workspace/result'
        events=rows(raw/'agent/events.jsonl')
        if events:
            usage['model_started']=sum(e['type']=='model.started' for e in events)
            usage['model_failed']=sum(e['type']=='model.failed' for e in events)
            if not any(e['type']=='model.completed' for e in events) and usage['model_failed']:
                usage['tokens']=None
        if (raw/'token_usage.json').exists():
            totals=read(raw/'token_usage.json')['totals']
            if totals['metered_calls'] and not totals['unmetered_calls']:
                usage.update(input_tokens=totals.get('prompt_tokens'),output_tokens=totals.get('completion_tokens'))
        if usage.get('turn_usage'):
            for k in ['input_tokens','output_tokens']:
                if all(k in t for t in usage['turn_usage']):
                    usage[k]=sum(t[k] for t in usage['turn_usage'])
        rep=read(n/'representatives.json') if (n/'representatives.json').exists() else []
        report=(n/'report.md').read_text(encoding='utf8') if (n/'report.md').exists() else ''
        relation_path=n/'relations.jsonl'
        if item['recovery']:
            relation_path=DOC/'recovered'/uid/name/'relations.jsonl'
        rel=rows(relation_path)
        require(len(rel)==3 and {audit_pair(x) for x in rel}=={audit_pair(x) for x in task['pairs']},'relation drift')
        m,ev,cl=evaluate(task,run,rep,rel,rows(n/'evidence.jsonl'),report,usage,audit)
        for records,output in [(ev,evidence),(cl,claims)]:
            output.extend(dict(r,run_id=uid,agent=name) for r in records)
        results.append(dict(run_id=uid,agent=name,status=run['status'],backend=run['backend'],
            mode=run['mode'],repeat=run['repeat'],cache=run['cache'],task=run['task_id'],
            normalized_hashes={p.name:digest(p) for p in n.iterdir() if p.is_file()},
            raw_hashes=inputs,recovered=item['recovery'],metrics=m))
    groups={}
    for name,backend in sorted({(r['agent'],r['backend']) for r in results}):
        subset=[r for r in results if r['agent']==name and r['backend']==backend]
        ok=[r for r in subset if r['metrics']['task_success_rate']['value']==1]
        summary={'task_success_rate':metric(len(ok),len(subset),'all scheduled smoke rows'),
                 'blocked_count':metric(sum(r['status']=='blocked' for r in subset),1,'ledger','count')}
        for k in ['full_text_acquisition_rate','review_coverage','substantive_evidence_yield']:
            vals=[r['metrics'][k] for r in subset]
            summary['all_tasks_'+k]=metric(sum(t['numerator'] for t in vals),sum(t['denominator'] for t in vals),
                                           'all scheduled relation slots including non-starts')
        for k in ['review_coverage','citation_precision','quote_authenticity_rate','claim_support_rate',
                  'substantive_evidence_yield']:
            vals=[r['metrics'][k]['value'] for r in ok if r['metrics'][k]['value'] is not None]
            summary['successful_only_'+k]=metric(sum(vals) if vals else None,len(vals),'successful runs only',
                    reason='no successful runs' if not ok else None)
        groups[backend+'/'+name]=summary
    return dict(version=VERSION,data_kind='real_smoke',formal=False,source_checks=sources,
                scope='diagnostic reruns; no inferential aggregation',summary=groups,runs=results),claims,evidence


def audit_pair(r):
    return r['target'],r['citing']


def main():
    result,claims,evidence=score()
    OUT.mkdir(exist_ok=True)
    files={}
    for name,data in [('objective_metrics.json',result),('claim_verification.jsonl',claims),
                      ('evidence_verification.jsonl',evidence)]:
        f=OUT/name
        b=(json.dumps(data,ensure_ascii=False,indent=2)+'\n' if name.endswith('.json') else
           ''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in data)).encode()
        if f.exists() and f.read_bytes()!=b:
            raise ValueError('changed output: archive prior version before writing')
        f.write_bytes(b)
        files[name]=digest(f)
    log=dict(command=sys.argv,python=sys.version,utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
             outputs=files,code={p.name:digest(p) for p in Path(__file__).parent.glob('*.py')},
             ledger=digest(DOC/'stage2_checks.json'))
    (OUT/'evaluation_manifest.json').write_bytes(json.dumps(log,indent=2).encode())
    print(OUT,len(result['runs']),len(claims),len(evidence),result['source_checks'])


if __name__=='__main__':
    main()
