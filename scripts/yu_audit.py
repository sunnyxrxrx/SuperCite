import json
from pathlib import Path
runs=[]
for key in ['yu_agent3','yu_agent4']:
 d=Path('data')/key
 def read(p):return json.loads((d/p).read_text('utf8'))
 m=read('run_manifest.json')
 turns=[]
 for file in sorted((d/'agent').glob('turn-*.json'),key=lambda p:int(p.stem.split('-')[-1])):
  x=read(file.relative_to(d))
  y={k:x.get(k) for k in ('turn','status','tool','seconds','tokens','requests')}
  r=x.get('result') or {}
  if isinstance(r,dict):
   if 'excluded_self' in r:y['excluded_self']=len(r['excluded_self'])
   y['readings']=[{k:i.get(k) for k in ('relation','title','status','location','summary','pdf_failure')} for i in r.get('items',[]) if isinstance(i,dict) and i.get('relation')]
  turns.append(y)
 run=dict(batch=key,status=m['status'],ranking='TF-IDF',steps=turns,profiles={k:v.get('status') for k,v in read('phase1_5/profiles.json').items()})
 if (d/'scholar_results.json').exists():run['exported']=len(read('scholar_results.json'))
 if (d/'ecosystem_status.json').exists():run['ecosystem']=read('ecosystem_status.json')
 run['coverage']={k:m.get(k) for k in ('unique_pdfs','reviewed_citation_paragraphs','citation_relations','unique_citing_papers','attempted','effective_reads','rounds')}
 runs.append(run)
 print(key,run['status'],len(turns),run.get('exported'),[(y['turn'],len(y['readings'])) for y in turns if y.get('readings')])
Path('data/yu_study/agent_runs.json').write_text(json.dumps(runs,ensure_ascii=False,indent=1),'utf8')

