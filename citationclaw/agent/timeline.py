"""Local, self-contained audit of the main model and the tools it invoked."""

import json
import re
from datetime import datetime
from pathlib import Path
from uuid import uuid4


def read(path, default=None):
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else default


def decoded(text):
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return text


class Trace:
    def __init__(self, output, config=None):
        self.output = Path(output)
        self.folder = self.output / "agent"
        self.calls = self.folder / "calls"
        self.calls.mkdir(parents=True, exist_ok=True)
        self.step = "parse"
        self.path = None
        self.secrets = []
        for key, value in (config.model_dump() if config else {}).items():
            if re.search("key|token|password|secret", key, re.I):
                for part in value if isinstance(value, list) else [value]:
                    if isinstance(part, str) and len(part) >= 6:
                        self.secrets.append(part)

    def clean(self, value):
        if isinstance(value, dict):
            return {
                k: (
                    "[已隐藏]"
                    if re.fullmatch(
                        r"(?i)(?:.*api[_-]?key|password|authorization|access_token|secret)", k
                    )
                    else self.clean(v)
                )
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self.clean(v) for v in value]
        if not isinstance(value, str):
            return value
        for secret in self.secrets:
            value = value.replace(secret, "[已隐藏]")
        return re.sub(
            r"(?i)\bsk-[\w.-]{8,}|(?:api[_-]?key|access_token|signature)(?:=|%3D)[^&\s\"']+|bearer\s+[\w.-]+",
            "[已隐藏]",
            value,
        )

    def begin(self, model, messages, tools):
        self.path = self.calls / (
            datetime.now().strftime("%Y%m%d%H%M%S%f") + uuid4().hex[:8] + ".json"
        )
        self.call = dict(
            step=self.step, model=model, time=datetime.now().isoformat(timespec="seconds")
        )
        self.record("input", dict(messages=messages, tools=tools))

    def record(self, field, value):
        if self.path:
            self.call[field] = self.clean(value)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.call, ensure_ascii=False), encoding="utf8")
            tmp.replace(self.path)

    def data(self, status):
        groups = {}
        for path in sorted(self.calls.glob("*.json")):
            call = read(path)
            for msg in call["input"]["messages"]:
                msg["content"] = decoded(msg["content"])
            answer = call.get("output", {})
            for tool in answer.get("tool_calls", []):
                tool["arguments"] = decoded(tool["arguments"])
            if answer.get("content"):
                answer["content"] = decoded(answer["content"])
            groups.setdefault(call["step"], []).append(call)
        a = self.folder
        turns = []
        scope = {}
        numbers = {int(f.stem[5:]) for f in a.glob("turn-*.json")}
        numbers.update(int(k) for k in groups if k.isdigit())
        for n in sorted(numbers):
            event = read(a / f"turn-{n}.json", dict(turn=n, status="pending"))
            event["decisions"] = groups.get(str(n), [])
            ctx = read(a / "contexts" / f"{n}.json", {})
            next_ctx = read(a / "contexts" / f"{n+1}.json", {})
            fields = (
                "goal_progress",
                "candidates",
                "fetched",
                "remaining_papers",
                "remaining_attempts",
                "unattempted_papers",
                "unprocessed_relations",
                "work_scope",
                "effective_reads",
                "remaining_rounds",
                "queue",
                "verified",
            )
            scope = next_ctx.get("work_scope") or ctx.get("work_scope") or scope
            event["before"] = {k: ctx[k] for k in fields if k in ctx}
            event["after"] = {k: next_ctx[k] for k in fields if k in next_ctx}
            if not event["decisions"]:
                # Older runs only saved the context and parsed actions.
                for path in sorted((a / "contexts").glob(f"{n}-decision-*.json")):
                    event["decisions"].append(dict(input=ctx, output=read(path), legacy=True))
            turns.append(event)
        manifest = read(self.output / "run_manifest.json", {})
        origin = read(a / "input.json", {})
        return self.clean(
            dict(
                status=status,
                request=origin.get("request") or "已确认的作品清单",
                options=origin.get("options"),
                task=read(a / "task.json"),
                parse=groups.get("parse", []),
                summary=groups.get("summary", []),
                synthesis=read(a / "synthesis.json"),
                turns=turns, scope=scope,
                error=manifest.get("message") if status == "paused" else None,
                report=(self.output / "scholar_dashboard.html").exists(),
            )
        )

    def render(self, status):
        try:
            data = json.dumps(self.data(status), ensure_ascii=False).replace("<", r"\u003c")
            tmp = self.output / "investigation.tmp"
            tmp.write_text(PAGE.replace("__DATA__", data), encoding="utf8")
            tmp.replace(self.output / "investigation.html")
        except (OSError, ValueError, TypeError) as exc:
            print("过程看板生成失败", type(exc).__name__)


