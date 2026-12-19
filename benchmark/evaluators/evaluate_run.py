"""Evaluate a sealed normalized submission using a separate reviewer-controlled JSON packet."""
import argparse
import hashlib
import json
from pathlib import Path
from .metric_registry import VERSION
from .objective_metrics import evaluate
from .score_smoke import PRIVATE,read,rows,require,digest
from .evidence_verifier import tei_passage, EvidenceVerifier


def trusted_audit(path):
    path=path.resolve()
    require(path.is_relative_to(PRIVATE.resolve()),'audit must be evaluator-owned')
    data=read(path)
    require(data.get('method')=='human_verified' and data.get('reviewer'),'independent reviewer required')
    verifier=EvidenceVerifier(aliases=data.get('aliases'))
    for field in ('records','observations'):
        if field not in data:
            continue
        indexed={}
        for item in data[field]:
            pair=verifier.pair(item)
            require(all(pair) and pair not in indexed,'ambiguous paper pair')
            if field=='observations':
                indexed[pair]=item['artifacts']
                continue
            for passage in item.get('passages',[]):
                if 'tei_file' in passage:
                    f=(path.parent/passage['tei_file']).resolve()
                    require(f.is_relative_to(PRIVATE.resolve()),'document boundary')
                    passage['text']=tei_passage(f,item['document_hash'],passage['ordinal'])
                require(passage.get('text') and passage.get('location') and item.get('source_url'),
                        'missing independent passage provenance')
            indexed[pair]=item
        data[field]=indexed
    return data


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('run',type=Path,help='sealed run directory containing normalized/')
    parser.add_argument('audit',type=Path)
    parser.add_argument('out',type=Path)
    parser.add_argument('--experimental',action='store_true')
    args=parser.parse_args()
    root=args.run.resolve()
    out=args.out.resolve()
    require(out.is_relative_to(PRIVATE.resolve()) and not out.is_relative_to(root),'private output required')
    require(not args.audit.resolve().is_relative_to(root),'review cannot come from competitor')
    n=root/'normalized'
    packet=root/'workspace/public.json'
    report=n/'report.md'
    files=[packet,*[n/name for name in ('run_manifest.json','representatives.json','relations.jsonl',
                                       'evidence.jsonl','usage.json','report.md')]]
    require(all(p.resolve().is_relative_to(root) and not p.is_symlink() for p in files),'link rejected')
    data=trusted_audit(args.audit)
    hashes={str(p.relative_to(root)):digest(p) for p in files if p.exists()}
    require(data['input_hashes']==hashes,'audit bound to different submission')
    task = read(packet)
    m,e,c=evaluate(task,read(n/'run_manifest.json'),read(n/'representatives.json'),
        rows(n/'relations.jsonl'),rows(n/'evidence.jsonl'),report.read_text(encoding='utf8') if report.exists()
        else '',read(n/'usage.json'),data,args.experimental)
    out.mkdir(parents=True,exist_ok=False)
    (out/'objective_metrics.json').write_bytes(json.dumps(dict(version=VERSION,metrics=m,inputs=hashes,
        task_sha256=hashlib.sha256(json.dumps(task,ensure_ascii=False,sort_keys=True).encode()).hexdigest(),
        audit_hash=digest(args.audit)),ensure_ascii=False,indent=2).encode())
    for name,items in [('claim',c),('evidence',e)]:
        (out/(name+'_verification.jsonl')).write_bytes(b''.join((json.dumps(r,ensure_ascii=False)+'\n').encode()
                                                              for r in items))


if __name__=='__main__':
    main()
