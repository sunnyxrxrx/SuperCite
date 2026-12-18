from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED
import re, json, csv
from html.parser import HTMLParser
class Links(HTMLParser):
 def handle_starttag(self,tag,attrs):
  url=dict(attrs).get('href','')
  if url and not url.startswith(('http','mailto:','#','data:')):
   assert (page.parent/url.split('#')[0]).exists(),url
for page in [Path('data/yu_study/index.html'),Path('data/network_yu/index.html')]:
 Links().feed(page.read_text('utf8'))
records=json.loads(Path('data/yu_study/evidence.json').read_text('utf8'))
assert len(list(csv.DictReader(open('data/yu_study/evidence.csv',encoding='utf-8-sig'))))==len(records)==18
assert len(set(x['evidence_id'] for x in records))==18
secrets=[v.encode() for k,v in json.load(open('../../CitationClaw/config.json',encoding='utf8')).items() if k.endswith('api_key') and isinstance(v,str) and len(v)>8]
with ZipFile('../../CitationClaw-main (2).zip') as base,ZipFile('../../CitationClaw-Yu-merged.zip','w',ZIP_DEFLATED) as z:
 for item in base.infolist():
  if item.is_dir() or item.filename.startswith('CitationClaw-main/data/'):continue
  path=Path(item.filename.split('/',1)[1])
  if path.is_file():z.write(path,item.filename)
  else:z.writestr(item,base.read(item))
 for folder in ['scripts','citationclaw','examples','tests','data/yu_study','data/network_yu','data/yu_agent3/scholar_dashboard.html','data/yu_agent3/investigation.html','data/yu_agent3/ecosystem','RUN_YU.md']:
  root=Path(folder)
  for f in ([root] if root.is_file() else root.rglob('*')):
   name='CitationClaw-main/'+f.as_posix()
   if f.is_file() and '__pycache__' not in name and name not in z.NameToInfo:z.write(f,name)
with ZipFile('../../CitationClaw-Yu-merged.zip') as z:
 assert not z.testzip()
 for name in z.namelist():
  b=z.read(name)
  assert not any(v in b for v in secrets),name
 print(len(z.namelist()),'files, all checks passed')

