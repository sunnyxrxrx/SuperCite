"""Additional offline endpoints. Inputs are evaluator-owned, never participant labels."""
from math import isfinite
from .metric_registry import metric, count, SUBSTANTIVE, TYPES


def number(x):
    return type(x) in (int, float) and isfinite(x) and x >= 0


def extend(task, run, usage, audit, evidence, scope):
    """Directions are frozen in task.research_directions, with audited pair labels.

    audit.direction_labels contains target/citing/directions records. Missing pair
    labels remain unknown. Abstentions require independent human decisions.
    Budget enforcement and observed compliance are deliberately distinct.
    """
    m = {}
    from .evidence_verifier import EvidenceVerifier
    verifier = EvidenceVerifier(aliases=audit.get('aliases'))
    directions = task.get('research_directions')
    if directions is not None and (not isinstance(directions, list) or
            any(not isinstance(d, str) or not d for d in directions) or
            len(set(directions)) != len(directions)):
        raise ValueError('research_directions must be unique nonempty strings')
    labels = audit.get('direction_labels')
    pair_directions = {}
    for row in labels or []:
        pair = verifier.pair(row)
        if pair in pair_directions or not isinstance(row['directions'], list):
            raise ValueError('duplicate pair or invalid directions')
        if directions is not None and not set(row['directions']) <= set(directions):
            raise ValueError('direction outside frozen task')
        pair_directions[pair] = set(row['directions'])
    valid = [e for e in evidence if e['in_scope'] and e['verification_status'] == 'verified'
             and e['quote_status'] == 'V' and e['method'] == 'human_verified']
    pairs = {(e['target'], e['citing']) for e in valid}
    observed = set().union(*(pair_directions.get(p, set()) for p in pairs)) if pairs else set()
    reason = ('research directions not frozen' if directions is None else
              'independent direction labels unavailable' if labels is None else
              'direction labels incomplete for verified pairs' if not pairs <= pair_directions.keys() else None)
    m['research_direction_coverage'] = metric(len(observed) if reason is None else None,
        len(directions) if directions is not None else None, 'verified pairs / frozen task directions', reason=reason)
    matrix = {}
    for typ in sorted(SUBSTANTIVE):
        typed = {(e['target'], e['citing']) for e in valid if e['substantive'] is True
                 and typ in e['roles'] and typ in (e['reference_types'] or [])}
        m['verified_' + typ + '_count'] = count(len(typed), 'unique human-supported directed pairs')
        for direction in directions or []:
            matrix.setdefault(direction, {})[typ] = count(
                sum(direction in pair_directions.get(p, set()) for p in typed) if reason is None else None,
                'unique human-supported pairs with independently labelled direction', reason=reason)
    reviews = audit.get('abstentions')
    if reviews is not None:
        seen = set()
        for r in reviews:
            if r['id'] in seen or r.get('method') != 'human_verified' or not r.get('reviewer'):
                raise ValueError('unique independently reviewed abstention cases required')
            seen.add(r['id'])
            if type(r.get('should_abstain')) != bool or type(r.get('did_abstain')) != bool:
                raise ValueError('explicit abstention booleans required')
    required = [r for r in reviews or [] if r['should_abstain']]
    m['appropriate_abstention_rate'] = metric(sum(r['did_abstain'] for r in required)
        if reviews is not None else None, len(required) if reviews is not None else None,
        'human-reviewed insufficient-evidence cases: abstained / should abstain')
    m['abstention_review_count'] = count(len(reviews) if reviews is not None else None,
                                       'independent abstention review cases')
    # Include every configured observable resource cap, not only elapsed time.
    fields = {'wall_seconds': 'seconds', 'tokens': 'tokens', 'cost_usd': 'actual_cost_usd',
              'network_requests': 'http_requests', 'tool_calls': 'tool_calls'}
    checks = []
    for cap, field in fields.items():
        limit = task.get('limits', {}).get(cap)
        if limit is None:
            continue
        if not number(limit):
            raise ValueError('invalid frozen resource budget')
        actual = usage.get(field)
        value = actual <= limit if number(actual) else None
        if cap == 'wall_seconds' and run.get('status') == 'timeout':
            value = False
        checks.append(dict(resource=cap, limit=limit, observed=actual, compliant=value))
    values = [r['compliant'] for r in checks]
    compliant = False if False in values else True if values and None not in values else None
    m['budget_compliance'] = metric(int(compliant) if compliant is not None else None, 1,
        'observed resource usage against every configured cap; not proof of hard enforcement',
        reason=None if compliant is not None else 'resource limits or measurements incomplete')
    m.update(classification_metrics(audit.get('impact_labels'), evidence, scope, verifier))
    requirements = task.get('completion_requirements')
    completion = audit.get('completion_checks')
    decisions = {}
    if requirements is not None and (not isinstance(requirements,list) or
            any(not isinstance(i,str) or not i for i in requirements) or len(set(requirements)) != len(requirements)):
        raise ValueError('completion_requirements must be unique frozen IDs')
    for row in completion or []:
        if (row['id'] in decisions or row.get('method') != 'human_verified' or not row.get('reviewer')
                or type(row.get('passed')) != bool):
            raise ValueError('independent explicit completion decisions required')
        if requirements is None or row['id'] not in requirements:
            raise ValueError('completion check outside frozen requirements')
        decisions[row['id']] = row['passed']
    complete = bool(requirements) and set(requirements) <= decisions.keys()
    m['task_completion_rate'] = metric(sum(decisions.values()) if complete else None,
        len(requirements) if requirements is not None else None,
        'passed frozen minimum requirements / all frozen requirements',
        reason=None if complete else 'frozen completion requirements or independent decisions missing')
    return m, dict(impact_matrix=matrix, budget_checks=checks,
                   direction_labels_complete=reason is None)


