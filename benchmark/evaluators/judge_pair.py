"""Two-step blind development intake. Never mount evaluation storage on a competitor."""
import argparse
import json
import random
from pathlib import Path
from .score_smoke import PRIVATE,read,digest
from .llm_judge import POLICY,assess,sha,check
from .judge_aggregation import aggregate
from .report_normalizer import ReportNormalizer,IDENTITY,LOCAL,SECRET


def save(p,o):
    with p.open('x',encoding='utf8') as f:
        json.dump(o,f,ensure_ascii=False,indent=2)


def prepare(pair,review,out):
    check(review.resolve().is_relative_to(PRIVATE.resolve()),'private reviewer file required')
    check(out.resolve().is_relative_to(PRIVATE.resolve()),'private export required')
    review_data=read(review)
    check(set(review_data)=={'evidence','checks','reference_labels'},'unexpected review fields')
    check(all(isinstance(v,list) for v in review_data.values()),'expected arrays')
    check(review_data['evidence'],'independent evidence missing')
    check(len(pair)==2,'two submissions required')
    docs={}
    hashes={}
    runs=[]
    for folder in pair:
        check(not out.resolve().is_relative_to(folder.resolve()),'output cannot be in competitor workspace')
        n=folder/'normalized'
        manifest=read(n/'run_manifest.json')
        check(manifest.get('formal') is False,'development only')
        files=[n/'report.md',folder/'workspace/public.json',folder/'workspace/task.md']
        check(all(f.is_file() and not f.is_symlink() and f.resolve().is_relative_to(folder.resolve())
                  for f in files),'missing report or link')
        check(digest(files[2])==manifest['prompt_hash'],'task drift')
        agent=manifest['agent']
        check(agent not in docs,'duplicate participant')
        docs[agent]=ReportNormalizer().normalize(files[0].read_text(encoding='utf8'),POLICY['chunk_chars'])
        hashes[agent]=digest(files[0])
        runs.append((manifest,read(files[1])))
    for k in ['task_id','mode','repeat','dataset_hash','protocol_hash','prompt_hash','cache','limits','backend']:
        check(runs[0][0][k]==runs[1][0][k],'unmatched '+k)
    check(runs[0][1]==runs[1][1],'different public task')
    original_tasks=[(folder/'workspace/task.md').read_text(encoding='utf8') for folder in pair]
    check(original_tasks[0]==original_tasks[1],'different original public task')
    common=dict(task=runs[0][1],original_public_task=original_tasks[0],**review_data)
    text=json.dumps(common,ensure_ascii=False)
    check(not (IDENTITY.search(text) or LOCAL.search(text) or SECRET.search(text)),'identity in shared materials')
    case=sha(runs[0][0]['prompt_hash']+'|'+str(runs[0][0]['repeat']))[:16]
    names=sorted(docs)
    random.Random(POLICY['seed']+int(case,16)).shuffle(names)
    out.mkdir(exist_ok=False,parents=True)
    save(out/'mapping.json',dict(names=dict(zip('XY',names)),hashes=hashes,review_sha256=digest(review)))
    save(out/'blind.json',dict(case=case,common=common,docs=dict(zip('XY',[docs[name] for name in names]))))


def run(folder,config=None):
    check(folder.resolve().is_relative_to(PRIVATE.resolve()),'private path required')
    check(not (folder/'judge_raw_results.jsonl').exists(),'new directory required')
    packet=read(folder/'blind.json')
    if config:
        from .judge_providers import configured
        providers=configured(config)
    else:
        from .local_compact import CompactJudge
        providers=[CompactJudge()]
    result=[assess(j,packet['case'],packet['common'],packet['docs'],folder,
                  POLICY['seed']+int(packet['case'],16)) for j in providers]
    save(folder/'judge_aggregated_results.json',aggregate(result,[None,None]))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    command=parser.add_subparsers(required=True,dest='op')
    prep=command.add_parser('prepare')
    prep.add_argument('pair',type=Path,nargs=2)
    prep.add_argument('review',type=Path)
    prep.add_argument('out',type=Path)
    running=command.add_parser('run')
    running.add_argument('folder',type=Path)
    running.add_argument('--providers',type=Path)
    a=parser.parse_args()
    if a.op=='prepare':
        prepare(a.pair,a.review,a.out)
    else:
        run(a.folder,a.providers)
