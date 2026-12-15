"""Shared-cache reading with an optional Stage 4 bounded investigation policy."""
import argparse,asyncio,json,hashlib
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.read_fulltext import read,write,analysis_config
from citationclaw.app.config_manager import ConfigManager
from citationclaw.core.shared_cache import SharedCache
from citationclaw.core.resource_metrics import ResourceMetrics
from citationclaw.core.lazy_reading import LazyReadingSession,DEFAULT_CACHE_ROOT
from citationclaw.core.fulltext_manager import FullTextManager
from citationclaw.core.document_schema import now
from citationclaw.skills.base import SkillContext
from citationclaw.skills.phase4_citation_extract import CitationExtractSkill


async def execute(args,output):
    target=read(args.target_metadata)
    if not target.get('canonical_paper_id'):
        raise ValueError('Target requires an explicit canonical_paper_id; titles are not cache identities')
    config=analysis_config() if args.analyze else ConfigManager().get()
    config=config.model_copy(update={'fulltext_enabled':True,'lazy_fulltext':True,'cache_root':str(args.cache_root),
        'cache_enabled':not args.no_cache,'fulltext_budget':args.fulltext_budget,'reading_budget':args.reading_budget,
        'analysis_version_tag':args.analysis_version,
        **{k:v for k,v in vars(args).items() if k.startswith('agent_') and v is not None},
        **{k:getattr(args,k) for k in ('refresh_metadata','refresh_sources','refresh_documents','refresh_evidence')},
        **({'openai_api_key':'','light_api_key':''} if not args.analyze else {})})
    config=type(config).model_validate(config.model_dump())
    rows,materials=[],{}
    if args.local_manifest:
        for item in read(args.local_manifest):
            if item.get('data_kind') not in {'offline_fixture','cached_real_replay','live_acquired_replay'}:raise ValueError('Local material requires an explicit data_kind')
            c=item['candidate'];identity=item['identity']
            path=Path(item['path'])
            if not path.is_absolute():path=args.local_manifest.resolve().parent/path
            materials[c['source_id']]={'path':str(path.resolve()),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'retrieved_at':item.get('retrieved_at')}
            rows.append({'PaperIdentity':identity,'SourceCandidates':[c],'PaperVersions':item.get('versions',[]),'data_kind':item['data_kind'],'local_replay_only':True,
                **{k:item[k] for k in ('Citation_Source','database_sources','Fulltext_Metadata','database_contexts','citation_edge_proof') if k in item}})
    else:
        identities=read(args.discovery_dir/'paper_identities.jsonl')
        candidates=read(args.discovery_dir/'fulltext_candidates.jsonl')
        versions=read(args.discovery_dir/'paper_versions.jsonl')
        for identity in identities:
            rows.append({'PaperIdentity':identity,'data_kind':'stage1_discovery_input','SourceCandidates':[c for c in candidates if c['canonical_paper_id']==identity['canonical_paper_id']],
                'PaperVersions':[v for v in versions if v['canonical_paper_id']==identity['canonical_paper_id']]})
    grouped={}
    for row in rows:
        key=row['PaperIdentity']['canonical_paper_id']
        if key in grouped:
            grouped[key]['SourceCandidates'].extend(row['SourceCandidates'])
            grouped[key]['PaperVersions'].extend(row.get('PaperVersions',[]))
        else:grouped[key]=row
    rows=list(grouped.values())
    for row in rows:
        identity=row['PaperIdentity']
        row.update(Paper_Title=identity['title'],Citing_Paper_ID=identity['canonical_paper_id'],canonical_citing_paper_id=identity['canonical_paper_id'],
            Target_Paper_ID=target['canonical_paper_id'],Citing_Paper=target['title'],Target_Metadata=target)
    write(output/'input_records.jsonl',rows)
    metrics=ResourceMetrics();cache=SharedCache(args.cache_root,enabled=not args.no_cache)
    manager=FullTextManager(shared_cache=cache,metrics=metrics,local_materials=materials,output_dir=output,
        refresh_documents=args.refresh_documents,parser_versions={kind:args.parser_version for kind in ('html','tei_xml','pdf')},
        api_key=config.openalex_api_key or None,content_budget_usd=args.content_budget_usd)
    session=LazyReadingSession(config,output,cache=cache,manager=manager,metrics=metrics)
    ctx=SkillContext(config,lambda message:print(message,flush=True))
    result=await CitationExtractSkill().run(ctx,input_file=output/'input_records.jsonl',output_file=output/'citation_analysis.jsonl',
        target_title=target['title'],reading_session=session,relation_limit=args.relation_limit)
    write(output/'unified_documents.jsonl',read(output/'citation_analysis.unified_documents.jsonl'))
    write(output/'citation_evidence.jsonl',read(result.data['citation_evidence_file']))
    return result.data


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--local-manifest',type=Path);mode.add_argument('--discovery-dir',type=Path)
    p.add_argument('--target-metadata',type=Path,required=True)
    p.add_argument('--output-dir',type=Path,required=True)
    p.add_argument('--cache-root',type=Path,default=DEFAULT_CACHE_ROOT)
    p.add_argument('--no-cache',action='store_true')
    for scope in ('metadata','sources','documents','evidence'):p.add_argument('--refresh-'+scope,action='store_true')
    p.add_argument('--fulltext-budget',type=int,default=12)
    p.add_argument('--reading-budget',type=int,default=8000)
    p.add_argument('--relation-limit',type=int,default=0)
    p.add_argument('--parser-version',default='')
    p.add_argument('--analysis-version',default='')
    p.add_argument('--content-budget-usd',type=float,default=0)
    p.add_argument('--analyze',action='store_true',help='Explicitly call configured real LLM; otherwise read/locate only')
    from citationclaw.core.agent_cli import add_agent_arguments
    add_agent_arguments(p)
    p.add_argument('--agent-first-http-timeout-seconds',type=float,help='Controlled test only: cap the first source attempt')
    p.add_argument('--community',action='store_true',help='Write an independent GitHub repository report')
    p.add_argument('--community-projects',type=Path,help='JSON with manually reviewed paper/repository links')
    p.add_argument('--github-budget',type=int,default=0,help='Public API requests, zero means cache only')
    args=p.parse_args(argv)
    if not 0 <= args.github_budget <= 100 or ((args.github_budget or args.community_projects) and not args.community):
        p.error('Use --community with a GitHub request budget from 0 to 100')
    if not 0<=args.fulltext_budget<=500 or not 100<=args.reading_budget<=100000 or args.relation_limit<0:p.error('Invalid scope/reading budget')
    output=args.output_dir.resolve();output.mkdir(parents=True,exist_ok=False)
    manifest={'stage':4 if args.agent_enabled else 3,'started_at':now(),'status':'started','input_kind':'local_replay' if args.local_manifest else 'stage1_discovery','model_requested':args.analyze}
    if args.agent_first_http_timeout_seconds is not None:
        manifest.update(controlled_first_timeout_seconds=args.agent_first_http_timeout_seconds)
    write(output/'started_manifest.jsonl',[manifest])
    try:
        manifest['result']=asyncio.run(execute(args,output))
        manifest['status']='completed_pending_review' if not args.analyze else 'completed_check_evidence_status'
        if args.agent_enabled:
            statuses=manifest['result'].get('status_counts',{})
            manifest['status']='completed_with_unresolved_relations' if any(not s.startswith('verified_') for s in statuses) else 'completed_verified_relations'
        if args.community:
            # Run after citation coverage has been finalized. GitHub failures are independent.
            try:
                from scripts.run_community import load_documents, read_list
                from citationclaw.core.community_report import generate
                manifest['community'] = generate(
                    load_documents(output), read_list(args.community_projects), output/'community',
                    SharedCache(args.cache_root, enabled=not args.no_cache),
                    live=args.github_budget > 0, budget=args.github_budget)
                manifest['community']['report'] = str(output/'community/community.html')
            except Exception as exc:
                manifest['community'] = {'status': 'failed', 'error_type': type(exc).__name__}
        return 0
    except Exception as error:
        from citationclaw.core.evidence_audit import error_record
        manifest.update(status='failed',error=error_record(error));return 2
    finally:
        manifest['finished_at']=now();write(output/'run_manifest.jsonl',[manifest]);print(json.dumps(manifest,ensure_ascii=False),flush=True)


if __name__=='__main__':raise SystemExit(main())
