"""Stage 4 acceptance. Cached citation edges, fresh full text and real model only with --live."""
import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.discover_sources import main as discover
from scripts.run_cached_study import main as investigate
from scripts.read_fulltext import analysis_config

TARGET = ROOT/'docs/upgrade_records/stage2_20261212/target_f5.json'
def read(path):
    return json.loads(path.read_bytes())

def lines(path):
    return [json.loads(x) for x in path.read_bytes().splitlines() if x.strip()] if path.exists() else []

def save(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')

def sample(metadata):
    target='https://openalex.org/'+read(TARGET)['openalex_id']
    seen=set()
    works=[]
    for w in read(metadata)['results']:
        doi=(w.get('doi') or '').lower()
        if target in w.get('referenced_works',[]) and '10.48550/arxiv.' in doi and doi not in seen:
            works.append(w)
            seen.add(doi)
    works.sort(key=lambda w:not w['id'].endswith('/W4405433404'))
    return works[:10]

def prepare(w, folder, live, retry=False, metadata_from=None):
    seed=folder/'seed.json'
    save(seed,[{'provider':'openalex','record':w}])
    d=folder/'discovery'
    args=['--input',str(seed),'--data-kind','cached_metadata_replay','--output-dir',str(d)]
    if metadata_from:
        previous=metadata_from/folder.name
        manifest=read(previous/'discovery/run_manifest.json')
        collected=previous/'discovery/collected_records.jsonl'
        if (manifest.get('status')!='complete' or read(previous/'seed.json')!=read(seed)
                or not any(x.get('provider')=='openalex' and x.get('record',{}).get('id')==w['id']
                           for x in lines(collected))):
            raise ValueError('Prior discovery incomplete or seed mismatch')
        args[1]=str(collected)
    elif live:
        args+=['--online','--supplement','arxiv','--timeout','60' if retry else '20','--request-budget','1']
    discover(args)
    ids=lines(d/'paper_identities.jsonl')
    if len(ids)!=1 or ids[0].get('openalex_id','').split('/')[-1]!=w['id'].split('/')[-1]:
        raise ValueError('Ambiguous or mismatched OpenAlex identity')
    return d

def audit(folder):
    states=lines(folder/'investigations.jsonl')
    if len(states)!=1:raise ValueError('Expected exactly one investigation')
    s=states[0]
    decisions=lines(folder/'decision_log.jsonl')
    metrics=read(folder/'acquisition_metrics.json')
    evidence=[e for e in lines(folder/'citation_evidence.jsonl') if e.get('evidence_grade')=='A' and e.get('verification_status')=='verified' and e.get('original_quote')]
    attempts=s['attempted_sources']
    docs={d['tool_arguments_redacted'].get('source_id'):d['tool_result_summary'].get('document') or {} for d in decisions
         if d['decision_source']=='llm_decision' and d.get('decision_execution_kind')=='configured_model_api'
         and d['selected_action']=='fetch_fulltext' and d['result_status']=='ok'}
    requests=[e.get('url') for e in lines(folder/'fulltext_acquisition_log.jsonl') if e.get('event')=='document_request']
    requested=set(requests)
    recovered=False
    failures=[]
    for i,a in enumerate(attempts):
        if a['status']=='failed':
            failures.extend(x['status'] for x in a['attempts'])
            continue
        doc=docs.get(a['source_id'],{})
        if not doc.get('target_citation_found') or doc.get('identity_status')!='matched' or a['url'] not in requested:continue
        if not any(b['status']=='failed' and b['url'] in requested and b['url']!=a['url'] for b in attempts[:i]):continue
        if doc.get('content_hash') and any(e.get('source_url')==doc.get('source_url') and
            e.get('content_hash')==doc['content_hash'] and e.get('relation_id')==s['relation_id'] for e in evidence):
            recovered=True
    return dict(status=s['investigation_status'],stop=s['stop_reason'],attempts=len(attempts),
        http_requests=len(requests),http_urls=' -> '.join(requests),
        first_status=attempts[0]['status'] if attempts else 'none',
        sources=' -> '.join(a['url'] for a in attempts),
        failures=','.join(failures),verified=len(evidence),recovered=recovered,
        model_calls=metrics['llm_call_count'],bytes=metrics['transferred_bytes'],
        loaded=bool(s['document_history']),version_verified=s['version_verified'])

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['drill','batch','single','retry'])
    p.add_argument('--metadata',type=Path,required=True,help='OpenAlex works JSON with results citing F5-TTS')
    p.add_argument('--baseline',type=Path,help='Original live batch directory for retry')
    p.add_argument('--work',nargs='+',help='Restrict retry to these unverified OpenAlex IDs')
    p.add_argument('--metadata-from',type=Path,help='Reuse completed Stage 1 metadata from a previous batch directory')
    p.add_argument('--live',action='store_true',help='Enable network and paid model requests')
    a=p.parse_args()
    if a.live and not analysis_config().effective_light_api_key():p.error('No model credential configured')
    retry=a.mode=='retry'
    if a.work and not retry:p.error('--work requires retry')
    if a.metadata_from and not retry:p.error('--metadata-from requires retry')
    if retry and not a.baseline:p.error('retry requires --baseline')
    works=sample(a.metadata)[:10 if a.mode in ('batch','retry') else 1]
    if not works:p.error('No eligible citing works in metadata')
    if retry:
        prior=read(a.baseline/'summary.json')
        eligible={r['work'] for r in prior if r.get('live') and not r.get('verified')}
        selected=set(a.work or eligible)
        if not selected or not selected<=eligible:p.error('Only unverified live baseline IDs can be retried')
        works=[w for w in works if w['id'].split('/')[-1] in selected]
        if len(works)!=len(selected):p.error('Baseline differs from current sample')
    root=ROOT/'data'/('stage4_'+a.mode+'_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    root.mkdir(parents=True)
    print('OUTPUT',root,flush=True)
    save(root/'plan.json',dict(mode=a.mode,live=a.live,metadata=a.metadata.name,first_timeout=1 if a.mode=='drill' else None,
        target=read(TARGET)['openalex_id'],works=[w['id'] for w in works],model_budget_per_paper=8,
        baseline=str(a.baseline.resolve()) if retry else None,http_seconds=300 if retry else 180,
        metadata_from=str(a.metadata_from.resolve()) if a.metadata_from else None,
        tool_budget=22 if retry else 16,investigation_seconds=600 if retry else 420))
    rows=[]
    for i,w in enumerate(works,1):
        folder=root/w['id'].split('/')[-1]
        folder.mkdir()
        row=dict(work=folder.name,title=w['title'],mode=a.mode,live=a.live)
        print(i,len(works),w['title'],flush=True)
        try:
            d=prepare(w,folder,a.live,retry,a.metadata_from)
            candidates=lines(d/'fulltext_candidates.jsonl')
            if not any(c['source_type']=='html' for c in candidates):raise ValueError('Missing HTML candidate')
            if not a.live:
                row.update(status='prepared',sources=len(candidates))
            else:
                out=folder/'result'
                opts=['--agent','--analyze','--agent-decision-mode','llm','--discovery-dir',str(d),
                     '--target-metadata',str(TARGET),'--cache-root',str(folder/'cache'),'--output-dir',str(out),
                     '--agent-tool-budget','22' if retry else '16',
                     '--agent-source-attempts','4','--agent-http-timeout-seconds','300' if retry else '180',
                     '--agent-time-budget-seconds','600' if retry else '420',
                     '--agent-model-timeout-seconds','60','--agent-task-model-budget','8','--agent-model-budget','8',
                     '--reading-budget','12000','--relation-limit','1','--agent-online-search']
                if a.mode=='drill':opts+=['--agent-first-http-timeout-seconds','1']
                if investigate(opts):raise RuntimeError('Check result/run_manifest.jsonl')
                row.update(audit(out))
        except Exception as exc:
            row.update(status='error',error=type(exc).__name__)
            if isinstance(exc,(ValueError,RuntimeError)):print(str(exc)[:200])
        rows.append(row)
        save(root/'summary.json',rows)
        with (root/'summary.csv').open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
            writer.writeheader()
            writer.writerows(rows)
        print(json.dumps(row,ensure_ascii=False),flush=True)
    print('SUMMARY',root/'summary.csv')
    return int(any(r['status']=='error' for r in rows))

if __name__=='__main__':sys.exit(main())
