from pathlib import Path
p=Path('scripts/yu_report.py')
s=p.read_text('utf8').replace('for x in ev:\n t=x',"""w8=groups[ids[1]]['W3134831347']
ev.append(dict(evidence_id='N08',target_work_id=ids[1],citing_work_id=w8['id'],citing_title=w8['title'],source_url=w8['pdf'],location='PDF p.13 · Method',quote='We used AAM-Softmax as the loss function [32].',citation_type='method_adoption',reason='Zhong 等明确采用 AAM-Softmax。第 16 页参考文献 [32] 指向 Margin Matters。',origin='本轮智能体 · 第 5 轮',author_identity_source=''))
for x in ev:
 t=x""").replace(" if x['evidence_id']=='N03':", " if x['evidence_id']=='N03':").replace(" if x['evidence_id']=='P01_E03':"," if x['evidence_id']=='N08': x['version']='efc515a813d567adb80832b2233b0f7f3600b87996aa2a62c4ef8d76f1b14e66'\n if x['evidence_id']=='P01_E03':")
s=s.replace('Han 等进一步','Zhong 等在实验方法部分直接写明以 AAM-Softmax 作为损失函数，并单独标注该文 [32]。Han 等进一步').replace('17 条</span>','{len(ev)} 条</span>').replace('本轮 7 条新增证据','本轮 8 条新增证据').replace('份本轮可解析 PDF','份独立抽样可解析 PDF').replace('解析 {sum','独立抽样解析 {sum').replace('历史记录均核对','其中 N01–N07 来自独立抽样，N08 来自智能体额外读取的出版商 PDF，不计入上述 63 份。历史记录均核对').replace('<a href="requests.json">','<a href="agent_runs.json">智能体过程</a><a href="requests.json">')
p.write_text(s,'utf8')
for file in ['.deps/package.py','.deps/test_view.py']:
 p=Path(file)
 p.write_text(p.read_text('utf-8-sig').replace('==17','==18').replace("'主要发现',7","'主要发现',8").replace("'全部',17","'全部',18"),'utf8')
