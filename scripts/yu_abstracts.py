import json,requests,sys
from pathlib import Path
d=Path(sys.argv[1])
r=requests.get('https://api.openalex.org/works',params={'filter':'openalex_id:W2515753980|W3010925296|W4412945617','select':'id,abstract_inverted_index'},timeout=30)
r.raise_for_status()
abstracts={x['id'].split('/')[-1]:' '.join(word for _,word in sorted((i,w) for w,indices in (x['abstract_inverted_index'] or {}).items() for i in indices)) for x in r.json()['results']}
(d/'abstracts.json').write_text(json.dumps(dict(url=r.url,abstracts=abstracts),ensure_ascii=False,indent=1),'utf8')
