"""Stage 3 policy 0.4.0-dev. No weights are learned from runs."""
from math import isfinite

VERSION='0.4.1-dev'
TYPES=('background','positive_evaluation','method_adoption','method_extension',
       'experimental_comparison','limitation_or_criticism','uncertain')
SUBSTANTIVE=set(TYPES[1:4])
WEIGHTS={'citation_precision':15,'strict_verified_quote_rate':25,'claim_support_rate':25,
         'substantive_evidence_precision':15,'review_coverage':10,'task_success_rate':10}


def metric(n,d,source,unit='fraction',reason=None,applicable=True):
    for value in (n,d):
        if value is not None and (type(value) not in (int,float) or not isfinite(value) or value<0):
            raise ValueError('invalid measurement')
    if not applicable:
        reason=reason or 'not applicable'
    elif n is None or d is None:
        reason=reason or 'unavailable'
    elif not d:
        reason=reason or 'zero denominator'
    elif not isfinite(n) or not isfinite(d) or d<0:
        raise ValueError('invalid measurement')
    return dict(numerator=n,denominator=d,value=None if reason else n/d,unit=unit,
                applicability='not_applicable' if not applicable else 'unavailable' if reason else 'applicable',
                measurement_source=source,missing_reason=reason)


def count(n,source,unit='count',reason=None):
    return metric(n,1,source,unit,reason)


def composite(m,enabled=False):
    src=VERSION+' experimental only; '+str(WEIGHTS)
    if not enabled:
        return metric(None,1,src,'points','not frozen in Stage 0',False)
    if any(m[k]['value'] is None for k in WEIGHTS):
        return metric(None,1,src,'points','missing component; no redistribution')
    return count(sum(m[k]['value']*w for k,w in WEIGHTS.items()),src,'points')
