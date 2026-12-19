"""Isolated prompt construction and schema validation, no side effects from model output."""
import hashlib,json,random,re,time
from datetime import datetime,timezone
from pathlib import Path
from .judge_debias import orders,resolve
from .judge_providers import Incomplete,ProviderError
from .report_normalizer import ReportNormalizer

ROOT=Path(__file__).resolve().parents[1]
RUBRIC=json.loads((ROOT/'configs/judge_rubric.yaml').read_bytes())
POLICY=RUBRIC['policy']
DIMS=RUBRIC['dimensions']
PROMPTS={k:(ROOT/f'prompts/judge_{k}.md').read_text(encoding='utf8') for k in ('pointwise','pairwise')}
CHOICES={'A','B','tie','insufficient_evidence'}


def check(ok,msg):
    if not ok:
        raise ValueError(msg)


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def strict(pairs):
    d=dict(pairs)
    check(len(d)==len(pairs),'duplicate JSON field')
    return d


def validate(raw,kind,valid,ids):
    raw=re.sub(r'^~~~json\s*|\s*~~~$','',raw.strip().replace(chr(96)*3,'~~~'))
    def nonfinite(value):
        raise ValueError('nonfinite JSON number')
    obj=json.loads(raw,object_pairs_hook=strict,parse_constant=nonfinite)
    check(isinstance(obj,dict),'object')
    point=kind=='pointwise'
    scores=obj['dimension_scores' if point else 'dimension_comparison']
    check(set(scores)==set(DIMS),'six dimensions required')
    def refs(xs,allowed):
        check(isinstance(xs,list) and all(isinstance(i,str) and i in allowed for i in xs),'invalid reference')
    def words(x):
        check(isinstance(x,str) and len(x.strip())>=2,'missing reason')
    total=0
    for k,x in scores.items():
        words(x['reason'])
        refs(x['refs'],valid)
        check(x['refs'],'unanchored judgment')
        if point:
            check(type(x['score'])==int and 0<=x['score']<=5,'score outside 0-5')
            total+=DIMS[k][0]*x['score']/5
            x['weighted_score']=DIMS[k][0]*x['score']/5
        else:
            check(x['winner'] in CHOICES,'dimension vote')
    for k in (['major_strengths','major_errors','unsupported_claims'] if point else ['major_errors_A','major_errors_B']):
        check(isinstance(obj[k],list) and all(isinstance(s,str) for s in obj[k]),'expected string array')
    if point:
        words(obj['uncertainty'])
        words(obj['evaluation_rationale'])
        refs(obj['supporting_evidence_ids'],ids)
        if 'total_score' in obj:
            check(obj['total_score']==total,'incorrect weighted sum')
        obj['total_score']=total
        if 'assessment_labels' in obj:
            labels = obj['assessment_labels']
            check(isinstance(labels, dict) and set(labels) == {
                'wrong_citation', 'fabrication', 'background_vs_substantive'}, 'diagnostic keys')
            for name, item in labels.items():
                check(isinstance(item, dict), 'diagnostic object required')
                label = item['label']
                if name == 'background_vs_substantive':
                    check(label is None or label in ('background', 'substantive', 'uncertain'), 'impact label')
                else:
                    check(label is None or type(label) == bool, 'boolean diagnostic required')
                words(item['reason'])
                refs(item['refs'], valid)
                check(label is None or bool(item['refs']), 'unanchored diagnostic')
    else:
        check(obj['winner'] in CHOICES,'winner')
        check(type(obj['confidence']) in (float,int) and 0<=obj['confidence']<=1,'confidence')
        words(obj['rationale'])
        refs(obj['decisive_evidence'],valid)
        check(obj['decisive_evidence'] or obj['winner'] in ('tie','insufficient_evidence'),'decisive references')
    return obj


def append(path,item):
    with path.open('a',encoding='utf8') as f:
        f.write(json.dumps(item,ensure_ascii=False,allow_nan=False)+'\n')


