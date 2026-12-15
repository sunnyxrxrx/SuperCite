"""Optional Stage 4 layer inside the existing Phase 4 skill and Phase 5 outputs."""
import copy,json
from pathlib import Path
from citationclaw.skills.base import SkillResult
from citationclaw.core.lazy_reading import LazyReadingSession,plan_relations
from citationclaw.core.investigation_state import new_state
from citationclaw.core.agent_runner import InvestigationRunner
from citationclaw.core.citation_identity import relation_key
from citationclaw.core.document_schema import sanitize_metadata
from citationclaw.core.evidence_audit import error_record
from citationclaw.core.investigation_report import coverage,write_report

def write_lines(path,rows):
    with Path(path).open('w',encoding='utf-8') as stream:
        for row in rows:stream.write(json.dumps(sanitize_metadata(row),ensure_ascii=False)+'\n')

async def run_agent(skill,ctx,kwargs):
    output=Path(kwargs['output_file']);folder=output.parent;folder.mkdir(parents=True,exist_ok=True)
    session=kwargs.get('reading_session') or LazyReadingSession(ctx.config,folder,
        metrics=ctx.extras.get('resource_metrics'),cache=ctx.extras.get('shared_cache'))
    inner=getattr(session.manager.fetcher,'inner',session.manager.fetcher)
    inner.max_requests=ctx.config.agent_http_request_budget
    rows=skill._read_jsonl(Path(kwargs['input_file']))
    session.plan=plan_relations(rows,fulltext_budget=ctx.config.fulltext_budget,relation_limit=kwargs.get('relation_limit',0))
    states,decisions,tools,models,results,docs,identities,versions,sources,rawmeta=[],[],[],[],[],{},{},{},{},[]
    session.metrics.llm_call_limit=ctx.config.agent_task_model_budget
    task_budget={'models_remaining':max(0,ctx.config.agent_task_model_budget-session.metrics.counts['llm_call_count'])}
    try:
        for index,paper in enumerate(rows):
            target=paper.get('Target_Metadata') or (kwargs.get('target_metadata_map') or {}).get(paper.get('Target_Paper_ID')) or {}
            target={'title':paper.get('Citing_Paper') or kwargs.get('target_title',''),**target}
            target.setdefault('canonical_paper_id',paper.get('Target_Paper_ID'))
            citing=paper.get('canonical_citing_paper_id') or paper.get('Citing_Paper_ID')
            if not session.plan[index]['selected']:
                state=new_state(target.get('canonical_paper_id') or 'unresolved_target',citing or 'unresolved_citing',relation_key(paper),ctx.config,str(folder.resolve()))
                state.investigation_status='not_checked';state.stop_reason=session.plan[index]['reason']
                runner=None
            else:
                runner=None
                try:
                    runner=InvestigationRunner(skill,ctx,session,paper,target,policy=kwargs.get('agent_policy'),task_budget=task_budget)
                    state=await runner.run()
                except Exception as error:
                    state=runner.finish('unexpected_investigation_error','ambiguous') if runner else new_state(target.get('canonical_paper_id') or 'unresolved_target',citing or 'unresolved_citing',relation_key(paper),ctx.config,str(folder.resolve()))
                    state.investigation_status='ambiguous';state.stop_reason=state.stop_reason or 'invalid_relation_or_identity_input'
                    state.unresolved_questions.append(error_record(error,ctx.config.effective_light_api_key())['message'])
            states.append(state.to_dict())
            if runner:
                decisions.extend(runner.decisions);tools.extend(runner.tool_events);models.extend(runner.model_events)
                identity=runner.tools.identity;identities[identity.canonical_paper_id]=identity.to_dict()
                versions.update({v.version_id:v.to_dict() for v in runner.tools.versions});sources.update({c.source_id:c.to_dict() for c in runner.tools.sources});rawmeta.extend(runner.tools.raw_metadata)
                if runner.tools.doc:docs[runner.tools.doc.document_id]=runner.tools.doc
                session.plan[index]['fulltext_checked']='locate_citation' in runner.tools.actions_done
            evidence=state.accepted_evidence
            paper.update(Investigation_ID=state.investigation_id,Investigation_Status=state.investigation_status,Evidence_Grade=state.evidence_grade,
                Citation_Evidence_Status=state.investigation_status,Citation_Descriptions=evidence,Citation_Evidence=state.citation_candidates,
                Fulltext_Review_Status='checked' if session.plan[index]['fulltext_checked'] else 'not_checked',
                Fulltext_Exclusion_Reason=state.stop_reason if state.investigation_status=='not_checked' else None,
                Citing_Description='\n'.join(skill._format_output(e) for e in evidence) or '引用用途未知；'+str(state.stop_reason),
                citing_desc_source=runner.tools.doc.source_type if runner and runner.tools.doc else 'unavailable',
                Agent_Stop_Reason=state.stop_reason,Analysis_Version=runner.last_analysis_version if runner else None)
            if runner and runner.tools.doc:
                doc=runner.tools.doc
                paper.update(document_id=doc.document_id,source_type=doc.source_type,source_url=doc.source_url,version_id=doc.version_id,content_hash=doc.content_hash,
                    UnifiedDocument_ID=doc.document_id,UnifiedDocumentRef={'index_path':str(output.with_name(output.stem+'.unified_documents.jsonl').resolve()),'document_id':doc.document_id,'content_hash':doc.content_hash})
            results.append(paper)
            # Checkpoint independent states/decisions after every relation, including failures.
            write_lines(folder/'investigations.jsonl',states);write_lines(folder/'decision_log.jsonl',decisions)
            write_lines(folder/'agent_tool_results.jsonl',tools);write_lines(folder/'agent_model_events.jsonl',models)
        evidence=[e for s in states for e in s['accepted_evidence']]
        write_lines(output,results)
        index=output.with_name(output.stem+'.unified_documents.jsonl');write_lines(index,[d.to_dict() for d in docs.values()])
        flat=output.with_name(output.stem+'.citation_evidence.jsonl');write_lines(flat,evidence)
        sidecar=output.with_suffix('.evidence.jsonl');write_lines(sidecar,[{'relation_id':s['relation_id'],'status':s['investigation_status'],'paragraphs':s['accepted_evidence'],'contexts':s['citation_candidates'],'evidence_grade':s['evidence_grade']} for s in states])
        for name,values in [('paper_identities.jsonl',identities.values()),('paper_versions.jsonl',versions.values()),('fulltext_candidates.jsonl',sources.values()),('agent_raw_metadata.jsonl',rawmeta)]:write_lines(folder/name,values)
        stats=coverage(rows,states,decisions,list(docs.values()))
        (folder/'coverage_metrics.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2),encoding='utf-8')
        write_report(folder/'scholar_agent_report.html',states,decisions,stats,session.metrics.snapshot(),session.cache.metrics())
        return SkillResult(skill.name,{'output_file':str(output),'evidence_file':str(sidecar),'citation_evidence_file':str(flat),
            'agent_report_file':str(folder/'scholar_agent_report.html'),'total':len(rows),'extracted':sum(bool(s['accepted_evidence']) for s in states),
            'model_failed':sum(s['investigation_status']=='model_failed' for s in states),'no_context':sum(s['investigation_status']=='citation_not_located' for s in states),
            'model_not_configured':sum(s['investigation_status']=='model_not_configured' for s in states),
            'document_missing':sum(not s['document_history'] and s['investigation_status']!='not_checked' for s in states),**stats})
    finally:
        try:session.save(session.plan)
        finally:await session.close()
