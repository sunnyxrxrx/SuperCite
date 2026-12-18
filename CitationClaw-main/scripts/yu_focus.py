import requests,pymupdf,json,re,sys,hashlib,time
from pathlib import Path
D=Path(sys.argv[1])
out=[]
for i in range(3):
 for f,pattern in zip(sorted(D.glob('W*.json')),['very deep convolutional neural networks for noise','margin matters','f5[ –-]?tts']):
  pool=[w for w in json.loads(f.read_text('utf8')) if not w['is_retracted'] and re.match(r'https://(arxiv.org|aclanthology.org|www.isca-archive.org)/',w['pdf'] or '')]
  pool=[w for w in pool if w['id'] in ('W4416526676','W4415250080','W7225150314')]
  if i>=len(pool):continue
  w=pool[i]
  row=dict(target=f.stem,id=w['id'],url=w['pdf'],title=w['title'],hits=[])
  try:
   r=requests.get(w['pdf'],timeout=15)
   r.raise_for_status()
   with pymupdf.open(stream=r.content,filetype='pdf') as doc:
    row.update(pages=len(doc),sha256=hashlib.sha256(r.content).hexdigest())
    for j,p in enumerate(doc):
     s=' '.join(p.get_text().split())
     for m in re.finditer(pattern,s,re.I):
      row['hits'].append([j+1,s[max(0,m.start()-165):m.end()+165]])
      if pattern[0]!='f':
       b=re.findall(r'\[(\d+)\]',s[:m.start()])
       if b:row['possible_number']=b[-1]
    if 'possible_number' in row:
     row['contexts']=[]
     for j,p in enumerate(doc):
      s=' '.join(p.get_text().split())
      for m in re.finditer(r'\['+row['possible_number']+r'\]',s):
       row['contexts'].append([j+1,s[max(0,m.start()-180):m.end()+160]])
  except Exception as e:row['error']=str(e)[:150]
  out.append(row)
  (D/'focused.json').write_text(json.dumps(out,ensure_ascii=False,indent=1),'utf8')
  time.sleep(.65)

