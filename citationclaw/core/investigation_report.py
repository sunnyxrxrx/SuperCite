"""Deterministic Phase 5 supplement including failed and unprocessed relations."""
from collections import Counter
from pathlib import Path
import html,json
from citationclaw.core.document_schema import safe_url

def read_jsonl(path):
    p=Path(path)
    return [json.loads(l) for l in p.read_text(encoding='utf-8-sig').split('\n') if l.strip()] if p.exists() else []

def coverage(rows,states,decisions,documents):
    statuses=Counter(s['investigation_status'] for s in states)
    selected=[s for s in states if s['investigation_status']!='not_checked']
    acquired=[s for s in selected if s['document_history']]
    reviewed={d['investigation_id'] for d in decisions if d['tool_name']=='locate_citation' and d['result_status']=='ok'}
    evidence=[e for s in states for e in s['accepted_evidence'] if e.get('evidence_grade')=='A']
    sources=Counter(d.source_type for d in documents)
    for s in selected:
        if not s['document_history']:sources['database_fragment' if s['evidence_grade']=='B' else 'fulltext_unavailable']+=1
    followup_names={'search_metadata','fetch_fulltext','expand_context','get_section','get_table','get_neighbor_paragraphs'}
    autonomous=[d for d in decisions if d['decision_source']=='llm_decision' and d.get('decision_execution_kind')=='configured_model_api' and d['selected_action'] in followup_names]
    simulated=[d for d in decisions if d.get('decision_execution_kind')=='mock_model_fixture' and d['selected_action'] in followup_names]
    def successful_recovery(d):
        document=d['tool_result_summary'].get('document') or {}
        return d['selected_action']=='fetch_fulltext' and document.get('identity_status')=='matched' and document.get('target_citation_found') and bool(d['observation']['state']['attempted_sources'])
    recovered={d['investigation_id'] for d in autonomous if successful_recovery(d)}
    fixed_recovered={d['investigation_id'] for d in decisions if d['decision_source']=='fixed_rule' and successful_recovery(d)}
    return {'candidate_records':len(rows),'independent_citing_papers':len({r.get('canonical_citing_paper_id') or r.get('Citing_Paper_ID') for r in rows}-{None,''}),
        'citation_relations':len({s['relation_id'] for s in states}),'selected_relations':len(selected),'actually_reviewed_relations':len(reviewed),
        'fulltext_obtained_relations':len(acquired),'unique_fulltext_documents':len({d.document_id for d in documents}),
        'verified_relations':sum(any(e.get('evidence_grade')=='A' for e in s['accepted_evidence']) for s in states),
        'verified_evidence_count':len(evidence),'substantive_evidence_count':sum(bool(e.get('include_in_substantive_findings')) for e in evidence),
        'fulltext_unavailable_relations':sum(not s['document_history'] for s in selected),'source_counts':dict(sources),'status_counts':dict(statuses),
        'autonomous_followup_count':len(autonomous),'autonomous_source_recovery_successes':len(recovered),
        'simulated_followup_count':len(simulated),'fixed_rule_source_recovery_successes':len(fixed_recovered),
        'verified_autonomous_recovery_relations':sum(s['investigation_id'] in recovered and any(e.get('evidence_grade')=='A' for e in s['accepted_evidence']) for s in states),
        'fulltext_coverage':len(acquired)/len(selected) if selected else None,
        'coverage_denominator':'selected unique relation records; candidate_records includes excluded/duplicate inputs; source_counts uses unique used documents plus no-document relations',
        'data_kind_counts':dict(Counter(r.get('data_kind','unspecified_input') for r in rows))}

