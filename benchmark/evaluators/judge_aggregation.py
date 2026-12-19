"""Rates use scheduled pairs as the coverage denominator. Never pool unrelated cases."""
from collections import Counter
from itertools import combinations
from statistics import mean,pstdev
from .llm_judge import DIMS,RUBRIC


def ratio(n,d):
    return dict(numerator=n,denominator=d,value=n/d if d else None)


def nominal_alpha(units):
    """Nominal Krippendorff alpha, coincidence-weighted for missing raters.

    One report pair cannot establish chance-corrected inter-judge reliability.
    All labels are anonymous identities or tie, never display slots A/B.
    """
    units=[xs for xs in units if len(xs)>=2]
    if len(units)<2:
        return dict(value=None,units=len(units),reason='at least two multiply-rated cases required')
    counts=Counter(x for xs in units for x in xs)
    n=sum(counts.values())
    observed=sum(sum(a!=b for a in xs for b in xs)/(len(xs)-1) for xs in units)/n
    expected=sum(v*(n-v) for v in counts.values())/(n*(n-1))
    return dict(value=1-observed/expected if expected else None,units=len(units),
                observed_disagreement=observed,expected_disagreement=expected,
                reason=None if expected else 'zero expected disagreement')


def rates(votes):
    decided=[v for v in votes if len(v['rounds']) == 2 and all(v['rounds']) and all(
        r['winner']!='insufficient_evidence' for r in v['rounds'])]
    stable=[v['outcome'] for v in decided if v['outcome'] in ('X','Y','tie')]
    wins=[v for v in decided if all(r['winner'] in ('A','B') for r in v['rounds'])]
    stuck=Counter(v['rounds'][0]['winner'] for v in wins if v['rounds'][0]['winner']==v['rounds'][1]['winner'])
    return dict(position_consistency=ratio(len(stable),len(decided)),
                position_bias=ratio(sum(stuck.values()),len(wins)),same_slot=dict(stuck),
                inconsistency=ratio(len(decided)-len(stable),len(decided)),
                win_rate={k:ratio(stable.count(k),len(decided)) for k in ('X','Y')},
                tie_rate=ratio(stable.count('tie'),len(decided)),
                valid_judgment_coverage=ratio(len(stable),len(votes)),
                outcome_counts=dict(Counter(v['outcome'] for v in votes)),
                definitions=dict(coverage='stable valid ballots / all scheduled judge-pairs',
                    rates='win/tie/inconsistency denominator: both rounds valid, neither insufficient_evidence',
                    position_bias='same display slot / both rounds have a decisive winner'))


def summarize(votes):
    if len({v['case'] for v in votes})>1 or len({v['judge_id'] for v in votes})!=len(votes):
        raise ValueError('one case and one ballot per judge')
    pool=[v['outcome'] for v in votes if v['outcome'] in ('X','Y','tie')]
    counts=Counter(pool)
    winner=next((k for k,v in counts.items() if v*2>len(pool)),None)
    agreement=list(combinations(pool,2))
    dims={}
    for label in ('X','Y'):
        points=[v['points'][label] for v in votes if v['outcome'] in ('X','Y','tie')
                and v['points'].get(label)]
        dims[label]={}
        for k in [*DIMS,'total_score']:
            values=[p['total_score'] if k=='total_score' else p['dimension_scores'][k]['score'] for p in points]
            dims[label][k]=dict(n=len(values),mean=mean(values) if values else None,
                                population_sd=pstdev(values) if len(values)>1 else None)
    return dict(vote=winner or ('disagreement' if pool else 'insufficient_evidence'),
                n_stable=len(pool),n_scheduled=len(votes),rates=rates(votes),
                inter_judge_agreement=ratio(sum(a==b for a,b in agreement),len(agreement)),
                nominal_krippendorff_alpha=nominal_alpha([pool]),
                pointwise=dims,disagreement=len(counts)>1,
                disagreement_cases=[dict(case=v['case'],judge_id=v['judge_id'],outcome=v['outcome'],
                    rounds=v['rounds']) for v in votes if len(counts)>1 or v['outcome']=='position_inconsistent'],
                by_judge={v['judge_id']:v['outcome'] for v in votes})


