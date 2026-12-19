"""Group-aware repeated-run statistics including failed and missing runs."""
from collections import defaultdict
from math import isfinite
from statistics import mean, variance, stdev


def summarize_runs(rows, planned_run_ids):
    """rows contain run_id, group, status and metrics; all scheduled runs retained.

    group must contain task_id, mode, system, cache, protocol_version, metric_version.
    No hypothesis tests are implied by descriptive sample variance.
    """
    planned = list(planned_run_ids)
    if len(set(planned)) != len(planned):
        raise ValueError('duplicate planned run')
    ids = [r['run_id'] for r in rows]
    if len(set(ids)) != len(ids) or not set(ids) <= set(planned):
        raise ValueError('duplicate or unplanned run')
    groups = defaultdict(list)
    keys = ('task_id', 'mode', 'system', 'cache', 'protocol_version', 'metric_version')
    for row in rows:
        group = row['group']
        if any(not isinstance(group.get(k), str) or not group[k] for k in keys):
            raise ValueError('complete grouping metadata required')
        groups[tuple(group[k] for k in keys)].append(row)
    result = []
    for key, runs in sorted(groups.items()):
        names = sorted({name for row in runs for name in row['metrics']})
        metrics = {}
        for name in names:
            values = [r['metrics'].get(name, {}).get('value') for r in runs]
            known = [v for v in values if type(v) in (int, float) and isfinite(v)]
            metrics[name] = dict(n=len(known), missing=len(runs)-len(known),
                mean=mean(known) if known else None,
                sample_variance=variance(known) if len(known)>1 else None,
                sample_sd=stdev(known) if len(known)>1 else None,
                minimum=min(known) if known else None, maximum=max(known) if known else None)
        result.append(dict(group=dict(zip(keys, key)), n_runs=len(runs),
                           statuses={s:sum(r['status']==s for r in runs) for s in sorted({r['status'] for r in runs})},
                           metrics=metrics))
    return dict(planned=len(planned), actual=len(rows), missing_run_ids=sorted(set(planned)-set(ids)),
                groups=result, missing_policy='retain missing, never impute zero; do not drop failed runs')


def main():
    import argparse, json
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packet', type=Path, help='JSON with runs and planned_run_ids')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    data = json.loads(args.packet.read_bytes())
    result = summarize_runs(data['runs'], data['planned_run_ids'])
    with args.output.open('x', encoding='utf8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == '__main__':
    main()
