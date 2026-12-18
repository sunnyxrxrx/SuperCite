from pathlib import Path
import json,hashlib,requests
d=Path('data/yu_study')
for f in ['focused.json','pdf.json']:
 for p in json.loads((d/f).read_text('utf8')):
  if p['id'] not in ['W3013020904','W4415255153','W4405433404']:continue
  doi=next(x['doi'] for x in json.loads((d/(p['target']+'.json')).read_text('utf8')) if x['id']==p['id']).removeprefix('https://doi.org/')
  r=requests.get(p['url'],timeout=30)
  r.raise_for_status()
  assert hashlib.sha256(r.content).hexdigest()==p['sha256'] and r.content.startswith(b'%PDF')
  dest=Path('data/cache/pdf_cache')/(hashlib.md5(doi.encode()).hexdigest()+'.pdf')
  if not dest.exists():dest.write_bytes(r.content)
  print(doi,len(r.content))

