import json,sys,csv
from html import escape as h
from pathlib import Path
D=Path(sys.argv[1])
def read(f):return json.loads((D/f).read_text('utf8'))
def save(f,d):(D/f).write_text(json.dumps(d,ensure_ascii=False,indent=1),'utf8')
ids=['W2515753980','W3010925296','W4412945617']
pub=read('publications.json')
works=[next(w for w in pub if w['id']==k and 'A5043098653' in w['authors']) for k in ids]
save('selection.json',dict(author=dict(name='Kai Yu',authorId='A5043098653',source='openalex'),citation_source='openalex',selected_publications=[dict(title=w['title'],abstract=read('abstracts.json')['abstracts'][w['id']],openalex_id=w['id'],doi=w['doi'],year=w['publication_year'],cited_by_count=w['cited_by_count'],citationCount=w['cited_by_count'],authors=[dict(name=n,openalex_id=a) for a,n in w['authors'].items()],citation_index='openalex',selection_reason='跨方向预选并核对作者及被引排名') for w in works]))
groups={k:{x['id']:x for x in read(k+'.json')} for k in ids}
pdf=read('pdf.json')+read('focused.json')
ev=read('reviewed.json')
for x in ev:
 x['origin']='12月7日留存复核'
 x['citing_work_id']=x['citing_work_id'].split('/')[-1]
 x['author_identity_source']=''
ev[0]['author_identity_source']='https://www.imperial.ac.uk/events/128008/ai-for-you-and-i/'
ev[2]['author_identity_source']='https://people.ece.uw.edu/ostendorf/'
for k,term,kind,why in [
 ('W2605138598','speech recognition [11]','background','Grais 与 Plumbley 将其列为 CNN 成功用于语音识别的例子，未说明复用网络。书目见第 4 页。'),
 ('W3036032025','padding strategy','局部采用','Yuan 等在电网事件识别中引用 [21] 解释边界填充。第 8 页书目对应目标论文，不能据此认定填充技术由该论文首创。'),
 ('W3137249133','training process [88]','方法说明','Bai 与 Zhang 在综述中借 [88] 解释缩放因子避免训练梯度过小的作用，书目见第 33 页。'),
 ('W4388579618','loss-gate threshold','扩展','Han 等把动态门限引入带角度间隔的分类损失，筛选参与参数更新的样本。第 12 页 [45] 对应目标论文。'),
 ('W4416526676','backbone for our modifications','扩展','Sun 等明确以 F5-TTS 为骨干，将输出概率化后引入 GRPO 强化学习，第 5 页另列原版对照。'),
 ('W4415250080','dropping audio prompt transcripts','扩展','Liu 等去掉提示音频对应的转写文本，用于跨语言零样本克隆。俞凯共同署名。'),
 ('W7225150314','expanding its vocabulary','扩展','Varadhan 等扩展词表并比较训练策略，将模型适配到印度多种语言。')]:
 p=next(t for t in pdf if t['id']==k)
 j,s=next((j,s) for j,s in p.get('contexts',[])+p['hits'] if term in s)
 ev.append(dict(target_work_id=p['target'],citing_work_id=k,citing_title=p['title'],source_url=p['url'],location='PDF p.'+str(j),quote=s,citation_type=kind,reason=why,evidence_id='N'+str(len(ev)-9).zfill(2),origin='本轮 PDF',author_identity_source=''))
