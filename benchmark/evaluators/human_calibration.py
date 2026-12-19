"""Use only blinded development ratings. Ties get average ranks."""
from statistics import mean
from math import sqrt
from .judge_aggregation import ratio


def ranks(values):
    ordered=sorted(values)
    return [ordered.index(v)+(ordered.count(v)-1)/2 for v in values]


def spearman(a,b):
    if len(a)!=len(b):
        raise ValueError('paired ranks required')
    if len(a)<2:
        return None
    x,y=ranks(a),ranks(b)
    x=[v-mean(x) for v in x]
    y=[v-mean(y) for v in y]
    den=sqrt(sum(v*v for v in x)*sum(v*v for v in y))
    return sum(i*j for i,j in zip(x,y))/den if den else None


def calibration(rows):
    for r in rows:
        if r.get('split')!='dev' or not r.get('reviewer') or r.get('method')!='human_verified':
            raise ValueError('independent human development review required')
    scores=[(r['judge_score'],r['human_score']) for r in rows
            if r.get('judge_score') is not None and r.get('human_score') is not None]
    result=dict(status='uncalibrated' if not rows else 'development_only',n=len(scores),
                mae=mean(abs(a-b) for a,b in scores) if scores else None,
                spearman=spearman([a for a,b in scores],[b for a,b in scores]))
    for k in ('winner','wrong_citation','fabrication','background_vs_substantive'):
        pairs=[(r['judge_'+k],r['human_'+k]) for r in rows
               if r.get('judge_'+k) is not None and r.get('human_'+k) is not None]
        result[k+'_agreement']=ratio(sum(a==b for a,b in pairs),len(pairs))
        if k in ('wrong_citation','fabrication'):
            tp=sum(a is True and b is True for a,b in pairs)
            result[k+'_recall']=ratio(tp,sum(b is True for _,b in pairs))
            result[k+'_precision']=ratio(tp,sum(a is True for a,_ in pairs))
    return result


def compare_csv(ratings,ballots,packet):
    """Bind independent human forms to raw per-judge scores; never fill a human cell.

    Empty reviewer rows are pending. Populated rows require complete 0-5 levels,
    explicit reasons/refs, and a matching development case/report. This verifies
    form provenance claims, not the reviewer's real-world identity.
    """
    import csv
    from .llm_judge import DIMS
    valid={e['id'] for e in packet['common']['evidence']}|{
        p['id'] for ps in packet['docs'].values() for p in ps}
    seen=set()
    pair_reviews={}
    combined={v['judge_id']:[] for v in ballots}
    with ratings.open(encoding='utf-8-sig',newline='') as stream:
        human_rows = list(csv.DictReader(stream))
    for row in human_rows:
        if not row.get('reviewer','').strip():
            continue
        key=(row['case'],row['anonymous_report_id'],row['reviewer'])
        if key in seen:
            raise ValueError('duplicate human form')
        seen.add(key)
        if row['split']!='dev' or row['case']!=packet['case'] or row['anonymous_report_id'] not in packet['docs']:
            raise ValueError('only matched development forms accepted')
        refs=[x.strip() for x in row.get('refs','').split(';') if x.strip()]
        if not refs or not set(refs)<=valid or not row.get('rationale','').strip():
            raise ValueError('human rationale and valid references required')
        levels={k:int(row[k]) for k in DIMS}
        if any(not 0<=x<=5 for x in levels.values()):
            raise ValueError('human level outside 0-5')
        score=sum(DIMS[k][0]*x/5 for k,x in levels.items())
        winner=row.get('pair_winner_X_Y_tie_insufficient','').strip()
        if winner and winner not in ('X','Y','tie','insufficient_evidence'):
            raise ValueError('invalid human winner')
        pair_key=(row['case'],row['reviewer'])
        if winner and pair_key in pair_reviews and pair_reviews[pair_key]!=winner:
            raise ValueError('conflicting human pair labels')
        new_pair=bool(winner and pair_key not in pair_reviews)
        if winner:
            pair_reviews[pair_key]=winner
        def boolean(name):
            value=row.get(name,'').strip().lower()
            if value not in ('','true','false'):
                raise ValueError('explicit true/false detection label required')
            return {'true':True,'false':False,'':None}[value]
        role=row.get('background_vs_substantive','').strip() or None
        if role not in (None,'background','substantive','uncertain'):
            raise ValueError('invalid impact label')
        for v in ballots:
            p=v['points'].get(row['anonymous_report_id'])
            diagnostics = p.get('assessment_labels', {}) if p else {}
            combined[v['judge_id']].append(dict(split='dev',reviewer=row['reviewer'],method='human_verified',
                judge_score=p['total_score'] if p else None,human_score=score,
                judge_winner=v['outcome'] if new_pair and v['outcome'] in ('X','Y','tie','insufficient_evidence') else None,
                human_winner=winner if new_pair else None,
                human_wrong_citation=boolean('wrong_citation'),human_fabrication=boolean('fabrication'),
                human_background_vs_substantive=role,
                # Explicit structured labels only. Never derive them from prose.
                judge_wrong_citation=diagnostics.get('wrong_citation', {}).get('label'),
                judge_fabrication=diagnostics.get('fabrication', {}).get('label'),
                judge_background_vs_substantive=diagnostics.get('background_vs_substantive', {}).get('label')))
    return {j:calibration(rows) for j,rows in combined.items()}


def main():
    import argparse,json
    from pathlib import Path
    parser=argparse.ArgumentParser(description='Compare independent development human forms with saved judge ballots')
    parser.add_argument('--ratings',type=Path,required=True)
    parser.add_argument('--packet',type=Path,required=True)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--votes',type=Path,nargs='+')
    source.add_argument('--single-results',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    packet=json.loads(args.packet.read_bytes())
    if args.single_results:
        from .llm_judge import sha
        saved=json.loads(args.single_results.read_bytes())
        if saved.get('case') != packet['case'] or set(packet['docs']) != {'R'}:
            raise ValueError('single report calibration packet mismatch')
        if saved.get('input_sha256') != sha(json.dumps(packet,ensure_ascii=False,sort_keys=True)):
            raise ValueError('single report calibration input hash mismatch')
        ballots=[dict(judge_id=j,points={'R':p},outcome='not_applicable')
                 for j,p in saved['by_judge'].items()]
    else:
        ballots=[json.loads(p.read_bytes()) for p in args.votes]
    result=compare_csv(args.ratings,ballots,packet)
    with args.output.open('x',encoding='utf8') as f:
        json.dump(result,f,ensure_ascii=False,indent=2,allow_nan=False)


if __name__=='__main__':
    main()
