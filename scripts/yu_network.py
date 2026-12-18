import requests,json,time,sys,datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
D=Path(sys.argv[1])
D.mkdir(parents=True,exist_ok=False)
def save(name,obj):
 (D/name).write_text(json.dumps(obj,ensure_ascii=False,indent=1),encoding='utf8')
ids=['W2515753980','W3010925296','W4412945617']
log=[]
def collect(key,fil):
 rows=[]
 for page in range(1,31):
  for attempt in range(3):
   try:
    r=requests.get('https://api.openalex.org/works',params={'filter':fil,'select':'id,title,doi,publication_year,cited_by_count,authorships,best_oa_location,is_retracted','sort':'cited_by_count:desc','per_page':100,'page':page},timeout=35)
    r.raise_for_status()
    d=r.json()
    break
   except Exception as e:
    log.append([key,page,str(e)[:200]])
    time.sleep(3)
  else: break
  log.append([datetime.datetime.now().isoformat(),r.url,d['meta']['count'],len(d['results'])])
  for w in d['results']:
   w['authors']={a['author']['id'].split('/')[-1]:a['author']['display_name'] for a in w.pop('authorships') if a['author']['id']}
   w['pdf']=(w.pop('best_oa_location') or {}).get('pdf_url')
   w['id']=w['id'].split('/')[-1]
   rows.append(w)
  save(key+'.json',rows)
  if len(rows)>=d['meta']['count'] or not d['results']:break
 save('requests.json',log)
 print(key,len(rows),flush=True)
collect('publications','author.id:A5043098653')
for key in ids:collect(key,'cites:'+key)
