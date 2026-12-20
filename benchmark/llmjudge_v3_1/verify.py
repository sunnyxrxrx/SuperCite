import tempfile,copy,sys
from pathlib import Path
from html.parser import HTMLParser
import judge31 as j,course31 as c,llmjudge_v2 as v
import xml.etree.ElementTree as ET
class Check(HTMLParser):
 def __init__(self):
  super().__init__()
  self.ids=[];self.targets=[]
 def handle_starttag(self,t,at):
  a=dict(at)
  if 'id' in a:self.ids.append(a['id'])
  if a.get('href','').startswith('#'):self.targets.append(a['href'][1:])
for tag,inp in zip(['scholar','seed'],sys.argv[1:],strict=True):
 p=j.read(Path(inp));meta=v.load('records/'+tag+'.json')
 base=meta['facts'];a=meta['review']
 with tempfile.TemporaryDirectory() as f:
  d=Path(f)/'new'
  assert j.run(Path(inp),Path('records/'+tag+'.json'),d)==0
  for x in d.iterdir():assert x.read_bytes()==(Path(tag)/x.name).read_bytes()
  page=(d/'report.html').read_text()
  assert all(x not in page for x in ('严格版','78 / 100','分数对照','分差','双量表'))
  h=Check();h.feed(page);assert set(h.targets)<=set(h.ids) and len(h.ids)==len(set(h.ids))
  assert len([i for i in h.ids if i.startswith('ev-')])==len(p['evidence'])
  ET.fromstring('<svg'+page.split('<svg')[1].split('</svg>')[0]+'</svg>')
  assert len(a['review']['checks'])==6 and sum(map(len,a['review']['checks'].values()))==30
  for val in [False,1.1,0.05,-0.1,0.86,None]+[i/10 for i in range(11)]:
   obj=copy.deepcopy(a['review']);obj['checks']['support'][0]['value']=val
   try:c.evaluate(p,base,c.bind(p,base,obj,'validation'))
   except ValueError:assert type(val)!=float or val not in [i/10 for i in range(11)]
   else:assert type(val)==float and val in [i/10 for i in range(11)]
 print('OK • replay, step, links, SVG, scope')
