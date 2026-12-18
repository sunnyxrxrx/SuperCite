from pathlib import Path
p=Path('scripts/yu_report.py')
s=p.read_text('utf8').replace(" x['authors']=list(c['authors'].values())",""" if x['evidence_id']=='N04':x['author_identity_source']='https://audiocc.sjtu.edu.cn/en/members/yanmin.qian'
 if x['evidence_id']=='N07':x['author_identity_source']='https://www.cse.iitm.ac.in/~miteshk/index.html'
 x['authors']=list(c['authors'].values())""").replace(" if i==2:page+=",''' if i==1:page+='<p><b>共同作者线索</b>　<a href="https://audiocc.sjtu.edu.cn/en/members/yanmin.qian">Yanmin Qian</a> 是上海交大教授、IEEE 信号处理学会最佳论文奖获得者。他同时署名原作与 N04，故把该扩展归入有作者交集的研究。</p>'
 if i==2:page+='<p><b>独立团队线索</b>　IN-F5 的合著者 <a href="https://www.cse.iitm.ac.in/~miteshk/index.html">Mitesh M. Khapra</a> 负责印度理工学院马德拉斯分校 AI4Bharat 实验室。N07 所述适配工作归于论文团队。</p>'
 if i==2:page+=''').replace('头衔只核对上文两人','身份按机构主页和施引署名交叉核对，仅覆盖上文四人')
p.write_text(s,'utf8')