def render_section(states,decisions,stats,metrics=None,cache_metrics=None):
    esc=lambda v:html.escape(str(v if v is not None else 'unknown'))
    def link(url):
        clean=safe_url(url)
        return f'<a href="{esc(clean)}" rel="noopener noreferrer">{esc(clean)}</a>' if clean else 'unknown'
    parts=['<section id="citationclaw-agent-audit"><h2>全文与智能体调查审计</h2>',
        '<p>证据等级 A—D 为本系统内部核查规则；材料不足、模型失败或预算耗尽均不表示没有学术影响。模拟与真实材料按运行输入标记区分。</p>',
        '<h3>覆盖率及资源口径</h3><pre>'+esc(json.dumps(stats,ensure_ascii=False,indent=2))+'</pre>']
    if any(s.get('data_kind','').startswith('offline_') for s in states) or any(d.get('decision_execution_kind')=='mock_model_fixture' for d in decisions):
        parts.insert(1,'<p><strong>工程测试/故障注入：含合成论文或模拟模型，不能作为真实课程案例或学术结论。</strong></p>')
    elif any(s.get('data_kind')=='cached_real_replay' for s in states):
        parts.insert(1,'<p><strong>历史真实材料回放：不代表本轮重新联网取得全文；用途是否已核验请查看各关系状态。</strong></p>')
    parts.append('<h3>全部引用关系（含未完成）</h3><table><tr><th>关系</th><th>状态/等级</th><th>获取路径与版本</th><th>证据及限制</th></tr>')
    for s in states:
        path='<br>'.join(esc(a['source_id'])+': '+esc(a['status'])+' '+link(a.get('url')) for a in s['attempted_sources']) or '未获取'
        quote=[]
        for e in s['accepted_evidence']+s['rejected_evidence']:
            quote.append('<blockquote>'+esc(e.get('original_quote'))+'</blockquote>'+esc(e.get('purpose'))+' / '+esc(e.get('sentiment'))+' / '+esc(e.get('evidence_grade'))+
                '<br>'+esc(e.get('section'))+' / '+esc(e.get('paragraph_id') or e.get('table_id'))+' / page '+esc(e.get('page_number'))+
                '<br>version '+esc(e.get('version_id'))+' '+link(e.get('source_url'))+'<br>'+esc(e.get('exclusion_reason')))
        notes='; '.join(s.get('unresolved_questions',[]))+'; '+str(s.get('stop_reason') or '')
        parts.append('<tr><td>'+esc(s['relation_id'])+'</td><td>'+esc(s['investigation_status'])+' / '+esc(s['evidence_grade'])+'</td><td>'+path+'<br>'+esc(s['current_document_version'])+'</td><td>'+'<hr>'.join(quote)+'<p>'+esc(notes)+'</p></td></tr>')
    parts.append('</table><h3>实际决策轨迹</h3><table><tr><th>触发/关系</th><th>来源/动作</th><th>简短依据/真实结果</th><th>剩余预算/停止原因</th></tr>')
    for d in decisions:
        parts.append('<tr><td>'+esc(d['relation_id'])+'<br>'+esc(d['trigger_type'])+'</td><td>'+esc(d['decision_source'])+'<br>'+esc(d['tool_name'])+'</td><td>'+esc(d['decision_rationale_summary'])+'<br>'+esc(json.dumps(d['tool_result_summary'],ensure_ascii=False))+'</td><td>'+esc(json.dumps(d['remaining_budget'],ensure_ascii=False))+'<br>'+esc(d.get('stop_reason'))+'</td></tr>')
    parts.append('</table><h3>资源及缓存</h3><pre>'+esc(json.dumps({'acquisition_metrics':metrics,'cache_metrics':cache_metrics},ensure_ascii=False,indent=2))+'</pre></section>')
    return ''.join(parts)

def write_report(path,states,decisions,stats,metrics,cache_metrics):
    section=render_section(states,decisions,stats,metrics,cache_metrics)
    Path(path).write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>CitationClaw 调查报告</title><body><h1>CitationClaw 学术引用调查</h1>'+section+'</body></html>',encoding='utf-8')

def supplement_dashboard(output_html):
    path=Path(output_html);folder=path.parent
    states=read_jsonl(folder/'investigations.jsonl')
    if not states:return
    load=lambda n:json.loads((folder/n).read_text(encoding='utf-8')) if (folder/n).exists() else None
    section=render_section(states,read_jsonl(folder/'decision_log.jsonl'),load('coverage_metrics.json'),load('acquisition_metrics.json'),load('cache_metrics.json'))
    content=path.read_text(encoding='utf-8')
    if 'id="citationclaw-agent-audit"' not in content:path.write_text(content.replace('</body>',section+'</body>') if '</body>' in content else content+section,encoding='utf-8')
