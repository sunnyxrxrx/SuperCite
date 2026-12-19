from math import isfinite
from .metric_registry import count,metric


def costs(usage,verified):
    fields={'wall_time_seconds':('seconds','s'),'input_tokens':('input_tokens','tokens'),
            'output_tokens':('output_tokens','tokens'),'total_tokens':('tokens','tokens'),
            'llm_requests':('model_started','requests'),'tool_calls':('tool_calls','calls'),
            'network_requests':('http_requests','requests'),'transferred_bytes':('transferred_bytes','bytes'),
            'pdf_downloads':('pdf_downloads','downloads'),'actual_cost_usd':('actual_cost_usd','USD'),
            'estimated_cost_usd':('estimated_cost_usd','USD')}
    result={}
    for name,(k,unit) in fields.items():
        v=usage.get(k)
        if type(v) not in (int,float) or not isfinite(v) or v<0:
            v=None
        result[name]=count(v,'runner usage.json / raw telemetry: '+k,unit)
    hits, lookups = usage.get('cache_hits'), usage.get('cache_lookups')
    if any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in (hits, lookups)):
        hits = lookups = None
    elif hits > lookups:
        raise ValueError('cache hits exceed lookups')
    result['cache_hit_rate']=metric(hits,lookups,'cache events')
    result['verified_evidence_per_minute']=metric(verified,result['wall_time_seconds']['value']/60
                                                if result['wall_time_seconds']['value'] is not None else None,
                                                'verified evidence / runner wall clock','items/min')
    result['verified_evidence_per_dollar']=metric(verified,result['actual_cost_usd']['value'],
                                                'verified evidence / audited actual bill','items/USD')
    return result