w8=groups[ids[1]]['W3134831347']
ev.append(dict(evidence_id='N08',target_work_id=ids[1],citing_work_id=w8['id'],citing_title=w8['title'],source_url=w8['pdf'],location='PDF p.13 · Method',quote='We used AAM-Softmax as the loss function [32].',citation_type='method_adoption',reason='Zhong 等明确采用 AAM-Softmax。第 16 页参考文献 [32] 指向 Margin Matters。',origin='本轮智能体 · 第 5 轮',author_identity_source=''))
for x in ev:
 t=x['target_work_id']
 c=groups[t][x['citing_work_id']]
 if x['evidence_id']=='N04':x['author_identity_source']='https://audiocc.sjtu.edu.cn/en/members/yanmin.qian'
 if x['evidence_id']=='N07':x['author_identity_source']='https://www.cse.iitm.ac.in/~miteshk/index.html'
 x['authors']=list(c['authors'].values())
 x['overlap']=list(sorted(set(c['authors'])&set(works[ids.index(t)]['authors'])))
 x['retracted']=c['is_retracted']
 x['quote']=''.join(a for a in x['quote'] if a.isprintable() or a=='\n')
 if x['evidence_id']=='N03': x['quote']='where τ'+x['quote'].split('where τ')[-1].split('In addition')[0]
 x['version']=next((p['sha256'] for p in pdf if p['id']==c['id'] and p['url']==x['source_url']), 'OpenAlex 留存版本，见定位字段')
 if x['evidence_id']=='N08': x['version']='efc515a813d567adb80832b2233b0f7f3600b87996aa2a62c4ef8d76f1b14e66'
 if x['evidence_id']=='P01_E03':x['reason']='[6] 是介绍鲁棒性的背景引用。配置来源 [10] 对应另一项研究。'
 if x['evidence_id']=='P02_E02':x['reason']='WeSpeaker 并列引用两项工作说明所支持的间隔损失，无法单独归因。'
 x['decision']='主要发现' if x['citation_type'] in ['局部采用','扩展','method_adoption'] else ('有限评价' if x['evidence_id'] in ('N01','P03_E04') else '对照或待定')
 assert not x['retracted']
for x in ev:
 if x['evidence_id']=='P03_E04':x['reason']=x['reason'].replace('同页 Table 8','本轮 PDF 第 13 页 Table 8')
save('evidence.json',ev)
with (D/'evidence.csv').open('w',encoding='utf-8-sig',newline='') as f:
 writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for x in ev for k in x)))
 writer.writeheader()
 writer.writerows(ev)
