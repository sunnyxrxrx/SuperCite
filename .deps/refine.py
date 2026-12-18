from pathlib import Path
p=Path('scripts/yu_report.py')
s=p.read_text('utf-8-sig').replace(" x['retracted']=c['is_retracted']",""" x['retracted']=c['is_retracted']
 x['quote']=''.join(a for a in x['quote'] if a.isprintable() or a=='\\n')
 if x['evidence_id']=='N03': x['quote']='where τ'+x['quote'].split('where τ')[-1].split('In addition')[0]
 x['version']=next((p['sha256'] for p in pdf if p['id']==c['id'] and p['url']==x['source_url']), 'OpenAlex 留存版本，见定位字段')
 if x['evidence_id']=='P01_E03':x['reason']='[6] 是介绍鲁棒性的背景引用。配置来源 [10] 对应另一项研究。'
 if x['evidence_id']=='P02_E02':x['reason']='WeSpeaker 并列引用两项工作说明所支持的间隔损失，无法单独归因。'
 x['decision']='主要发现' if x['citation_type'] in ['局部采用','扩展','method_adoption'] else ('有限评价' if x['evidence_id'] in ('N01','P03_E04') else '对照或待定')""")
s=s.replace("sorted(subset,key=lambda x:x['origin']!='本轮 PDF')","sorted(subset,key=lambda x:['主要发现','有限评价','对照或待定'].index(x['decision']))").replace("{x['evidence_id']} · {lab}","{x['evidence_id']} · {lab} · {x['decision']}").replace("10 条历史复核记录","只有可定位的采用或扩展进入主要发现。限定条件下的评价另标，单纯基准、背景和含糊并引留作对照。10 条历史复核记录")
s=s.replace("同页 Table 8","Table 8")
s=s.replace("save('evidence.json',ev)","""for x in ev:
 if x['evidence_id']=='P03_E04':x['reason']=x['reason'].replace('同页 Table 8','本轮 PDF 第 13 页 Table 8')
save('evidence.json',ev)""")
p.write_text(s,'utf8')