PAGE = r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>调查过程 · CitationClaw</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#182f35;background:#f5f6f2;font:15px/1.7 system-ui,"Microsoft YaHei",sans-serif}
header{background:#103a40;color:white;padding:20px 5vw;display:flex;align-items:center;justify-content:space-between;gap:12px}
header b{font-size:19px}header a{color:#bfe9dc}main{max-width:1250px;margin:28px auto;padding:0 4%;display:grid;grid-template-columns:208px minmax(0,1fr);gap:32px}
nav{position:sticky;top:20px;align-self:start;max-height:95vh;overflow:auto}nav a[hidden]{display:none}nav a{display:block;color:#31555a;padding:8px 10px;text-decoration:none;border-left:2px solid #d8e0dd;font-size:14px}
nav a:hover,nav .on{background:#dfede7;border-color:#137965;color:#075949}
article{background:white;border:1px solid #dfe6e2;padding:22px 26px;border-radius:12px;margin:0 0 18px;scroll-margin-top:16px;overflow-wrap:anywhere}
h1,h2,p{margin:0 0 10px}h1{font-size:25px}h2{font-size:19px}small,.meta{color:#577175;font-size:13px}
.tag{font-size:12px;color:#076453;background:#e0f2eb;border-radius:5px;padding:4px 8px;margin-left:10px;white-space:nowrap}
.warn{color:#95460c;background:#fff1da;padding:6px 10px;border-radius:5px}
label{font-weight:650;color:#315f63}details{border-top:1px solid #e3eae6}summary{cursor:pointer;padding:9px 0;color:#175e64;font-weight:550}
summary:hover{color:#008b72}pre{background:#f1f5f4;border-radius:6px;padding:14px;white-space:pre-wrap;overflow-wrap:anywhere;max-height:460px;overflow:auto;font:13px/1.65 Consolas,monospace}
.stats{display:flex;flex-wrap:wrap;gap:10px;margin:16px 0}.stats div{flex:1;background:#edf4f0;padding:9px 15px;border-radius:8px;min-width:110px}.stats b{display:block;font-size:22px}
button,input{border:1px solid #cbd9d5;border-radius:6px;background:white;padding:9px;color:#24474b;margin:0 0 10px;font:inherit;width:100%}button{cursor:pointer}
button:hover{background:#e9f3ed}.result{padding:9px 12px;border-left:3px solid #148371;background:#f0f7f3}
@media(max-width:740px){main{display:block}nav{position:static;max-height:none}nav a{display:none}article{padding:15px}header b{font-size:16px}}
</style>
<header><b>CitationClaw　/　调查过程</b><span id="status"></span></header>
<main><nav><input placeholder="搜索标题、参数或日志" aria-label="搜索调查过程"><button id="expand">展开可见详情</button><button id="reset">收起全部详情</button></nav><section></section></main>
<script type="application/json" id="data">__DATA__</script>
<script>
const D=JSON.parse(document.querySelector('#data').textContent),nav=document.querySelector('nav'),section=document.querySelector('section')
const names={plan_investigation:'全局预算计划',discover_scholar:'发现作品',start_work:'开始代表作调查',close_work:'结束本篇调查',fetch_citations:'采集施引',inspect_candidates:'比较候选',update_queue:'调整精读队列',investigate_papers:'精读正文',review_evidence:'复核引文',verify_scholars:'核验学者',inspect_evidence:'回查证据',finish_investigation:'结束调查'}
const status={ok:'完成',failed:'失败',rejected:'被拒绝',pending:'未执行',partial:'部分完成',paused:'暂停',complete:'已完成',running:'调查中 · 刷新查看'}
function el(p,tag,text,cls){let x=document.createElement(tag);if(text!=null)x.textContent=text;if(cls)x.className=cls;p.append(x);return x}
const topbar=document.querySelector('#status')
topbar.textContent=status[D.status]||D.status
if(D.report)el(topbar,'a','　查看结果 ↗').href='scholar_dashboard.html'
function block(id,title){let a=el(section,'article');a.id=id;el(nav,'a',title).href='#'+id;el(a,'h2',title);return a}
function panel(p,label,obj){let x=el(p,'details');el(x,'summary',label);el(x,'pre',typeof obj==='string'?obj:JSON.stringify(obj,null,2));return x}
function line(p,k,v){if(v){let x=el(p,'p');el(x,'label',k+'　');el(x,'span',v)}}
function calls(p,items){items.forEach((c,i)=>{
 el(p,'div','主模型 · 第 '+(i+1)+' 次调用　'+(c.model||'历史记录')+'　'+(c.time||''),'meta')
 if(c.legacy)el(p,'small','旧记录仅保留轮次上下文和解析后的动作，纠错前后可能不完整。')
 if(c.input?.messages){panel(p,'模型输入 · 提示词与上下文',c.input.messages);if(c.input.tools.length)panel(p,'模型输入 · 可用工具与参数定义',c.input.tools)}
 else panel(p,'模型输入 · 轮次上下文',c.input)
 panel(p,'模型输出',c.output||c.error||'未返回')
 if(c.rejection||c.error)el(p,'p','未通过　'+(c.rejection||c.error),'warn')
})}
let intro=block('request','调查任务')
el(intro,'p',D.request);if(D.error)el(intro,'p',D.error,'warn')
let stats=el(intro,'div',null,'stats'),reads=D.turns.filter(x=>x.progress?.effective_reads!=null).at(-1)?.progress
for(let [k,v] of [['已执行轮次',D.turns.filter(x=>x.tool).length],['决策纠错',D.turns.flatMap(x=>x.decisions).filter(x=>x.rejection).length],['有效精读 / 尝试',reads?reads.effective_reads+' / '+reads.attempts:'—'],['执行轮次 Token',D.turns.reduce((n,x)=>n+(x.tokens||0),0).toLocaleString()]]){
 let d=el(stats,'div');el(d,'small',k);el(d,'b',v)}
panel(intro,'结构化任务与运行选项',{task:D.task,options:D.options});calls(intro,D.parse)
const plans=D.turns.flatMap(t=>t.result?.plan||[])
const byId=Object.fromEntries(plans.map(x=>[x.target_id,x]))
const scope=D.synthesis?.work_scope||D.scope||{}
function title(id){return scope.works?.[id]?.title||id}
if(plans.length){
 let p=block('allocation','作品计划与预算')
 let first=D.turns.find(t=>t.result?.plan)?.result
 el(p,'p','首轮预留 '+first.plan.reduce((n,i)=>n+i.trial,0)+' 篇 · 初始追加预算 '+first.extra_budget+' 篇。每篇按独立施引论文统计，全局跨作品去重。','meta')
 for(let i of plans){
  let w=scope.works?.[i.target_id]||{}
  let h=el(p,'h3',title(i.target_id))
  el(h,'span',i.topics.join(' / ')||i.target_id,'tag')
  line(p,'选作理由',i.reason)
  line(p,'调查目标',i.goal_ids.join('、'))
  let batches=D.turns.filter(t=>t.result?.gain?.target_id===i.target_id)
  el(p,'p','计划试读 '+i.trial+' 篇　有效 '+(w.effective??0)+' 篇　尝试 '+(w.attempts??0)+' 篇　剩余队列 '+(w.queue_length??0)+' 条','result')
  for(let t of batches){
   let b=t.result.gain
   let link=el(p,'a','第 '+t.turn+' 轮 · '+b.effective+'/'+b.attempted+' 有效 · '+(b.new_support.join('、')||'无新增目标支持')+' · 连续低收益 '+b.low_yield)
   link.href='#step'+t.turn
   el(p,'br')
  }
  if(w.leads?.length)panel(p,'未取得有效正文的贡献线索 · '+w.leads.length,w.leads)
 }
 let finish=D.turns.find(t=>t.tool==='finish_investigation'&&t.status==='ok')
 for(let gap of finish?.args?.unresolved||[])line(p,'未解决问题',gap)
 if(scope.uncovered?.length)line(p,'未覆盖范围',scope.uncovered.join('、'))
 if(Object.keys(scope.skipped||{}).length)panel(p,'未纳入计划的原因',scope.skipped)
 if(D.synthesis?.limitations?.length)for(let x of D.synthesis.limitations)line(p,'调查缺口',x)
 let flow=block('switches','跨作品调查时间线')
 for(let t of D.turns.filter(x=>x.target_id&&x.previous_target!==x.target_id)){
  el(flow,'a','第 '+t.turn+' 轮 · '+(t.previous_target?title(t.previous_target):'开始')+' → '+title(t.target_id)).href='#step'+t.turn
  el(flow,'p',t.args.reason)
 }
}
for(let t of D.turns){
 let p=block('step'+t.turn,String(t.turn).padStart(2,'0')+'　'+(names[t.tool]||'待决策'))
 el(p.querySelector('h2'),'span',status[t.status]||t.status,t.status==='ok'?'tag':'tag warn')
 if(t.tool)el(p,'p',[t.tool,t.seconds+' 秒',t.tokens+' Token',t.requests+' 次请求'].join('　·　'),'meta')
 let a=t.args||{},g=t.progress||{},r=t.result||{}
 line(p,'决策说明',[a.observation,a.reason].filter(Boolean).join(' '));line(p,'本轮行动',a.action)
 line(p,'预期收益',a.expected_gain);line(p,'调查策略',a.strategy)
 if(t.target_id)line(p,'本轮作品',title(t.target_id))
 if(r.gain)line(p,'目标收益',(r.gain.new_support.join('、')||'无新增目标支持')+' · 连续低收益 '+r.gain.low_yield)
 let facts=[]
 if(g.works!=null)facts.push('新增 '+g.works+' 篇，排除 '+(g.excluded||0)+' 篇')
 if(r.excluded_self)facts.push('过滤自引 '+r.excluded_self.length+' 条，新增可选关系 '+(g.edges||0)+' 条')
 if(r.queue)facts.push('待查关系 '+r.queue.length+' 条')
 if(g.located!=null)facts.push('已定位 '+g.located+' 条，缺失 '+g.missing+' 条。累计有效精读 '+g.effective_reads+' 篇，仍可选 '+g.remaining_papers+' 篇')
 if(g.verification)facts.push('已核验通过 '+(g.verification.verified||0)+' 人')
 if(r.stop)facts.push('主模型决定停止')
 if(facts.length)el(p,'p',facts.join(' · '),'result')
 if(r.registry_promotion)line(p,'首批名录优先',r.registry_promotion.title+' · 原排名 '+r.registry_promotion.queue_rank)
 if(t.scholar_verification)panel(p,'明确正评或中性实质引用的署名作者核验',t.scholar_verification)
 if(r.excluded_self?.length)panel(p,'排除的自引 · 共同作者与匹配依据',r.excluded_self)
 if(r.items&&t.tool==='investigate_papers')for(let v of r.items)line(p,v.title,[v.location,v.impact?.primary_purpose,...(v.summary||[])].filter(Boolean).join(' · '))
 calls(p,t.decisions)
 if(t.tool){
 panel(p,'工具输入 · 已校验参数',a)
 let logs=(t.logs||[]).map(l=>l.timestamp+' '+l.level+' '+l.message).join('\n')
 panel(p,'执行过程 · '+(t.logs||[]).length+' 条日志',logs||'此步骤没有额外日志')
 panel(p,'执行进展 · 结果与预算变化',{执行前:t.before,本轮进展:g,下一轮状态:t.after})
 panel(p,'工具输出',r)}
}
if(D.synthesis||D.summary.length){let p=block('summary','最终整合');calls(p,D.summary);if(D.synthesis)panel(p,'结论、证据与局限',D.synthesis)}
document.querySelector('#expand').onclick=()=>document.querySelectorAll('article:not([hidden]) details').forEach(x=>x.open=true)
document.querySelector('#reset').onclick=()=>document.querySelectorAll('details').forEach(x=>x.open=false)
document.querySelector('input').oninput=e=>{for(let a of section.children){a.hidden=!a.textContent.toLowerCase().includes(e.target.value.trim().toLowerCase());nav.querySelector('[href="#'+a.id+'"]').hidden=a.hidden}}
window.onscroll=()=>{let a=[...section.children].filter(x=>!x.hidden&&x.getBoundingClientRect().top<150).at(-1);nav.querySelectorAll('a').forEach(x=>x.classList.toggle('on',x.hash==='#'+a?.id))}
</script></html>"""


if __name__ == "__main__":
    import sys

    folder = Path(sys.argv[1])
    Trace(folder).render(read(folder / "run_manifest.json", {}).get("status", "running"))
