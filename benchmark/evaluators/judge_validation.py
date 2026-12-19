"""Real API validation on explicitly constructed DEVELOPMENT reports, never agent scores.

Usage: python -m benchmark.evaluators.judge_validation --tag dev_remote_01
Input, code and prompts are frozen before the first request. Reuse is refused.
Each judge sees the same evidence and no other judge's response.
"""
import argparse
import json
import sys
from datetime import datetime,timezone
from pathlib import Path
from .llm_judge import ROOT,RUBRIC,POLICY,assess,calibration_case,sha
from .judge_providers import OpenAICompatibleJudge,ProviderError
from .judge_aggregation import aggregate
from .score_smoke import PRIVATE,digest


def save(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf8')


def run(tag,config):
    if Path(tag).name!=tag or tag in ('.','..'):
        raise ValueError('single directory tag required')
    out=PRIVATE/'stage4'/tag
    out.mkdir(exist_ok=False,parents=True)
    common,docs=calibration_case()
    save(out/'blind.json',dict(case='constructed_dev_real_tei',common=common,docs=docs,
        data_kind='constructed_dev_real_tei',agent_outputs=False))
    sources=[ROOT/'configs/judge_rubric.yaml',config,*sorted((ROOT/'prompts').glob('judge*.md')),
             *sorted((ROOT/'evaluators').glob('*.py'))]
    frozen=out/'frozen'
    frozen.mkdir()
    manifest={}
    for path in sources:
        relative=path.resolve().relative_to(ROOT.resolve())
        dest=frozen/relative
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(path.read_bytes())
        manifest[str(relative)]=digest(path)
    save(out/'pre_call_manifest.json',dict(utc=datetime.now(timezone.utc).isoformat(),
        python=sys.version,rubric_version=RUBRIC['version'],sources=manifest,
        blind_sha256=digest(out/'blind.json'),formal=False,
        preregistered_rules=POLICY,participant_families=['DeepSeek',None],
        warning='constructed contrast; not a participant comparison or human calibration'))
    votes=[]
    statuses=[]
    configs=json.loads(config.read_bytes())['judges']
    if len({x['judge_id'] for x in configs})!=len(configs):
        raise ValueError('duplicate judge id')
    for cfg in configs:
        if not cfg.get('enabled',True):
            continue
        print('Starting',cfg['judge_id'],flush=True)
        try:
            provider=OpenAICompatibleJudge(cfg)
            vote=assess(provider,'constructed_dev_real_tei',common,docs,out,
                POLICY['seed']+int(sha(cfg['judge_id'])[:8],16))
            votes.append(vote)
            save(out/('vote_'+cfg['judge_id']+'.json'),vote)
            statuses.append(dict(judge_id=cfg['judge_id'],status='completed',outcome=vote['outcome']))
            print('Completed',cfg['judge_id'],vote['outcome'],flush=True)
        except ProviderError as exc:
            statuses.append(dict(judge_id=cfg['judge_id'],status=str(exc)))
        save(out/'provider_status.json',statuses)
    result=aggregate(votes,['DeepSeek',None])
    save(out/'judge_aggregated_results.json',dict(data_kind='constructed_dev_real_tei',
        participant_comparison=False,formal=False,result=result,provider_status=statuses))
    save(out/'completion_manifest.json',dict(utc=datetime.now(timezone.utc).isoformat(),
        source_drift=[str(p.relative_to(ROOT)) for p in sources
                      if digest(p)!=manifest[str(p.resolve().relative_to(ROOT.resolve()))]],
        outputs={p.name:digest(p) for p in out.glob('*.json*')}))
    print('Saved',out,flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag',required=True)
    parser.add_argument('--providers',type=Path,default=ROOT/'configs/judge_providers.yaml')
    args=parser.parse_args()
    run(args.tag,args.providers)
