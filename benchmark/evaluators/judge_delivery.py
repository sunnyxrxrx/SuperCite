"""Assemble auditable Stage 4 deliverables without any new inference or imputation."""
import argparse
import copy
import json
import shutil
from collections import Counter
from datetime import datetime,timezone
from pathlib import Path
from .llm_judge import ROOT,RUBRIC,append,check
from .score_smoke import PRIVATE,read,rows,digest
from .judge_runs import stage2
from .judge_aggregation import aggregate
from .human_calibration import calibration


def save(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf8')


def delivery(tag,publish_dir=None):
    if Path(tag).name!=tag or tag in ('.','..'):
        raise ValueError('single directory tag required')
    base=PRIVATE/'stage4'
    out=base/tag
    out.mkdir(exist_ok=False,parents=True)
    official=stage2(out)
    remote_tags=['dev_remote_01','dev_glm_01','dev_kimi_01']
    experiments=[]
    groups=[]
    ballot_map={}
    for run_tag in ['dev01','dev_q8',*remote_tags]:
        folder=base/run_tag
        raw=rows(folder/'judge_raw_results.jsonl')
        check(raw,'missing actual experiment '+run_tag)
        for record in raw:
            # Raw payloads, rejected answers and retries remain byte-for-byte
            # equivalent JSON values, with only experiment provenance added.
            append(out/'judge_raw_results.jsonl',dict(record,experiment=run_tag,
                data_kind='constructed_dev_real_tei',participant_comparison=False))
        stats=dict(tag=run_tag,rubric_version=raw[0]['rubric_version'],
            request_attempts=len(raw),returned_responses=sum('usage' in r for r in raw),
            valid_responses=sum(r['status']=='valid' for r in raw),
            statuses=dict(Counter(r['status'] for r in raw)),
            usage_totals={key:sum(r.get('usage',{}).get(key) or 0 for r in raw)
                          for key in ['input_tokens','output_tokens']},
            token_scope='returned responses only; failed HTTP/aborted requests unknown',actual_cost_usd=None,
            raw_sha256=digest(folder/'judge_raw_results.jsonl'))
        if run_tag in remote_tags:
            frozen=read(folder/'pre_call_manifest.json')
            for name,h in frozen['sources'].items():
                check(digest(folder/'frozen'/name)==h,'frozen source drift')
            check(digest(folder/'blind.json')==frozen['blind_sha256'],'blind input drift')
            packet=read(folder/'blind.json')
            check(packet['agent_outputs'] is False,'development provenance')
            groups.append(packet)
            result=read(folder/'judge_aggregated_results.json')['result']
            stats['result']=result
            for v in result['votes']:
                if v['judge_id'] in ballot_map:
                    # A corrected invocation does not create a second judge.
                    # There were no valid GLM scores before the correction.
                    prior=ballot_map[v['judge_id']]
                    check(not any(prior['points'].values()) and not any(prior['rounds']),
                          'cannot replace an existing scored ballot')
                ballot_map[v['judge_id']]=v
        elif (folder/'votes.json').exists():
            stats['result']=read(folder/'votes.json')
        else:
            stats['status']='interrupted_after_invalid_response; no completed ballot'
        experiments.append(stats)
    check(all(p['common']==groups[0]['common'] and p['docs']==groups[0]['docs'] for p in groups),
          'different development materials cannot be pooled')
    # Prompt, rubric dimensions and policy must match, even if invocation settings
    # or validation-only source code were corrected in a separately frozen run.
    frozen_rubrics=[read(base/t/'frozen/configs/judge_rubric.yaml') for t in remote_tags]
    for r in frozen_rubrics:
        check(r['version']==frozen_rubrics[0]['version'] and
              r['dimensions']==frozen_rubrics[0]['dimensions'] and
              r['fixed_selection']==frozen_rubrics[0]['fixed_selection'] and
              r['policy']==frozen_rubrics[0]['policy'],'incompatible scoring policies')
    for kind in ['pointwise','pairwise']:
        check(len({digest(base/t/f'frozen/prompts/judge_{kind}.md') for t in remote_tags})==1,
              'incompatible prompts')
    pool=aggregate(list(ballot_map.values()),['DeepSeek',None])
    raw=rows(out/'judge_raw_results.jsonl')
    real=[r for r in raw if r['status']!='not_called']
    result=dict(rubric_version=RUBRIC['version'],formal=False,
        conclusion='insufficient_evidence',participant_winner=None,
        acceptance=dict(real_judge_calls=bool(real),position_swap_completed=True,
            actual_stage2_reports_evaluated=False,
            reason='All five sealed Stage 2 pairs are missing both reports; no replacement or fabricated scores.'),
        stage2=official,
        development=dict(data_kind='constructed_dev_real_tei',participant_comparison=False,
            results=pool,experiments=experiments,
            note='Same single constructed contrast only. Legacy 0.5.0-dev results are not pooled. '
                 'Repeated GLM configurations represent one failed judge, not independent votes.'),
        calibration=calibration([]),
        measurement_layers=dict(objective='Stage 3 deterministic/source verification; no semantic Gold',
            judge='Model semantic assessments; schema validity does not establish correctness',
            human='Pending independent development ratings; no human scores or Gold'),
        audit=dict(request_attempts=len(real),returned_responses=sum('usage' in r for r in real),
            valid_responses=sum(r['status']=='valid' for r in real),
            not_called_slots=sum(r['status']=='not_called' for r in raw),
            actual_cost_usd=None,interrupted_inflight_calls='not observable; excluded from returned usage'),
        frozen_input_manifests=[str((base/t/'pre_call_manifest.json').relative_to(PRIVATE)) for t in remote_tags])
    save(out/'judge_aggregated_results.json',result)
    # The public development packet contains no participant identities or mapping.
    human=out/'human'
    human.mkdir()
    save(human/'blind_packet.json',groups[0])
    (human/'human_ratings.csv').write_text(
        'case,split,reviewer,anonymous_report_id,support,depth,coverage,selection,rigor,clarity,'
        'wrong_citation,fabrication,background_vs_substantive,pair_winner_X_Y_tie_insufficient,refs,rationale\n'
        'constructed_dev_real_tei,dev,,X\nconstructed_dev_real_tei,dev,,Y\n',encoding='utf-8-sig')
    publish_dir=Path(publish_dir) if publish_dir else ROOT.parent
    publish_dir.mkdir(parents=True,exist_ok=True)
    published=[]
    for name in ['judge_raw_results.jsonl','judge_aggregated_results.json']:
        target=publish_dir/name
        check(not target.exists(),'refuse to overwrite delivery '+name)
        shutil.copyfile(out/name,target)
        published.append(target)
    manifest=dict(utc=datetime.now(timezone.utc).isoformat(),
        sources={str(p.relative_to(ROOT)):digest(p) for p in [
            *sorted((ROOT/'evaluators').glob('*.py')),
            *sorted((ROOT/'configs').glob('judge*.yaml')),
            *sorted((ROOT/'prompts').glob('judge*.md'))]},
        outputs={p.name:digest(p) for p in published},
        mapping='mapping.jsonl and case_lookup.json stay in evaluator-private output only',
        private_output=str(out),development_only=True)
    save(out/'judge_manifest.json',manifest)
    save(publish_dir/'judge_manifest.json',manifest)
    print(json.dumps(dict(output=str(out),audit=result['audit'],
        development_vote=pool['all']['vote'],coverage=pool['all']['rates']['valid_judgment_coverage']),indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag',required=True)
    parser.add_argument('--publish-dir',type=Path)
    args=parser.parse_args()
    delivery(args.tag,args.publish_dir)