names=['噪声鲁棒识别','说话人验证','零样本语音合成']
body=[
'Qian 等研究了深层卷积网络在噪声环境下的语音识别表现。Zhang 等的综述在 Aurora-4 基准表中列出该系统 8.81% 的词错误率。Grais 与 Plumbley 将它视为 CNN 成功应用的例子。跨到电网事件识别，Yuan 等只借鉴了边界填充这一局部做法，尚无证据表明他们移植了整套网络。',
'Xiang 等研究如何用类别间隔增强说话人嵌入的区分度。Desplanques 等的 ECAPA-TDNN 训练采用 AAM-softmax，间隔为 0.2、缩放为 30，同时引用了两项工作。Zeinali 等明确引用该文解释 AAM 如何进入说话人验证，并用于微调。Zhong 等在实验方法部分直接写明以 AAM-Softmax 作为损失函数，并单独标注该文 [32]。Han 等进一步在损失上设置动态门限，让低于门限的样本参与更新。后者与原作有共同作者。',
'Chen 等用流匹配生成语音，并用 ConvNeXt 改善文本表示。Sun 等的 F5R-TTS 直接改造其生成骨干，引入强化学习。Varadhan 等的 IN-F5 则从扩充词表入手适配印度语言。Liu 等取消提示音频的转写要求，属于俞凯参与的团队延伸。上述研究没有证明每一项改动都依赖原作的 Sway Sampling。']
labels=dict(background='背景',unknown='未知',baseline_comparison='基准比较',method_adoption='方法采用')
total=sum(map(len,groups.values()))
unique=len(set().union(*groups.values()))
ok=sum('pages' in x for x in pdf)
eco=read('../network_yu/ecosystem.json')['summary']
repo=next(x for x in csv.DictReader((D/'../network_yu/github/repositories.csv').open(encoding='utf-8-sig')) if x['repository']=='SWivid/F5-TTS')
page=f'''<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>俞凯｜三篇代表作的后续影响</title>
<style>body{{margin:auto;max-width:950px;background:#f6f5f0;color:#152e39;font:17px/1.85 system-ui;padding:4vw}}header,section{{padding:clamp(18px,4vw,42px);margin:20px 0;background:white;border-radius:14px}}header{{background:#123444;color:white}}h1,h2{{line-height:1.35}}header a{{color:#8ce4cf}}a,b,small{{color:#006b65}}article{{border-top:1px solid #ddd;padding:16px 0;overflow-wrap:anywhere}}summary{{cursor:pointer}}small,summary{{font-size:14px}}blockquote{{margin:12px;padding-left:14px;border-left:3px solid #e3b368;white-space:pre-wrap}}nav a{{margin-right:20px}}@media print{{section,header{{padding:0}}article{{break-inside:avoid}}}}select,button{{font:inherit;font-size:15px;background:#eef6f4;border:1px solid #8ebbb0;border-radius:6px;padding:5px;color:#13453f}} article[hidden]{{display:none}}</style>
<header>学术影响调研　/　上海交通大学 · 俞凯　/　{read('requests.json')[0][0][:10]}
<h1>三篇语音研究如何被后续团队使用</h1>
<p>最明确的技术延伸出现在说话人验证与语音合成中。后续团队将动态样本筛选引入间隔损失，也直接改造了 F5-TTS 的生成骨干。噪声识别论文的影响更多体现在基准比较与局部设计上。</p>
<strong>{len(pub)} 条作品记录　·　{total} 条施引关系　·　{unique} 个施引 ID　·　{ok} 份独立抽样可解析 PDF　·　{len(ev)} 条精选证据</strong>
<nav><a href="#p0">识别</a><a href="#p1">验证</a><a href="#p2">合成</a><a href="#eco">开源生态</a><a href="#audit">覆盖与数据</a></nav></header>
<section><h2>为什么选这三篇</h2>沿用既有研究清单，每个语音任务选一篇，兼顾不同年代与技术路线。逐篇核对 <a href="https://openalex.org/A5043098653">OpenAlex 作者 ID</a>，三篇均进入本次作者记录按被引数降序排列的前十。未逐条消歧其余作品，排名受同名合并及版本拆分影响。F5-TTS 按 2024 年预印本公开时间判断先后，正式版发表于 2025 年。<p><label>筛选证据　<select id="filter"><option>全部</option><option>主要发现</option><option>有限评价</option><option>对照或待定</option><option>未见共同作者</option></select></label>　<button id="expand">展开全部原文</button>　<span id="count" aria-live="polite">{len(ev)} 条</span></p></section>'''
for i,w in enumerate(works):
 k=ids[i]
 g=groups[k]
 batch=[p for p in pdf if p['target']==k]
 subset=[x for x in ev if x['target_work_id']==k]
 page+=f"""<section id=p{i}><small>0{i+1}　/　{w['publication_year']}　·　作者记录第 {pub.index(w)+1} 位</small><h2>{names[i]}</h2><a href="https://openalex.org/{k}">{h(w['title'])}</a><p>{body[i]}</p>"""
 if i==0:page+='''<p><b>重要学者参与的研究</b>　综述合著者 <a href="https://www.imperial.ac.uk/events/128008/ai-for-you-and-i/">Björn Schuller</a> 为 IEEE、ISCA Fellow。另一篇由美国国家工程院院士 <a href="https://people.ece.uw.edu/ostendorf/">Mari Ostendorf</a> 合著的论文仅用 [6] 说明深度学习的鲁棒性，配置沿用指向 [10]。共同署名无法证明学者本人作出特定评价。</p>'''
 if i==1:page+='<p><b>共同作者线索</b>　<a href="https://audiocc.sjtu.edu.cn/en/members/yanmin.qian">Yanmin Qian</a> 是上海交大教授、IEEE 信号处理学会最佳论文奖获得者。他同时署名原作与 N04，故把该扩展归入有作者交集的研究。</p>'
 if i==2:page+='<p><b>独立团队线索</b>　IN-F5 的合著者 <a href="https://www.cse.iitm.ac.in/~miteshk/index.html">Mitesh M. Khapra</a> 负责印度理工学院马德拉斯分校 AI4Bharat 实验室。N07 所述适配工作归于论文团队。</p>'
 if i==2:page+='<p><b>评价有条件</b>　CosyVoice 3 第 12–13 页显示，英转中时 F5-TTS 的说话人相似度为 64.2，高于 Spark-TTS 的 48.4，但词错误率仍逊于 CosyVoice 3。Qwen 系列的基准表只说明参与比较。</p>'
 page+=f"""<small>索引被引 {w['cited_by_count']}　/　取回 <a href="{k}.json">{len(g)} 个 ID</a>　/　独立抽样解析 {sum('pages' in p for p in batch)} 份 PDF　/　展示 {len(subset)} 条</small>"""
 for x in sorted(subset,key=lambda x:['主要发现','有限评价','对照或待定'].index(x['decision'])):
  lab=labels.get(x['citation_type'],x['citation_type'])
  overlap='存在共同作者' if x['overlap'] else '未见重合作者 ID'
  page+=f"""<article data-decision="{x['decision']}" data-overlap="{int(bool(x['overlap']))}"><b>{x['evidence_id']} · {lab} · {x['decision']}</b>　{h('、'.join(x['authors'][:2]))} 等<br><a href="{h(x['source_url'])}">{h(x['citing_title'])}</a><br><small>{x['origin']} · {overlap} · {x['location']}</small><details><summary>查看原文与判读依据</summary>{h(x['reason'])}<blockquote>{h(x['quote'])}</blockquote></details></article>"""
 page+='</section>'
