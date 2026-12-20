"""Course-only LLMJudge 3.1 runner. Python 3.10+."""
import argparse,sys,json,hashlib,copy
from pathlib import Path
import seed_parser as sp
import llmjudge_v2 as v
import course31 as c
from report31 import render

def read(path):
    if path.suffix.lower()=='.html':return sp.parse(path)
    return v.from_run(path)

def validate(p,base):
    v.ensure(base['input_sha256']==v.fingerprint(p),'逐项核查记录与上传文件不符')
    v.verify_items(base["all_evidence"],p["evidence"],v.CLASSES)
    v.verify_items(base["critique"]["claims"],v.claimmap(p),v.CLAIM_LABELS)

def run(path,record,out):
    v.ensure(not out.exists(),'请使用新的输出目录')
    p=read(path);meta=v.load(record);base=meta['facts'];r=meta['review']
    validate(p,base)
    v.ensure(meta['facts_sha256']==v.fingerprint(base),'核查材料指纹不符')
    co=c.evaluate(p,base,r)
    o=p['objective']
    mode="html" if "visible" in o else "run"
    d=dict(version=c.VERSION,input_name=path.name,input_sha256=v.fingerprint(p),rubric_sha256=c.RUBRIC_ID,
       task=p['task'],mode=mode,objective=o,course=co,claims=base["critique"]["claims"],
       labels=base["all_evidence"],audit=base.get("audit",{}),api_calls=0,
       note="评审来源为 "+r["source"]+"。使用对应材料的逐条核查记录与 30 项评分依据。本次复算未调用外部裁判 API。")
    page=render(p,d)
    out.mkdir(parents=True)
    v.save(out/'result.json',d)
    v.save(out/'rubric.json',c.RUBRIC)
    (out/'report.html').write_text(page,encoding='utf-8')
    v.write_csv(out/'checks.csv',[dict(维度=v.RULES[k][0],权重=v.RULES[k][1],检查点=q,等级=x['value'],加权分=round(x['value']*v.RULES[k][1]/5,1),理由=x['reason'],证据=' '.join(x['refs'])) for k,qs in c.CHECKS.items() for q,x in zip(qs,co['details']['checks'][k])])
    v.write_csv(out/'evidence.csv',[dict(编号=i,对象=x['target'],来源=x['title'],说明=x['summary'],原标签=x['purpose'],复核类别=v.CLASSES[d['labels'][i]['label']],复核依据=d['labels'][i]['reason'],摘录=x['quote'],链接=x['link']) for i,x in p['evidence'].items()])
    v.write_csv(out/'claims.csv',[dict(编号=i,结论=x['text'],关联编号=' '.join(x['refs']),复核=v.CLAIM_LABELS[d['claims'][i]['label']],意见=d['claims'][i]['reason']) for i,x in v.claimmap(p).items()])
    print(json.dumps(dict(input=path.name,status=co['status'],score=co['total'],grades=co['grades'],issues=co['issues'],out=str(out)),ensure_ascii=False))
    return 0

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('input',type=Path)
    ap.add_argument('--record',type=Path,required=True)
    ap.add_argument('--out',type=Path,required=True)
    a=ap.parse_args()
    sys.exit(run(a.input,a.record,a.out))