def aggregate(votes,participant_families):
    if len({v.get('rubric_version',RUBRIC['version']) for v in votes})>1:
        raise ValueError('cannot combine rubric versions')
    prompt_versions = {p.get('prompt_version',v.get('rubric_version',RUBRIC['version']))
        for v in votes for p in v['points'].values() if p}
    if len(prompt_versions)>1:
        raise ValueError('cannot combine pointwise prompt versions')
    valid_families={v['family'].casefold() for v in votes if any(v['points'].values()) or any(v['rounds'])}
    known={x.casefold() for x in participant_families if x}
    alt=[v for v in votes if v['family'].casefold() not in known]
    return dict(rubric_version=next((v['rubric_version'] for v in votes if 'rubric_version' in v),RUBRIC['version']),families_observed=sorted(valid_families),
                single_family=len(valid_families)==1,all=summarize(votes),
                excluding_known_participant_families=summarize(alt),
                family_information_complete=bool(participant_families) and all(participant_families),
                votes=votes)


def aggregate_cases(votes, participant_families, identities):
    """Aggregate frozen comparable cases, mapping random X/Y to global identities.

    identities is evaluator-private {case: {'X': id1, 'Y': id2}}. Without this
    mapping, cross-case agreement would incorrectly compare random identities.
    """
    grouped = {}
    for vote in votes:
        grouped.setdefault(vote['case'], []).append(vote)
    cases = {case: aggregate(items, participant_families) for case, items in grouped.items()}
    mappings = []
    for case in grouped:
        mapping = identities.get(case, {})
        if set(mapping) != {'X', 'Y'} or len(set(mapping.values())) != 2 or 'tie' in mapping.values():
            raise ValueError('distinct global anonymous identities required for every case')
        mappings.append(set(mapping.values()))
    if mappings and any(m != mappings[0] for m in mappings):
        raise ValueError('cross-case analysis requires the same participants')
    versions = {v.get('rubric_version', RUBRIC['version']) for v in votes}
    if len(versions) > 1:
        raise ValueError('cannot combine rubric versions')
    prompt_versions = {p.get('prompt_version',v.get('rubric_version',RUBRIC['version']))
        for v in votes for p in v['points'].values() if p}
    if len(prompt_versions)>1:
        raise ValueError('cannot combine pointwise prompt versions')
    def reliability(exclude=False):
        known = {f.casefold() for f in participant_families if f}
        units = []
        for case, items in grouped.items():
            units.append([identities[case].get(v['outcome'], v['outcome']) for v in items
                if v['outcome'] in ('X', 'Y', 'tie') and
                (not exclude or v['family'].casefold() not in known)])
        pairs = [p for unit in units for p in combinations(unit, 2)]
        return dict(nominal_krippendorff_alpha=nominal_alpha(units),
                    inter_judge_agreement=ratio(sum(a == b for a,b in pairs), len(pairs)))
    def global_rates(items):
        labels = sorted(mappings[0]) if mappings else []
        slots = dict(zip(labels, ('X', 'Y')))
        normalized = [dict(v, outcome=slots[identities[v['case']][v['outcome']]]
                           if v['outcome'] in ('X', 'Y') else v['outcome']) for v in items]
        result = rates(normalized)
        result['win_rate'] = {label: result['win_rate'][slot] for label,slot in slots.items()}
        return result
    return dict(cases=cases, rates=global_rates(votes), reliability=reliability(),
        excluding_known_participant_families=dict(
            rates=global_rates([v for v in votes if v['family'].casefold() not in
                         {f.casefold() for f in participant_families if f}]),
            reliability=reliability(True)))
