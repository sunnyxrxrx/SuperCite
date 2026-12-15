"""Fetch one pinned arXiv HTML with curl. Keep transport and Stage 4 replay separate."""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.validate_stage4 import ROOT, TARGET, lines, save, investigate
from citationclaw.core.document_schema import PaperIdentity, PaperVersion, SourceCandidate
from citationclaw.core.fulltext_manager import validate_document
from citationclaw.core.html_fulltext import HTMLFullTextParser


def select_source(discovery):
    identity, = lines(discovery/'paper_identities.jsonl')
    versions = lines(discovery/'paper_versions.jsonl')
    options = []
    for c in lines(discovery/'fulltext_candidates.jsonl'):
        match = re.fullmatch(r'https://arxiv[.]org/html/([0-9]{4}[.][0-9]{4,5})v([1-9][0-9]*)', c['url'])
        if not match or c['source_type'] != 'html' or c['provider'] != 'arxiv':
            continue
        if match[1] != identity.get('arxiv_id') or c['canonical_paper_id'] != identity['canonical_paper_id']:
            continue
        for v in versions:
            if (v['version_id']==c['version_id'] and v['canonical_paper_id']==identity['canonical_paper_id']
                    and v['external_ids'].get('arxiv')==match[1] and v['version_label']=='v'+match[2]):
                options.append((int(match[2]), c, v))
    if not options:
        raise ValueError('No matching versioned arXiv HTML in discovery')
    _, candidate, version = max(options, key=lambda x:x[0])
    return identity, candidate, version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('discovery',type=Path)
    parser.add_argument('--local-proxy-port',type=int,help='Use a loopback HTTP proxy for the arXiv download only')
    parser.add_argument('--live',action='store_true',help='Enable one public HTML download')
    parser.add_argument('--analyze',action='store_true',help='Use configured model only after successful acquisition')
    args=parser.parse_args()
    if args.local_proxy_port is not None and not 1<=args.local_proxy_port<=65535:
        parser.error('Expected a port from 1 to 65535')
    proxy=f'http://127.0.0.1:{args.local_proxy_port}' if args.local_proxy_port else None
    identity,c,v=select_source(args.discovery)
    print('SOURCE',c['url'],flush=True)
    print('CURL ROUTE',proxy or 'default',flush=True)
    if not args.live:
        return 0
    root=ROOT/'data'/('stage4_transport_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    root.mkdir(parents=True)
    print('OUTPUT',root,flush=True)
    path=root/'document.part'
    fields=['http_code','time_connect','time_appconnect','time_starttransfer','time_total','size_download','content_type']
    cmd=['curl.exe','-q','--silent','--show-error','--fail','--compressed','--proto','=https',
         '--connect-timeout','15','--max-time','120','--max-filesize','20000000',
         '--user-agent','CitationClaw/2.0 (academic research tool)','--output',str(path),
         '--write-out','\n'.join('%{'+k+'}' for k in fields),c['url']]
    if proxy:
        cmd[2:2]=['--proxy',proxy]
    result=subprocess.run(cmd,capture_output=True,text=True,errors='replace',timeout=130)
    info=dict(zip(fields,result.stdout.splitlines()))
    info.update(url=c['url'],requested_proxy=proxy,curl_exit=result.returncode,retrieved_at=datetime.now(timezone.utc).isoformat(),
                decoded_bytes=path.stat().st_size if path.exists() else 0,accepted=False)
    def report():
        save(root/'transport.json',info)
        print(json.dumps(info),flush=True)
    if (result.returncode or info.get('http_code')!='200' or not 0<info['decoded_bytes']<=20000000
            or info.get('content_type','').split(';')[0].lower() not in ('text/html','application/xhtml+xml')):
        report()
        return 1
    data=path.read_bytes()
    source=SourceCandidate(**c)
    doc=HTMLFullTextParser().parse(data,source,encoding='utf-8',retrieved_at=info['retrieved_at'])
    status,reason=validate_document(doc,PaperIdentity(**identity),source,PaperVersion(**v),c['url'])
    info.update(identity=status,reason=reason,parse_status=doc.parse_status,paragraphs=len(doc.paragraphs),
                references=len(doc.references),sha256=hashlib.sha256(data).hexdigest())
    if (status!='matched' or doc.completeness_status!='structurally_complete'
            or b'</html>' not in data[-4096:].lower()):
        report()
        return 1
    html=path.rename(root/'document.html')
    manifest=root/'manifest.json'
    save(manifest,[dict(identity=identity,candidate=c,versions=[v],data_kind='live_acquired_replay',
                        path=html.name,retrieved_at=info['retrieved_at'])])
    info['accepted']=True
    report()
    if args.analyze:
        return investigate(['--agent','--analyze','--agent-decision-mode','llm','--local-manifest',str(manifest),
            '--target-metadata',str(TARGET),'--output-dir',str(root/'result'),'--cache-root',str(root/'cache'),
            '--agent-model-budget','8','--agent-task-model-budget','8','--agent-time-budget-seconds','300',
            '--agent-model-timeout-seconds','60','--reading-budget','12000','--relation-limit','1'])
    return 0


if __name__=='__main__':
    sys.exit(main())
