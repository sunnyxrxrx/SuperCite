"""Single-report pointwise evaluation with no opponent or pairwise dependency."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, pstdev
from .llm_judge import call, check, ROOT, RUBRIC, POLICY, DIMS, sha, append
from .report_normalizer import ReportNormalizer, IDENTITY, LOCAL, SECRET
from .metric_registry import metric
from .score_smoke import PRIVATE


def summarize(points, planned_judges, judge_families=None, participant_families=None):
    check(len(set(planned_judges)) == len(planned_judges), 'duplicate scheduled judge')
    check(set(points) == set(planned_judges), 'include every scheduled judge, including failures')
    valid = [p for p in points.values() if p is not None]
    for p in valid:
        check(0 <= p['total_score'] <= 100, 'invalid total')
    versions = {(p['rubric_version'], p.get('prompt_version')) for p in valid}
    check(len(versions) <= 1, 'cannot pool prompt or rubric versions')
    scores = {}
    for key in [*DIMS, 'total_score']:
        xs = [p['total_score'] if key == 'total_score' else p['dimension_scores'][key]['score'] for p in valid]
        scores[key] = dict(n=len(xs), mean=mean(xs) if xs else None,
                          population_sd=pstdev(xs) if len(xs)>1 else None)
    result = dict(pointwise=scores, by_judge=points,
                valid_pointwise_coverage=metric(len(valid),len(planned_judges),'valid responses / scheduled judges'),
                measurement_type='llm_semantic_judgment', human_calibrated=False)
    if judge_families is not None:
        check(set(judge_families) == set(planned_judges), 'family metadata required for every scheduled judge')
        known = {f.casefold() for f in participant_families or [] if f}
        remaining = [j for j in planned_judges if judge_families[j].casefold() not in known]
        result['excluding_known_participant_families'] = summarize({j:points[j] for j in remaining},remaining)
        result['family_information_complete'] = (bool(participant_families) and all(participant_families)
            and all(f and f.casefold() != 'unknown' for f in judge_families.values()))
        result['judge_families'] = judge_families
        observed = sorted({judge_families[j] for j in planned_judges if points[j] is not None})
        result['families_observed'] = observed
        result['single_family'] = len(observed) == 1
    return result


def assess_single(providers, case, common, report, out, diagnostics=True, participant_families=None):
    """Call independently initialized providers and keep failed slots as None."""
    docs = ReportNormalizer().normalize(report, POLICY['chunk_chars'])
    points = {}
    for provider in providers:
        check(provider.judge_id not in points, 'duplicate judge')
        points[provider.judge_id] = call(provider, 'pointwise', common, {'R':docs},
            out/'judge_raw_results.jsonl', case+'/R', diagnostics=diagnostics)
    return summarize(points, list(points), {p.judge_id:p.family for p in providers}, participant_families)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--common', type=Path, required=True,
        help='evaluator-private JSON containing task, original_public_task, evidence, checks, reference_labels')
    parser.add_argument('--providers', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--without-diagnostics', action='store_true')
    parser.add_argument('--participant-family', action='append', default=[],
                        help='known report-generator model family, for sensitivity analysis')
    args = parser.parse_args()
    out = args.output.resolve()
    check(args.common.resolve().is_relative_to(PRIVATE.resolve()), 'independent materials must be evaluator-private')
    check(out.is_relative_to(PRIVATE.resolve()), 'private output required')
    common = json.loads(args.common.read_bytes())
    check(all(k in common for k in ('task','original_public_task','evidence','checks','reference_labels')),
          'missing common materials')
    check(common['evidence'] and common['original_public_task'].strip(), 'evidence and public task required')
    check(not (IDENTITY.search(json.dumps(common)) or LOCAL.search(json.dumps(common)) or
               SECRET.search(json.dumps(common))), 'identity or secret in common materials')
    report_bytes = args.report.read_bytes()
    docs = ReportNormalizer().normalize(report_bytes.decode('utf8'), POLICY['chunk_chars'])
    configs = json.loads(args.providers.read_bytes())['judges']
    configs = [c for c in configs if c.get('enabled', True)]
    ids = [c['judge_id'] for c in configs]
    check(ids and len(ids) == len(set(ids)), 'nonempty unique judge schedule required')
    # No API calls before inputs and implementation are frozen.
    out.mkdir(parents=True, exist_ok=False)
    frozen = out/'frozen'
    sources = [*sorted((ROOT/'evaluators').glob('*.py')),
               *sorted((ROOT/'prompts').glob('judge*')), ROOT/'configs/judge_rubric.yaml']
    hashes = {}
    import hashlib
    for path in sources:
        dest = frozen/path.relative_to(ROOT)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(path.read_bytes())
        hashes[path.relative_to(ROOT).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    packet = dict(case='single', common=common, docs={'R':docs})
    def save(name, data):
        with (out/name).open('x', encoding='utf8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
    save('input.json', packet)
    import csv
    with (out/'human_ratings.csv').open('x',encoding='utf-8-sig',newline='') as stream:
        fields=['split','case','anonymous_report_id','reviewer',*DIMS,'refs','rationale',
                'pair_winner_X_Y_tie_insufficient','wrong_citation','fabrication','background_vs_substantive']
        writer=csv.DictWriter(stream,fieldnames=fields)
        writer.writeheader()
        writer.writerow(dict(split='dev',case='single',anonymous_report_id='R'))
    save('manifest.json', dict(created_utc=datetime.now(timezone.utc).isoformat(), sources=hashes,
        input_sha256=sha(json.dumps(packet,ensure_ascii=False,sort_keys=True)),providers=configs,
        source_report_sha256=hashlib.sha256(report_bytes).hexdigest(),
        task_sha256=sha(json.dumps(common['task'],ensure_ascii=False,sort_keys=True)),
        rubric_version=RUBRIC['version'], diagnostics=not args.without_diagnostics, development_only=True))
    from .judge_providers import OpenAICompatibleJudge, ProviderError
    points = {}
    for config in configs:
        judge_id = config['judge_id']
        try:
            provider = OpenAICompatibleJudge(config)
        except (ProviderError, ValueError, KeyError):
            points[judge_id] = None
            append(out/'judge_raw_results.jsonl',dict(judge_id=judge_id,status='not_called',
                   reason='provider_initialization_failed'))
            continue
        points[judge_id] = call(provider,'pointwise',common,{'R':docs},
            out/'judge_raw_results.jsonl','single/R',diagnostics=not args.without_diagnostics)
    result = summarize(points,ids,{c['judge_id']:c.get('family','unknown') for c in configs},args.participant_family)
    result['case'] = 'single'
    result['input_sha256'] = sha(json.dumps(packet,ensure_ascii=False,sort_keys=True))
    result['source_report_sha256'] = hashlib.sha256(report_bytes).hexdigest()
    result['task_sha256'] = sha(json.dumps(common['task'],ensure_ascii=False,sort_keys=True))
    save('pointwise_results.json',result)


if __name__ == '__main__':
    main()
