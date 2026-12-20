const $=s=>document.querySelector(s)
function node(parent,tag,text,cls){
 const e=document.createElement(tag)
 if(cls)e.className=cls
 if(text!=null)e.textContent=text
 parent.append(e)
 return e
}
const show=(e,visible)=>e.hidden=!visible
const labels={running:'调查中',complete:'已完成',paused:'已暂停',partial:'部分完成',failed:'失败',ok:'完成',rejected:'已拒绝',planned:'待调查',active:'调查中',closed:'已结束',pdf_unavailable:'全文不可用',reference_not_found:'未定位引文',located:'已定位',verified:'已核验',pending:'待核实',not_searched:'尚未核验',not_found:'未找到',search_failed:'核验失败'}
const stages={parse:'理解需求',discover:'发现作品',plan:'制定计划',trial:'首轮探索',investigate:'自主调查',summary:'证据综合',report:'生成报告'}
const tools={discover_scholar:'发现候选作品',plan_investigation:'制定全局调查计划',start_work:'采集施引并排序',investigate_papers:'精读施引论文',inspect_candidates:'查看候选',inspect_evidence:'回查证据',review_evidence:'复核引文',verify_scholars:'核验署名学者',close_work:'结束单篇调查',finish_investigation:'结束调查',update_queue:'更新队列',fetch_citations:'采集施引'}
const stop={goals_covered:'目标已有支持',reading_budget_exhausted:'阅读预算耗尽',candidate_pool_exhausted:'候选已耗尽',low_expected_gain:'继续调查的预期收益低'}
let id,run={},state={},filter='',stream,stage,follow=true,seen=0,start=0,elapsed=0,opened,finished=false
const turns=new Map(),passed=new Set(),scroller=$('#scroll')
function fail(e){
 $('#error').textContent=e.message||String(e)
 show($('#error'),true)
 clearTimeout(fail.timer)
 fail.timer=setTimeout(()=>show($('#error'),false),6000)
}
async function api(path='',body){
 const r=await fetch('/api/runs'+path,body?{method:'POST',headers:{'Content-Type':'application/json','X-Workbench':'1'},body:JSON.stringify(body)}:{})
 const data=await r.json()
 if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:'请求失败，请检查配置')
 return data
}
const form=$('form')
for(const [name,title,value] of [['paper_limit','有效精读',50],['attempt_limit','尝试篇数','精读 × 2'],['target_limit','代表作上限',10],['rounds','决策轮次',30],['per_target','每篇施引上限','默认'],['token_limit','Token 上限','不限'],['request_limit','请求上限','不限']]){
 const input=node(node($('.grid'),'label',title),'input')
 Object.assign(input,{name,type:'number',min:1,placeholder:value})
}
$('#example').onclick=()=>form.request.value='调查上海交通大学俞凯 Kai Yu 教授 2020—2026 年的学术影响力，重点关注语音合成方向，寻找方法采用、扩展和明确正面评价证据。'
form.onsubmit=async e=>{
 e.preventDefault()
 const body={request:form.request.value.trim(),read_window_enabled:form.elements.read_window_enabled.checked}
 for(const input of form.querySelectorAll('input[type=number]'))if(input.value)body[input.name]=input.valueAsNumber
 const btn=form.querySelector('[type=submit]')
 btn.disabled=true
 try{location.hash=(await api('',body)).id}catch(e){fail(e)}finally{btn.disabled=false}
}
$('#menu').onclick=()=>$('#sidebar').classList.toggle('show')
$('#drawer').onclick=()=>$('#stats').classList.toggle('show')
$('#new').onclick=()=>{location.hash='new';$('#sidebar').classList.remove('show')}
document.addEventListener('click',e=>{
 if(!e.target.closest('#menu,#sidebar'))$('#sidebar').classList.remove('show')
 if(!e.target.closest('#drawer,#stats'))$('#stats').classList.remove('show')
})
async function historyList(){
 const rows=await api()
 $('#connection').textContent='本地服务已连接'
 const nav=$('nav'),old=nav.scrollTop
 nav.replaceChildren()
 $('#num').textContent=rows.length
 for(const r of rows){
  const b=node(nav,'button',null,r.id===id?'active':'')
  const label=node(b,'strong')
  node(label,'i',null,'dot '+r.status)
  label.append(r.name||'学者调查')
  node(b,'small',new Date(r.created*1000).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'})+' · '+labels[r.status])
  b.onclick=()=>{location.hash=r.id;$('#sidebar').classList.remove('show')}
  if(r.id===id&&run.status&&r.status==='running'&&run.status!=='running'&&!stream){
   run.status='running'
   header()
   connectEvents(id,opened)
  }
 }
 nav.scrollTop=old
 return rows
}
function header(){
 $('#title').textContent=(run.task?.name||run.name||'学者')+' · 引用调查'
 $('#badge').textContent=labels[run.status]||run.status
 $('#badge').className=run.status
 const bar=$('#actions')
 bar.replaceChildren()
 if(run.status==='paused'){
  const btn=node(bar,'button','恢复调查')
  btn.onclick=async()=>{
   btn.disabled=true
   try{await api('/'+id+'/resume',{});openRun(id)}catch(e){fail(e);btn.disabled=false}
  }
 }
 const link=(p,name,label)=>{
  const a=node(p,'a',label)
  a.href='/api/runs/'+id+'/artifacts/'+name
  a.target='_blank';a.rel='noopener'
 }
 if(run.artifacts?.includes('scholar_dashboard.html'))link(bar,'scholar_dashboard.html','查看报告 ↗')
 const outcome=$('#outcome')
 outcome.replaceChildren()
 if(run.status!=='running'){
  node(outcome,'b',run.status==='paused'?'任务暂停，可恢复':stop[run.reason]||labels[run.status])
  if(run.message)node(outcome,'p',run.message)
  for(const gap of state.gaps||[])node(outcome,'p',gap)
  if(run.artifacts?.length){
   const d=fold(outcome,'调查记录与导出文件')
   for(const name of run.artifacts){
    link(node(d,'div'),name,name==='investigation.html'?'离线调查记录':name)
   }
  }
 }
}
function clock(){
 const seconds=Math.round((elapsed+(start?Date.now()-start:0))/1000)
 $('time').textContent=seconds>0?(run.status==='running'?'运行 ':'用时 ')+Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0'):''
}
setInterval(clock,1000)
function phase(k){
 if(k)passed.add(k)
 stage=k
 const p=$('#stages');p.replaceChildren()
 for(const [key,title] of Object.entries(stages)){
  if(p.children.length)node(p,'i')
  const now=key===stage&&!finished
  const s=node(p,'span',null,now?'now':passed.has(key)?'done':'')
  node(s,'em',!now&&passed.has(key)?'✓':Object.keys(stages).indexOf(key)+1)
  s.append(title)
  if(now)p.scrollLeft=s.offsetLeft-p.clientWidth/2
 }
}
function section(title){
 const p=node($('#stats'),'section')
 node(p,'h3',title)
 return p
}
const fmt=n=>n==null?'—':Number(n).toLocaleString('en-US')
function stats(){
 const box=$('#stats'),pos=box.scrollTop
 box.replaceChildren()
 const task=state.task||run.task||{},o=run.options||{}
 let p=section('全局预算')
 function metric(title,value,limit){
  const row=node(p,'div',title,'metric')
  node(row,'b',fmt(value)+(limit?' / '+fmt(limit):''))
  if(limit)node(node(p,'div',null,'track'),'i').style.width=Math.min(100,(value||0)*100/limit)+'%'
 }
 const cap=task.paper_limit||o.paper_limit||50
 metric('有效精读',state.effective??0,cap)
 metric('尝试篇数',state.attempted??0,task.attempt_limit||o.attempt_limit||2*cap)
 metric('决策轮次',state.rounds??0,task.rounds||o.rounds||30)
 metric('Token',state.tokens,task.token_limit||o.token_limit)
 metric('请求次数',state.requests,task.request_limit||o.request_limit)
 p=section('代表作调查进度（点击筛选对应记录，再次点击回到全局视图）')
 const entries=Object.entries(state.scope||{})
 if(!entries.length)node(p,'small','等待制定调查计划')
 const leads=[]
 for(const [key,w] of entries){
  const b=node(p,'button',null,'work '+(filter===key?'chosen':''))
  b.title=w.title
  b.onclick=()=>applyFilter(key===filter?'':key)
  node(b,'strong',w.title)
  const scores=Object.values(w.support||{})
  const count=use=>Math.max(0,...scores.map(g=>g[use]||0))
  node(b,'small',((finished&&['active','paused'].includes(w.status))?'已收尾':labels[w.status]||w.status)+' · 试读额度 '+w.trial+' · 有效 '+w.effective+' / 尝试 '+w.attempts)
  node(b,'small','采用 '+(w.adoptions??count('方法采用'))+'　正评 '+(w.positives??count('明确正面评价'))+'　连续低收益 '+w.low_yield)
  if(w.blocked)node(b,'small','全文或定位受阻 '+w.blocked+' 篇')
  leads.push(...w.leads||[])
 }
 p=section('调查目标')
 for(const [i,goal] of (task.goals||[]).entries()){
  const gid='G'+(i+1),g=state.goals?.[gid]
  const row=node(p,'div',null,'item')
  node(row,'b',gid+'　'+goal)
  node(row,'div',g?(g.status==='supported'?'已有支持':'待补证')+' · '+g.count+' 项支持 · '+g.pending+' 待复核':({resolved:'已回答',partial:'部分回答',open:'待调查'}[state.progress?.[gid]]||'待调查'),'muted')
 }
 p=section('待解决线索')
 if(!leads.length)node(p,'small','暂无高价值失败线索')
 for(const x of leads){
  const r=node(p,'div',x.title||x.relation_id,'item')
  node(r,'div',(labels[x.issue]||x.issue||'未获正文')+(x.tried?' · 已换版本':''),'muted')
 }
 box.scrollTop=pos
}
function fold(p,title,cls){
 const d=node(p,'details',null,cls)
 node(d,'summary',title)
 return d
}
function lazy(p,title,eid,render){
 const d=fold(p,title)
 const path='/'+id+'/details/'+eid
 let loaded=false
 d.ontoggle=async()=>{
  if(!d.open||loaded)return
  loaded=true
  const wait=node(d,'small','载入中…')
  try{
   const data=await api(path)
   wait.remove()
   if(render)render(d,data)
   else node(d,'pre',JSON.stringify(data,null,2))
  }catch(e){wait.remove();fail(e);loaded=false}
 }
 return d
}
function applyFilter(key){
 filter=key
 const f=$('#filter');f.replaceChildren();show(f,!!key)
 if(key){
  f.append(state.scope[key]?.title||key)
  node(f,'button','清除筛选 ×').onclick=()=>applyFilter('')
 }
 for(const r of turns.values())show(r.el,!key||r.targets.has(key))
 stats()
 $('#stats').classList.remove('show')
 if(follow)bottom()
 else scroller.scrollTop=0
}
function round(turn){
 const k=String(turn)
 if(turns.has(k))return turns.get(k)
 const el=node($('#rounds'),'article',null,'busy')
 const head=node(el,'div',null,'row')
 node(head,'h2',stages[k]||'第 '+turn+' 轮 · 决策中')
 const badge=node(head,'small','执行中')
 const r={el,head,badge,targets:new Set(),models:node(el,'div',null,'calls'),log:[],items:new Map(),calls:0}
 turns.set(k,r)
 if(filter)show(el,false)
 return r
}
function decisionText(r,e){
 const title=state.scope?.[e.target_id]?.title
 const action=e.action||[tools[e.tool]||e.tool,title].filter(Boolean).join(' · ')
 const text=node(r.el,'div',null,'decision-text')
 const explanation=[e.observation,e.reason].filter(Boolean).join(' ')
 if(explanation)node(text,'p',explanation,'explanation')
 for(const [label,value] of [
  ['本轮行动',action],
  ['预期收益',e.expected_gain]
 ]){
  if(!value)continue
  const line=node(text,'p')
  node(line,'b',label)
  node(line,'span',value)
 }
}
function tool(r,e){
 if(r.box){
  node(r.box,'small','此前执行中断 · 以下为恢复记录')
  r.items.clear();r.calls=0;r.log=[]
 }
 r.head.remove()
 r.tool=e.tool
 decisionText(r,e)
 r.box=node(r.el,'div',null,'box')
 const row=node(r.box,'div',null,'row')
 node(row,'h2','第 '+e.turn+' 轮 · '+(tools[e.tool]||e.tool))
 node(row,'code',e.tool)
 r.badge=node(row,'small',null,'usage')
 r.status=node(row,'small','执行中')
 const body=node(r.box,'div',null,'body')
 r.progress=node(body,'div')
 r.internal=[]
 if(e.tool==='investigate_papers'){
  r.progress.className='read-steps'
  for(const title of ['整理元数据','获取全文','引用判读']){
   const step=node(r.progress,'div',null,'read-step')
   node(step,'b',title)
   node(step,'small','等待执行')
  }
 }
 r.results=node(body,'div')
 r.sub=fold(body,'内部模型调用','calls')
 r.sub.hidden=true
 r.logs=fold(body,'执行日志')
 r.lines=node(r.logs,'pre')
 r.logs.open=!e.legacy
 r.args=null
 if(e.legacy){
  r.args=fold(body,'工具参数')
 }else if(e.detail){
  lazy(body,'工具参数',e.detail)
 }
 r.full=fold(body,'完整工具结果')
 r.full.hidden=true
}
function paperResult(p,item,data,r){
 const row=fold(p,item.title||item.relation||'引用记录','item paper')
 const impact=item.impact||{}
 const evidence=data.evidence||[]
 const record=(item.relation&&evidence.find(v=>v.Citation_Relation_ID===item.relation))||
  evidence.find(v=>v.Paper_Title===item.title)
 const tag=[labels[item.location]||item.location,impact.primary_purpose,impact.impact,impact.sentiment]
 node(row,'b',tag.filter(Boolean).join(' · '),'judgment')
 const descriptions=record?.Citation_Descriptions||[]
 const summaries=descriptions.map(d=>d.summary).filter(Boolean)
 for(const line of new Set(summaries.length?summaries:[item.summary].flat().filter(Boolean)))node(row,'p',line)
 if(record?.citing_desc_source==='cache')node(row,'div','已复用判读缓存','cache-note')
 const positions=(record?.Citation_Evidence||[]).filter(ev=>ev.sentence||ev.raw_sentence)
 const quotes=positions.length?positions:descriptions.filter(d=>d.sentence)
 for(const [index,ev] of quotes.entries()){
  const suffix=quotes.length>1?' · '+(index+1):''
  const audit=ev.verification
  const auditLabel={verified:'核验通过',revised:'已修正',rejected:'已驳回',unverified:'待核验'}
  const detail=audit?fold(row,(auditLabel[audit.status]||audit.status)+suffix):row
  if(audit){
   if(audit.reason)node(detail,'p',audit.reason)
   if(audit.attribution_reason)node(detail,'p',audit.attribution_reason)
   for(const [label,claim] of [['初判',audit.initial],['核验后',audit.final]]){
    if(!claim)continue
    node(detail,'b',[label,claim.purpose,claim.impact,claim.sentiment].filter(Boolean).join(' · '))
    if(claim.summary)node(detail,'p',claim.summary)
    if(claim.contribution)node(detail,'p',claim.contribution)
   }
  }
  const sentence=ev.raw_sentence||ev.sentence
  node(fold(detail,'施引论文原句'+suffix),'blockquote',sentence)
  const context=ev.expanded_text||ev.text
  if(context&&context!==sentence&&context!==ev.sentence){
   node(fold(detail,'上下文'+suffix),'blockquote',context)
  }
 }
 if(item.pdf_failure)node(row,'p',item.pdf_failure,'warn')
 const calls=r.internal.filter(({event})=>{
  const citing=item.relation?.split('::').at(-1)
  if(event.citing_id&&citing&&String(event.citing_id).split(':').at(-1)===citing.split(':').at(-1))return true
  return event.subject&&event.subject===item.title
 })
 if(calls.length){
  const group=fold(row,'内部模型调用 · '+calls.length+' 次','calls')
  for(const call of calls)group.append(call.box)
  r.internal=r.internal.filter(call=>!calls.includes(call))
 }
}
function workList(parent,items,render){
 if(!items.length)return
 const list=node(parent,'div',null,'work-list')
 for(const item of items.slice(0,5))render(list,item)
 if(items.length<=5)return
 const rest=node(list,'div',null,'work-rest')
 render(rest,items[5])
 rest.setAttribute('aria-hidden','true')
 const button=node(list,'button','展开剩余 '+(items.length-5)+' 篇','expand-works')
 button.setAttribute('aria-expanded','false')
 button.onclick=()=>{
  const expanded=list.classList.toggle('expanded')
  if(expanded&&rest.children.length===1){
   for(const item of items.slice(6))render(rest,item)
  }
  rest.setAttribute('aria-hidden',String(!expanded))
  button.setAttribute('aria-expanded',String(expanded))
  button.textContent=expanded?'收起列表':'展开剩余 '+(items.length-5)+' 篇'
  if(!expanded&&button.getBoundingClientRect().top<scroller.getBoundingClientRect().top){
   list.scrollIntoView({block:'start'})
  }
 }
}
function result(p,data,r){
 const x=data.result||{}
 if(x.total!=null)node(p,'div','发现 '+x.total+' 篇候选作品')
 if(x.identity_warning)node(p,'p',x.identity_warning,'warn')
 if(x.direction_fields?.length)node(p,'div',(x.direction_source==='homepage'?'主页研究方向 · ':'用户提供的学者领域 · ')+x.direction_fields.join('、'))
 if(x.excluded_by_reason){
  const {identity=0,required=0,year=0,type=0}=x.excluded_by_reason
  node(p,'div',`年份或类型排除 ${year+type} 篇 · 归属未确认 ${identity} 篇 · 未满足调查限定 ${required} 篇 · 候补 ${x.reserve} 篇`)
 }
 if(x.ordered_candidates!=null)node(p,'div','已将 '+x.ordered_candidates+' 条施引关系加入队列')
 if(r.tool==='inspect_evidence'){
  for(const [key,record] of Object.entries(x)){
   const row=node(p,'div',null,'item')
   node(row,'b',record.name||record.citing_title||key)
   if(record.sentence)node(row,'blockquote',record.sentence)
   if(record.expanded_text)node(fold(row,'上下文'),'blockquote',record.expanded_text)
   if(record.description)node(row,'p',record.description)
  }
 }
 if(r.tool==='review_evidence'&&x.impact){
  node(p,'div',[x.impact.primary_purpose,x.impact.impact,x.impact.sentiment].filter(Boolean).join(' · '))
 }
 if(x.outcome)node(p,'div',x.reason||x.outcome)
 workList(p,data.candidates||x.overview||[],(list,c)=>{
  node(list,'div',[c.year,c.title,c.cited_by_count==null?'':'被引 '+c.cited_by_count,c.reserve?'候补':'',c.homepage_orcid_conflict?'ORCID 冲突':''].filter(Boolean).join(' · '),'item')
 })
 workList(p,x.plan||[],(list,i)=>{
  const row=node(list,'div',null,'item')
  node(row,'b',(state.scope?.[i.target_id]?.title||i.target_id)+' · 试读 '+i.trial+' 篇')
  node(row,'p',i.reason)
 })
 if(x.extra_budget!=null&&!r.results.querySelector('.preview'))node(p,'div','追加预算 '+x.extra_budget+' 篇')
 for(const item of Array.isArray(x.items)?x.items:[]){
  paperResult(p,item,data,r)
 }
 if(r.tool==='investigate_papers'){
  r.sub.hidden=r.internal.length===0
  r.sub.firstChild.textContent='未关联到单篇的模型调用 · '+r.internal.length+' 次'
 }
 for(const c of data.scholar_verification?.candidates||[]){
  const profile=data.profiles?.find(person=>person.key===c.key)
  const honors=profile?.honors?.filter(h=>h.status==='verified'&&h.evidence?.length).map(h=>h.title)||[]
  const status=c.status==='pending'?'已查，待核实':labels[c.status]||c.status
  node(p,'div',[c.name,profile?.category||status,...honors].join(' · '),'item')
 }
 for(const c of data.profiles||[]){
  const row=fold(p,c.name+' · 学者核验依据')
  if(c.title)node(row,'div','头衔或荣誉 · '+c.title)
  node(row,'div',c.identity_reason||'')
  if(c.field_reason)node(row,'div','领域判断 · '+c.field_reason)
  node(row,'pre',JSON.stringify({identity:c.identity_evidence,honors:c.honors,standing:c.standing},null,2))
 }
 if(x.stop)node(p,'p',x.stop)
 if(x.issue)node(p,'p',x.issue,'warn')
 const {args,logs,...output}=data
 r.full.hidden=false
 r.full.ontoggle=()=>{
  if(r.full.open&&!r.full.querySelector('pre'))node(r.full,'pre',JSON.stringify(output,null,2))
 }
 if(r.args){
  node(r.args,'pre',JSON.stringify(args,null,2))
  if(logs?.length){
   r.logs.hidden=false
   r.lines.textContent=logs.map(entry=>[entry.timestamp,entry.level,entry.message].filter(Boolean).join(' ')).join('\n')
  }
 }
}
function complete(r,e){
 r.logs.open=false
 if(!r.lines.textContent)r.lines.textContent='本轮没有执行日志'
 r.el.classList.remove('busy')
 r.badge.textContent=[e.seconds!=null?e.seconds+' s':'',e.tokens!=null?fmt(e.tokens)+' Token':''].filter(Boolean).join(' · ')
 for(const {d} of r.items.values())d.open=false
 r.status.textContent=labels[e.status]||e.status
 r.status.className='pill '+e.status
 if(e.preview&&(!e.detail||['plan_investigation','verify_scholars'].includes(e.tool)))node(r.results,'div',e.preview,'preview')
 if(e.gain){
  const g=e.gain
  node(r.results,'div','有效 '+g.effective+' / '+g.attempted+'　·　连续低收益 '+g.low_yield,'muted')
  node(r.results,'div',g.new_support?.join('、')||'本批无新增目标支持','gain')
 }
 if(e.issue&&!e.detail)node(r.results,'p',e.issue,'warn')
 if(e.detail){
  const panel=node(r.results,'div',null,'visible-result')
  const view={...r}
  const path='/'+id+'/details/'+e.detail
  async function display(){
   panel.textContent='载入中…'
   try{
    const data=await api(path)
    if(!panel.isConnected)return
    panel.replaceChildren()
    if(view.tool==='investigate_papers')readProgress(view,data)
    result(panel,data,view)
   }catch(error){
    panel.textContent='结果载入失败'
    node(panel,'button','重试').onclick=display
   }
  }
  display()
 }
}


const models=new Map()
new ResizeObserver(()=>{if(follow)bottom()}).observe($('#feed'))
function model(r,e){
 let p=r.models
 if(e.parent_id&&r.sub){
  p=r.sub;p.hidden=false
  p.firstChild.textContent='内部模型调用 · '+(++r.calls)+' 次'
 }
 const title=[e.model,e.subject||(e.module==='citationclaw.agent.decision'?'主模型':e.module?.split('.').pop())].filter(Boolean).join(' · ')
 const box=fold(p,title+' · 等待返回…')
 lazy(box,'查看模型输入',e.detail)
 if(e.parent_id&&r.tool==='investigate_papers')r.internal.push({event:e,box})
 models.set(e.call_id,{box,title})
}
const readSkills=['phase2_metadata','phase2_pdf_authors','phase3_citation_extract']
function readProgress(r,data){
 const papers=data.result?.items||[]
 const total=papers.length
 if(!total){
  r.progress.hidden=!r.progress.querySelector('.done')
  return
 }
 const unavailable=papers.filter(i=>i.location==='pdf_unavailable').length
 const valid=data.result.gain?.effective??papers.filter(i=>i.status==='completed').length
 const lines=[total+' 篇已处理',(total-unavailable)+' / '+total+' 篇取得全文',valid+' / '+total+' 篇有效']
 for(const [i,step] of Array.from(r.progress.children).entries()){
  step.querySelector('small').textContent=lines[i]
  step.classList.add('done')
 }
}
function readStep(r,e){
 const index=e.step==='执行模块'?readSkills.indexOf(e.skill||e.subject):
  ['整理元数据','下载全文','引用判读'].indexOf(e.step)
 if(index<0)return false
 const step=r.progress.children[index]
 const caption=step.querySelector('small')
 if(e.step==='执行模块'){
  step.classList.toggle('done',e.status==='ok')
  caption.textContent=e.status==='running'?'进行中':labels[e.status]||e.status
 }else{
  if(!step.parts)step.parts=new Map()
  step.parts.set(e.item,e.status)
  const done=[...step.parts.values()].filter(v=>v!=='running').length
  caption.textContent=(index===1?'PDF 下载 ':'')+done+' / '+step.parts.size+' 已处理'
 }
 return true
}
function progress(r,e){
 if(r.tool==='start_work'&&e.step==='执行模块')return
 if(r.tool==='investigate_papers'&&readStep(r,e))return
 const p=r.progress||r.el
 if(!r.items.has(e.step)){
  const d=fold(p,e.step)
  d.open=run.status==='running'&&follow
  r.items.set(e.step,{d,parts:new Map()})
 }
 const {d,parts}=r.items.get(e.step)
 if(!parts.has(e.item))parts.set(e.item,node(d,'div',null,'item'))
 const row=parts.get(e.item)
 row.dataset.status=e.status
 row.textContent=(e.subject||e.citing_id||e.step)+' · '+(labels[e.status]||e.status)
 const done=[...parts.values()].filter(v=>v.dataset.status!=='running').length
 d.firstChild.textContent=e.step+'　'+done+' / '+parts.size+' 完成'
}
function receive(e){
 if(e.seq<=seen)return
 seen=e.seq
 const t=e.type
 if(t==='run.started'){
  start=Date.parse(e.time)
  finished=false
  run.status='running';header()
 }else if(t==='stage.changed'){
  phase(e.stage)
 }else if(t==='task.parsed'){
  run.task=e.task;header();stats()
 }else if(t==='state.updated'){
  state=e;stats()
 }else if(t==='run.completed'||t==='run.paused'){
  finished=t==='run.completed'
  run.status=e.status||'paused'
  run.message=e.message||e.error
  run.reason=e.reason
  if(start)elapsed+=Date.parse(e.time)-start
  start=0
  state.tokens=e.tokens??state.tokens;state.requests=e.requests??state.requests
  for(const r of turns.values())if(r.el.classList.contains('busy')){
   if(r.logs)r.logs.open=false
   r.el.classList.remove('busy');r.badge.textContent=finished?'完成':'中断'
  }
  phase(stage);header();stats();clock()
 }else{
  const r=round(e.turn)
  if(e.target_id){
   r.targets.add(e.target_id)
   if(filter===e.target_id)show(r.el,true)
  }
  if(t==='tool.started')tool(r,e)
  if(t==='tool.started'&&e.target_id&&state.scope?.[e.target_id]){
   for(const [key,w] of Object.entries(state.scope)){
    if(w.status==='active')w.status='paused'
    if(key===e.target_id)w.status='active'
   }
   stats()
  }
  if(t==='tool.completed'||t==='tool.failed')complete(r,e)
  if(t==='tool.progress')progress(r,e)
  if(t==='model.started')model(r,e)
  if(t==='model.completed'||t==='model.failed'){
   const m=models.get(e.call_id)
   if(!m)return
   m.box.firstChild.textContent=[m.title,e.error||'已返回',e.seconds+' s',e.tokens!=null?fmt(e.tokens)+' Token':''].filter(Boolean).join(' · ')
   lazy(m.box,e.error?'异常信息':'模型输出与结构化结果',e.detail)
   if(!e.parent_id&&stages[e.turn]){
    r.badge.textContent=e.error||'已返回'
    r.el.classList.remove('busy')
   }
   if(e.error)node(r.el,'p',e.error,'warn')
   if(e.tokens){state.tokens=(state.tokens||0)+e.tokens;stats()}
  }
  if(t==='decision.rejected')node(r.el,'div','决策未通过校验 · '+e.error,'warn')
  if(t==='log'){
   if(!r.logs){
    r.logs=fold(r.el,'执行日志')
    r.lines=node(r.logs,'pre')
    r.logs.open=true
   }
   const atEnd=r.lines.scrollHeight-r.lines.scrollTop-r.lines.clientHeight<24
   r.lines.append(e.message+'\n')
   if(r.logs.open&&atEnd)r.lines.scrollTop=r.lines.scrollHeight
  }
 }
 if(follow)bottom()
 else show($('#latest'),true)
}
function legacy(old){
 state=old
 elapsed=old.turns.reduce((sum,r)=>sum+(r.seconds||0)*1000,0)
 const order=['parse',...old.turns.map(t=>String(t.turn)),'summary']
 for(const n of order){
  const e=old.turns.find(t=>String(t.turn)===n)
  const calls=old.calls.filter(c=>String(c.turn)===n)
  if(!e&&!calls.length)continue
  const r=round(n)
  r.el.classList.remove('busy')
  r.badge.textContent='历史记录'
  for(const c of calls){
   lazy(r.models,(c.model||'主模型')+' · 输入与输出',c.detail)
   if(c.error)node(r.models,'p',c.error,'warn')
  }
  if(e){
   r.targets.add(e.target_id)
   tool(r,{...e,legacy:true})
   complete(r,e)
  }
 }
 if(old.calls.some(c=>c.turn==='parse'))passed.add('parse')
 for(const t of old.turns){
  const k={discover_scholar:'discover',plan_investigation:'plan',start_work:'trial',investigate_papers:'investigate'}[t.tool]
  if(k)passed.add(k)
 }
 if(old.calls.some(c=>c.turn==='summary'))passed.add('summary')
 if(run.artifacts.includes('scholar_dashboard.html'))passed.add('report')
 finished=['complete','partial'].includes(run.status)
 phase([...passed].at(-1))
}
let raf,lastScrollTop=0
function bottom(){
 cancelAnimationFrame(raf)
 raf=requestAnimationFrame(()=>{if(follow)scroller.scrollTop=scroller.scrollHeight})
}
function pauseFollowing(){
 follow=false
 cancelAnimationFrame(raf)
 show($('#latest'),true)
}
scroller.addEventListener('wheel',e=>{
 if(e.deltaY<0&&scroller.scrollTop>0)pauseFollowing()
},{passive:true})
scroller.onscroll=()=>{
 const top=scroller.scrollTop
 const distance=scroller.scrollHeight-scroller.clientHeight-top
 if(top<lastScrollTop&&distance>1)pauseFollowing()
 else if(top>lastScrollTop&&distance<=1)follow=true
 lastScrollTop=top
 show($('#latest'),!follow)
}
$('#latest').onclick=()=>{follow=true;bottom();show($('#latest'),false)}
async function openRun(key){
 const handle=opened=Symbol()
 id=key
 stream?.close();stream=null
 turns.clear();models.clear();passed.clear()
 $('#rounds').replaceChildren()
 show($('#filter'),false);show($('#latest'),false)
 show($('#landing'),!key);show($('#workspace'),!!key)
 $('#stats').classList.remove('show')
 $('#actions').replaceChildren()
 $('time').textContent='';$('#badge').textContent=''
 $('#title').textContent=key?'正在载入…':'新建调查'
 state={};run={};seen=start=elapsed=0;filter='';stage=null;finished=false
 cancelAnimationFrame(raf)
 follow=false;scroller.scrollTop=0;lastScrollTop=0
 historyList().catch(fail)
 if(!key)return
 const info=await api('/'+key)
 if(handle!==opened)return
 run=info
 $('#question p').textContent=run.request||'已确认的作品清单'
 show($('#legacy'),!!run.legacy)
 if(run.legacy)legacy(run.legacy)
 else phase(null)
 header();stats();clock()
 follow=run.status==='running'
 if(run.legacy&&run.status!=='running'&&!run.legacy.turns.length&&!run.legacy.calls.length)node($('#rounds'),'p','没有已保存的执行记录')
 connectEvents(key,handle)
}
function connectEvents(key,handle){
 const s=stream=new EventSource('/api/runs/'+key+'/events?after='+seen)
 s.onmessage=event=>{if(handle===opened)receive(JSON.parse(event.data))}
 s.onopen=()=>$('#connection').textContent='本地服务已连接'
 s.onerror=()=>$('#connection').textContent='正在重连事件流…'
 s.addEventListener('end',async()=>{
  s.close()
  if(handle!==opened)return
  stream=null
  const fresh=await api('/'+key)
  if(handle!==opened||stream)return
  run={...fresh,message:fresh.message||run.message}
  if(run.status==='running'){
   header()
   if(!stream)connectEvents(key,handle)
   return
  }
  if(run.status==='paused'&&start){elapsed+=Date.now()-start;start=0}
  header()
  if(follow)bottom()
  historyList().catch(fail)
 })
}
async function route(){
 let key=location.hash.slice(1)
 if(!key){
  const rows=await historyList()
  key=rows[0]?.id||'new'
  history.replaceState(null,'','#'+key)
 }
 await openRun(key==='new'?'':key)
}
window.onhashchange=()=>route().catch(fail)
setInterval(()=>historyList().catch(()=>$('#connection').textContent='本地服务连接中断'),4000)
route().catch(fail)
