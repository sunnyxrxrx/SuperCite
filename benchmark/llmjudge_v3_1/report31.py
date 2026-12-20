import math
from collections import Counter
import course31 as c
import llmjudge_v2 as v
from llmjudge_v2 import esc,table,links
def radar(g,color):
 a=['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 548" role="img" aria-label="项目量表六维等级，满分 5 分"><rect width="680" height="548" fill="white"/>']
 def xy(i,r):return 340+math.sin(i*math.pi/3)*r,274-math.cos(i*math.pi/3)*r
 def t(x,y,s,col,sz=18,anchor='middle'):
  a.append(f'<text x="{x}" y="{y+sz*.36}" font-size="{sz}" fill="{col}" font-weight="600" text-anchor="{anchor}" font-family="Microsoft YaHei,Noto Sans CJK SC,sans-serif">{s}</text>')
 for j in range(1,6):a.append(f'<circle cx="340" cy="274" r="{j*42}" fill="none" stroke="#c8d5e0" stroke-width="1.3"/>')
 pos=[]
 for i,k in enumerate(c.CHECKS):
  x,y=xy(i,210)
  a.append(f'<path d="M340 274L{x} {y}" stroke="#d1dce5" stroke-width="1.2"/>')
  pos.append(xy(i,g[k]*42))
  x,y=xy(i,234)
  t(x,y,['证据支持','分析深度','任务覆盖','代表作筛选','严谨性','可读性'][i],'#1b3146',21,'middle' if i%3==0 else 'start' if i<3 else 'end')
 a.append('<polygon points="'+' '.join(f'{x},{y}' for x,y in pos)+f'" fill="{color}" fill-opacity="0.13" stroke="{color}" stroke-width="4" stroke-linejoin="round"/>')
 for i,(x,y) in enumerate(pos):
  a.append(f'<circle cx="{x}" cy="{y}" r="5.5" fill="{color}" stroke="white" stroke-width="2"/>')
  t(*xy(i,list(g.values())[i]*42-25),f'{list(g.values())[i]:.1f}',color,19)
 for j in range(1,6):
  x,y=xy(-.5,42*j);a.append(f'<circle cx="{x}" cy="{y}" r="10" fill="white" opacity=".9"/>');t(x,y,j,'#617184',14)
 return ''.join(a)+'</svg>'
CSS="""
body{background:#f0f4f7;font-family:system-ui,'Microsoft YaHei',sans-serif}main{max-width:1130px}header{background:#112b43;padding:30px 36px}h1{font-size:clamp(23px,3vw,30px);line-height:1.4}header small{letter-spacing:1.6px;color:#a2dbd6}
.top{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:15px}header p{margin:0;color:#dae8f1}
header b{font-size:42px;color:#9be7d6}nav{font-weight:600;padding:6px 4px}nav a{text-decoration:none}section{border-radius:14px;padding:25px 30px;margin:16px 0}
.duo{display:grid;grid-template-columns:49% 51%;align-items:center}.duo svg{width:100%;display:block}.duo td,.duo th{padding:11px 8px}.duo td:not(:first-child){text-align:right}.duo th:not(:first-child){text-align:right}
.warn{background:#fff7ec;border-left:4px solid #c27726;padding:11px 18px}.note{background:#ecf7f4;border-left:4px solid #208278;padding:12px 18px}
#checks summary{font-weight:650}#checks td:first-child{white-space:normal;width:30%}.ev summary{color:#1c415f}.ev[open]{background:#fafcfd;padding:8px 15px}details summary{line-height:1.6}
footer{padding:16px;color:#5b7080;font-size:13px;overflow-wrap:anywhere}h3{font-size:17px}
@media(max-width:780px){.duo{display:block}section,header{padding:16px}main{padding:10px}.duo td{min-width:55px}nav{gap:12px}header b{font-size:32px}}
"""
JS="""
const input=document.querySelector('#query'), entries=[...document.querySelectorAll('.ev')];
function filter(){for(const row of entries)row.hidden=!row.textContent.toLowerCase().includes(input.value.trim().toLowerCase())}
input.oninput=filter;
function jump(){const node=document.getElementById(location.hash.slice(1));if(node&&node.classList.contains('ev')){input.value='';filter();node.open=true;node.scrollIntoView()}}
window.addEventListener('hashchange',jump);jump();
"""
def url(h,t):
 return f'<a href="{esc(h)}" target="_blank" rel="noopener noreferrer">{esc(t)} ↗</a>' if h and h.startswith(('http://','https://')) else ''
