import requests,hashlib,json,pymupdf
from pathlib import Path
w=next(x for x in json.load(open('data/yu_study/W4412945617.json',encoding='utf8')) if x['id']=='W4402954014')
r=requests.get(w['pdf'],timeout=15)
r.raise_for_status()
doc=pymupdf.open(stream=r.content,filetype='pdf')
assert 'maskgct' in doc[0].get_text().lower()
print(len(doc),[i+1 for i,p in enumerate(doc) if 'f5-tts' in p.get_text().lower()])
f=Path('data/cache/pdf_cache')/(hashlib.md5(w['doi'].split('org/')[1].encode()).hexdigest()+'.pdf')
if not f.exists():f.write_bytes(r.content)