page+=f'''<section id=eco><h2>开源生态｜从论文到可复用模型</h2><a href="https://github.com/SWivid/F5-TTS">SWivid/F5-TTS</a> 的 README 声明为原论文实现，本次 GitHub 读取为 {repo['stars']} 星、{repo['forks']} 个分叉。生态分支另查 StoryTTS 和 MBS，范围与三篇论文不同。采集到 {eco['derivative_models']} 个衍生模型，样本近 30 日下载量的 {eco['top3_share']}% 集中在前三项。下载量不能换算为用户数或引用量。活动采集状态为 {eco['activity_status']}，含历史快照及人工核验示例，有 {eco['license_conflicts']} 处许可标注冲突。<p><a href="../network_yu/index.html">查看项目、衍生模型和采集来源 →</a></p></section>
<section><h2>智能体如何核查引用</h2>主批次每篇取 100 条，过滤 43 条明确自引后保留 257 条关系。由于缺少 SPECTER2 权重，本轮按标题和摘要的 TF-IDF 词组相似度辅助排序，可能低估同义表述。主批次未载入三篇目标摘要，补充批次已补齐。智能体运行 15 轮，尝试 6 篇，取得 4 份 PDF，复核 13 个段落。另两篇下载超时，保留未知。F5R-TTS 后经独立采集确认，见 N05。不同批次存在重叠，不合计覆盖数。候选学者的自动核验未得出明确荣誉结论。<p><a href="../yu_agent3/scholar_dashboard.html">原生看板</a>　<a href="../yu_agent3/investigation.html">逐轮调查过程</a></p></section><section id=audit><h2>筛选与未知事项</h2>按 OpenAlex 施引关系分页，每篇按被引量优先抽取 arXiv、ACL Anthology 和 ISCA 的未撤稿 PDF 各至多 20 份，另定向补查三篇 F5 变体。共尝试 {len(pdf)} 份，失败 {len(pdf)-ok} 份，{sum(bool(p['hits']) for p in pdf)} 份匹配标题或模型名。机器提取的邻近编号可能误配，仅将核对过的片段写入证据表。其余未判定，不能按比例推断总体。索引计数与可检索关系数有差异，原因未确认。
<p>只有可定位的采用或扩展进入主要发现。限定条件下的评价另标，单纯基准、背景和含糊并引留作对照。10 条历史复核记录与本轮 8 条新增证据分列，其中 N01–N07 来自独立抽样，N08 来自智能体额外读取的出版商 PDF，不计入上述 63 份。历史记录均核对了本轮施引 ID。正文未逐篇重新核查。共同作者按 OpenAlex ID 标记，长作者名单可能截断。身份按机构主页和施引署名交叉核对，仅覆盖上文四人，其余未知。未确认重要学者本人明确背书。部分历史全文链接需要 OpenAlex 授权。</p>
<nav><a href="evidence.csv">证据 CSV</a><a href="evidence.json">证据 JSON</a><a href="agent_runs.json">智能体过程</a><a href="requests.json">请求日志</a><a href="publications.json">作品池</a><a href="pdf.json">PDF 片段</a><a href="focused.json">定向补查</a><a href="../network_yu/github/manifest.json">GitHub 日志</a></nav></section></html>'''
page=page.replace('</html>', '''<script>
const q=document.querySelector('#filter'), b=document.querySelector('#expand');
q.onchange=()=>{let n=0;document.querySelectorAll('article').forEach(a=>{
a.hidden=!(q.value==='全部'||q.value===a.dataset.decision||(q.value==='未见共同作者'&&a.dataset.overlap==='0')); if(!a.hidden)n++;
});document.querySelector('#count').textContent=n+' 条';};
b.onclick=()=>{const show=b.textContent.startsWith('展开'); document.querySelectorAll('details').forEach(a=>a.open=show); b.textContent=show?'收起全部原文':'展开全部原文';};
</script></html>''')
assert 'id="filter"' in page
(D/'index.html').write_text(page,'utf8')
print(total,unique,len(pdf),ok,len(ev))