def render(p,d):
 co=d['course'];a=co['details'];o=p['objective'];seed=d['mode']=='html'
 title='俞凯 · '+('三方向学术影响力调查' if seed else '语音合成学术影响力调查')
 badge=f'<b>{co["total"]:.1f} / 100</b>'
 top='Seed　·　页面材料评审' if seed else 'CitationClaw　·　运行包评审'
 out=['<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>'+title+' | LLMJudge v3.1</title><style>'+v.STYLE+CSS+'</style></head><body><main>']
 out.append(f'<header><small>LLMJUDGE V3.1　 /　课程版　 /　{top}</small><div class="top"><h1>{title}</h1>{badge}</div><p>2020—2026　·　{len(p["evidence"])} 条可见明细　·　{len(d["claims"])} '+('项方向归纳' if seed else '条结论')+'　·　30 个评分检查点</p></header>')
 out.append('<nav>'+''.join(f'<a href="#{i}">{s}</a>' for i,s in [('profile','六维评分'),('facts','材料核查'),('checks','评分依据'),('claims','结论复核'),('evidence','证据检索'),('method','评审说明')])+'</nav>')
 if co['issues']:
  out.append('<section><h2>证据核查提示</h2><div class="warn">总分按 30 个检查点的实得分加权计算。以下问题已在分项中评估，不再重复扣分。</div>')
  for msg in co['issues']:
   key=msg.split()[0];out.append('<p>'+(links([key]) if key.startswith('E') else f'<a href="#{esc(key)}">{esc(key)}</a>')+'　'+esc(msg[len(key):])+'</p>')
  if seed:out.append('<p>首代 GigaSpeech 的原论文于 2021 年提交，介绍英语语料。建议将其作为背景，分开核查 ' +url('https://arxiv.org/abs/2406.11546','GigaSpeech 2')+' 的署名和复用。'+url('https://arxiv.org/abs/2106.06909','首代论文')+'</p></section>')
 out.append('<section id="profile"><h2>六维评分</h2><div class="duo">'+radar(co['grades'],'#276aab')+'<div>'+table(['项目','等级 / 5','加权分','满分'],[[v.RULES[k][0],f'{co["grades"][k]:.1f}',f'{co["weighted"][k]:.1f}',v.RULES[k][1]] for k in c.CHECKS]+[['<strong>总分</strong>','',f'<strong>{co["total"]:.1f}</strong>',100]])+'<p class="muted">每项含五个检查点。各点按 0.0 至 1.0 评分，步长 0.1。维度等级除以 5，再乘以该项满分。</p></div></div></section>')
 out.append('<section id="facts"><h2>材料核查</h2>')
 if seed:
  out.append(table(['方向','总表声明','分类小计','可见卡片'],[[n,x['reported'],x['category_sum'],x['displayed']] for n,x in zip(['语音识别','语音合成','口语对话'],o['areas'].values())]+[['合计',o['table_total'],o['table_category_sum'],o['visible']]]))
  out.append('<p>总表与页面明细相差 9 条。17 张卡片中有 15 张兼有摘录与链接，9 张标明原文位置。部分摘录为转述。E012 缺摘录，E013 缺卡片来源链接。</p><p>建议将原作者实验、团队内部扩展、独立施引论文分别列示。口语对话部分还需要能证明后续采用或扩展的论文正文。</p>')
 else:
  out.append(table(['代表作','采集关系','处理关系','有证据的论文','报告引文'],[[esc(w['title'].split(':')[0]),w['collected'],w['processed'],w['with_evidence'],w['quotes']] for w in o['works']]))
  out.append('<p>共处理 74 条引用关系，涉及 73 篇论文，其中 60 篇取得证据。91 条引文均匹配原始运行记录，73 条含全文链接。剩余 18 条有论文标识和页码。内部匹配不等于重新查阅全文。</p><p>建议将 E045 所述的复用限定到评测集构建，并注明 E043 的方法启发来自多项研究。</p>')
 direct=[i for i,x in d['labels'].items() if x['label']=='direct'];joint=[i for i,x in d['labels'].items() if x['label']=='joint']
 out.append(f'<div class="note">可见材料中，直接肯定 {len(direct)} 条 {links(direct)}，共同肯定 {len(joint)} 条 {links(joint)}。'+('该结果仅限可见卡片。' if seed else '共同评价无法拆分各方法的独立贡献。')+'</div></section>')
 out.append('<section id="checks"><h2>30 个评分检查点</h2>')
 for k,qs in c.CHECKS.items():
  out.append(f'<details><summary>{v.RULES[k][0]}　{co["grades"][k]:.1f} / 5</summary>'+table(['检查点','分值','依据'],[[esc(q),f'{x["value"]:.1f}',esc(x['reason'])+' '+links(x['refs'])] for q,x in zip(qs,a['checks'][k])])+'</details>')
 out.append('</section><section id="claims"><h2>结论复核</h2>')
 if seed:out.append('<p>按研究方向将三个归纳段关联到相应卡片。编号由评测程序生成，原报告未逐条标注。</p>')
 else:out.append('<p>34 条有原文支持，15 条建议限定，其中 6 条为局部措辞问题，9 条涉及范围、归属或补证。</p>')
 for i,x in v.claimmap(p).items():
  z=d['claims'][i];u=a['qualifications'].get(i)
  out.append(f'<details id="{i}"><summary>{i}　<strong>{v.CLAIM_LABELS[z["label"]]}</strong>　'+esc(z['reason'])+'</summary><p>'+esc(x['text'])+'</p>'+links(x['refs'])+('<p>'+esc(u['reason'])+'</p>' if u else '')+'</details>')
 out.append('</section><section id="evidence"><h2>证据检索</h2><input id="query" aria-label="检索原文" placeholder="按编号、标题或关键词查找">')
 for i,x in p['evidence'].items():
  y=d['labels'][i]
  out.append(f'<details class="ev" id="ev-{i}"><summary>{i}　'+esc(x['summary'] if seed else x['title'])+'</summary><p>'+esc(x['title'] if seed else x['target'])+'</p><blockquote>'+esc(x['quote'] or '未展示摘录')+'</blockquote><p>原报告　'+esc(x['summary'])+'</p><p><strong>'+v.CLASSES[y['label']]+'</strong>　'+esc(y['reason'])+'</p>')
  if x['context']:out.append('<p class="muted">'+esc(x['context'])+'</p>')
  out.append('　'.join(url(h,'原报告来源') for h in x.get('links',[x['link']])))
  if seed:out.append('<p>'+'　'.join(url(h,'核查来源 '+str(n)) for n,h in enumerate(d['audit'][i]['sources'],1))+'</p>')
  out.append('</details>')
 out.append('</section><section id="method"><h2>评审说明</h2><p>'+esc(d['input_name'])+'</p><p>'+esc(d['note'])+' '+('HTML 与已存档的核查对象逐字节相同，复用逐项记录并抽查关键论文作者。核查来源与报告原文分列，未将外部资料补入原报告。无完整运行日志，无法计算全文获取率。' if seed else '评分对象为本次语音合成方向的调查包。')+'</p><details><summary>量表规则</summary>'+''.join('<p>'+esc(t)+'</p>' for t in c.POLICY)+'</details></section><footer>量表指纹　'+esc(c.RUBRIC_ID)+'</footer></main><script>'+JS+'</script></body></html>')
 return ''.join(out)