def classification_metrics(labels, evidence, scope, verifier):
    """Pair-level reference recall includes omitted pairs, unlike submitted-unit F1.

    Requires a complete independent label set for the evaluation scope. Partial
    labels expose coverage, and keep classification rates unavailable.
    """
    reference = {}
    for row in labels or []:
        pair = verifier.pair(row)
        if pair in reference or row.get('method') != 'human_verified' or not row.get('reviewer'):
            raise ValueError('unique independently reviewed impact labels required')
        if not isinstance(row['labels'], list) or not set(row['labels']) <= set(TYPES):
            raise ValueError('invalid reference citation types')
        reference[pair] = set(row['labels'])
    predictions = {}
    for e in evidence:
        pair = (e['target'],e['citing'])
        if pair in scope:
            predictions.setdefault(pair,set()).update(e['roles'])
    complete = labels is not None and scope <= reference.keys()
    result = {'impact_label_coverage':metric(len(scope & reference.keys()) if labels is not None else None,
               len(scope), 'human-labelled candidate relations / all candidate relations')}
    f1s = []
    for typ in TYPES:
        tp = sum(typ in predictions.get(p,set()) and typ in reference.get(p,set()) for p in scope)
        pred = sum(typ in predictions.get(p,set()) for p in scope)
        true = sum(typ in reference.get(p,set()) for p in scope)
        for name,n,d in [('precision',tp,pred),('recall',tp,true),('f1',2*tp,pred+true)]:
            result['relation_'+typ+'_'+name] = metric(n if complete else None,d,
                'complete independent relation labels; unsubmitted candidates retained',
                reason=None if complete else 'complete independent impact labels required')
        if pred+true:
            f1s.append(2*tp/(pred+true))
    result['relation_citation_type_macro_f1'] = metric(sum(f1s) if complete else None,len(f1s),
        'macro over reference or prediction-supported relation labels',
        reason=None if complete else 'complete independent impact labels required')
    return result


def overall_score(metrics, judge_score, enabled=False):
    """Optional preregistered 60/40 score, no imputation or weight redistribution."""
    from .metric_registry import composite
    if not enabled:
        return metric(None, 1, 'optional 60% objective + 40% judge', 'points',
                      'requires explicit opt-in and frozen protocol', False)
    objective = composite(metrics, enabled=True)['value']
    if judge_score is not None and (not number(judge_score) or judge_score > 100):
        raise ValueError('judge score must be finite within 0-100')
    return count(.6 * objective + .4 * judge_score if objective is not None and
                 judge_score is not None else None, 'optional 60% objective + 40% judge', 'points',
                 reason='missing component; no redistribution' if objective is None or judge_score is None else None)