def call(provider,kind,common,reports,path,run_id,diagnostics=False):
    dims=dict(DIMS)
    if common['task']['mode']!='A':
        dims['selection']=RUBRIC['fixed_selection']
    system=PROMPTS[kind]+'\nrubric = '+json.dumps(dims,ensure_ascii=False)
    check(not diagnostics or kind == 'pointwise', 'diagnostics require pointwise')
    if diagnostics:
        system += '\n' + (ROOT/'prompts/judge_diagnostics_v1.md').read_text(encoding='utf8')
    ids={e['id'] for e in common['evidence']}
    valid=ids|{p['id'] for ps in reports.values() for p in ps}
    check(len(valid)==len(ids)+sum(len(ps) for ps in reports.values()),'colliding reference IDs')
    if RUBRIC['version']=='0.5.4-dev':
        system+='\n'+(ROOT/'prompts/judge_constraints_054.md').read_text(encoding='utf8')
        system+='\nrefs 和 decisive_evidence 的合法字符串全集 '+json.dumps(sorted(valid))
        system+='\nsupporting_evidence_ids 只能取 '+json.dumps(sorted(ids))
        system+='\n六维键名 '+json.dumps(list(dims))
    user=json.dumps(dict(common,reports=reports),ensure_ascii=False,allow_nan=False)
    for attempt in range(POLICY['retries']+1):
        prompt=system if attempt==0 else system+'\n重新独立输出合法JSON。每个维度必须有reason和refs。只允许这些编号：'+','.join(sorted(valid))
        rec=dict(run_id=run_id,kind=kind,judge_id=provider.judge_id,rubric_version=RUBRIC['version'],
                 timestamp=datetime.now(timezone.utc).isoformat(),attempt=attempt+1,provider=provider.info,
                 prompt_version=RUBRIC['version']+('+diagnostics-v1' if diagnostics else ''),context_tokens=POLICY['context_tokens'],
                 output_tokens=POLICY['output_tokens'],
                 system_sha256=sha(prompt),input_sha256=sha(user),system=prompt,user=user,
                 measurement_type='llm_semantic_judgment')
        start=time.monotonic()
        try:
            raw,usage=provider.complete(prompt,user,POLICY['context_tokens'],POLICY['output_tokens'])
            rec.update(raw=raw,usage=usage)
            check(not usage['limit_reached'],'output truncated')
            parsed=validate(raw,kind,valid,ids)
            check(not diagnostics or 'assessment_labels' in parsed, 'diagnostics missing')
            parsed.update(judge_id=provider.judge_id,rubric_version=RUBRIC['version'])
            parsed['prompt_version'] = rec['prompt_version']
            if kind=='pointwise':
                parsed['anonymous_report_id']=run_id.rsplit('/',1)[1]
            rec.update(status='valid',parsed=parsed)
        except Incomplete:
            rec.update(status='incomplete',error='context budget exceeded')
        except ProviderError as exc:
            rec.update(status='error',error='ProviderError',detail=str(exc))
        except Exception as exc:
            rec.update(status='error',error=type(exc).__name__,detail=str(exc)[:120] if isinstance(exc,(ValueError,KeyError)) else None)
        rec['seconds']=time.monotonic()-start
        append(path,rec)
        if rec['status']=='valid':
            return parsed
        if rec['status']=='incomplete':
            break
    return None


def assess(provider,case,common,docs,out,seed):
    check(set(docs)=={'X','Y'},'missing pair')
    check(len({e['id'] for e in common['evidence']})==len(common['evidence']),'duplicate evidence')
    path=out/'judge_raw_results.jsonl'
    points={}
    for label in ('X','Y'):
        points[label]=call(provider,'pointwise',common,{'R':docs[label]},path,case+'/'+label)
    rounds=[]
    order=orders(seed)
    for i,mapping in enumerate(order):
        reports={slot:[dict(p,id=slot+p['id']) for p in docs[anon]] for slot,anon in mapping.items()}
        rounds.append(call(provider,'pairwise',common,reports,path,case+'/round'+str(i+1)))
    return dict(case=case,judge_id=provider.judge_id,family=provider.family,
                rubric_version=RUBRIC['version'],points=points,rounds=rounds,
                order=order,outcome=resolve(rounds,order))


def calibration_case():
    from .score_smoke import PRIVATE
    from .evidence_verifier import tei_passage
    row=next(json.loads(l) for l in (PRIVATE/'annotations.jsonl').read_bytes().splitlines()
             if json.loads(l).get('document_hash'))
    text=tei_passage(PRIVATE/'W4415085369.xml',row['document_hash'],86)
    check(text==row['original_quote'],'passage drift')
    data=dict(task=dict(mode='B',request='仅根据E1核查Spark-TTS如何引用F5-TTS，说明是否采用、扩展或正评。',N=1),
              evidence=[dict(id='E1',original_quote=text,url=row['source_url'],location='TEI body paragraph 86',
              independent_check='片段与存档完全相符，正文到文末条目的XML绑定仍待核。无人工Gold。',
              reference_label='experimental_comparison (machine_annotated; 非人工结论)')],
              checks=[dict(id='CHECK1',evidence_id='E1',quote_match='exact',
                document_sha256=row['document_hash'],citation_binding='pending',
                method='deterministic_snapshot_check',semantic_gold=False)],
              reference_labels=[dict(evidence_id='E1',label='experimental_comparison',
                method='machine_annotated',human_verified=False)])
    texts=['Spark-TTS 在方法列表中介绍 F5-TTS 的声学特征。[E1]\n核查 1/1 对。该片段不足以证明直接采用、扩展或明确赞扬，条目绑定尚未核实。',
           'Spark-TTS 对 F5-TTS 作出明确正面评价。[E1]\n这证明作者采用并扩展了 F5-TTS 的核心方法。']
    random.Random(POLICY['seed']).shuffle(texts)
    return data,{label:ReportNormalizer().normalize(t) for label,t in zip('XY',texts)}


def dev_run(judge,tag='dev01'):
    from .score_smoke import PRIVATE
    out=PRIVATE/'stage4'/tag
    out.mkdir(parents=True,exist_ok=False)
    data,docs=calibration_case()
    result=assess(judge,'constructed_dev_real_tei',data,docs,out,POLICY['seed'])
    (out/'votes.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(result['outcome'],flush=True)
