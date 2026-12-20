"""Parse the supplied HTML without executing it, and apply the unchanged v2 score functions."""
import argparse, re, hashlib, json, random
from html.parser import HTMLParser
from collections import Counter
from pathlib import Path
import llmjudge_v2 as j

class Element:
    def __init__(self,tag,attrs):
        self.tag,self.attrs,self.children=tag,dict(attrs),[]
    def text(self):
        return ' '.join(''.join(c if isinstance(c,str) else c.text()+' ' for c in self.children).split())
    def find(self,tag=None,cls=None,section=None):
        for c in self.children:
            if isinstance(c,str):
                continue
            if (not tag or c.tag==tag) and (not cls or cls in c.attrs.get('class','').split()) and (not section or section==c.attrs.get('id')):
                yield c
            yield from c.find(tag,cls,section)
    def first(self,*args,**kwargs):
        return next(self.find(*args,**kwargs))
    def get(self,*args,**kwargs):
        item=next(self.find(*args,**kwargs),None)
        return item.text() if item else ''
class Tree(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack=[Element('root',[])]
    def handle_starttag(self,tag,attrs):
        child=Element(tag,attrs)
        self.stack[-1].children.append(child)
        if tag not in 'meta link hr br img input source wbr area base col embed param track'.split():
            self.stack.append(child)
    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,0,-1):
            if self.stack[i].tag==tag:
                del self.stack[i:]
                break
    def handle_data(self,data):
        self.stack[-1].children.append(data)

AREAS=dict(asr='语音识别',tts='语音合成',dlg='口语对话')
TYPES=dict(ME='方法采用',DE='方法扩展',DR='数据复用',BG='背景提及',NG='负向讨论',UK='缺全文未知')
def parse(path):
    raw=Path(path).read_bytes()
    tree=Tree()
    tree.feed(raw.decode('utf-8-sig'))
    root=tree.stack[0]
    cards={}
    stats={}
    claim_sections=[]
    report={}
    table=[[int(x.text()) for x in row.find('td',cls='count')] for row in root.first('tbody').find('tr')]
    assert len(table)==4 and all(len(x)==7 for x in table)
    for area,counts in zip(AREAS,table):
        sec=root.first(section=area)
        report[area]=sec.get('p')
        visible=Counter()
        for el in sec.find('div','ev'):
            i=f'E{len(cards)+1:03d}'
            badge=el.first('span','ev-badge')
            code=badge.attrs['class'].split()[-1]
            visible[code]+=1
            notes=[sp.text() for sp in el.first('div','meta').find('span')]
            links=[a.attrs['href'] for a in el.find('a') if re.match('https?://',a.attrs.get('href',''))]
            source=el.get(cls='src')
            quote=el.get(cls='quote')
            title=el.get('h4')
            position=next((x.split(':',1)[-1].strip() for x in notes if x.startswith('原文位置:')),'')
            relation='html:'+area+':'+title
            cards[i]=dict(id=i,area=area,target=AREAS[area],title=source,summary=title,quote=quote,
                          section=position,notes=notes,links=links,link=links[0] if links else '',
                          purpose=badge.text(),code=code,explicit_positive=any(x.startswith('正面评价:') for x in notes),
                          sentiment='正面' if any(x.startswith('正面评价:') for x in notes) else '未明确标注',
                          context=' '.join(notes),relation=relation,citing_id=links[0] if links else source,
                          key=j.fingerprint([relation,quote]))
        stats[area]=dict(reported=counts[-1],category_sum=sum(counts[:-1]),categories=dict(zip(TYPES,counts[:-1])),
                         displayed=sum(visible.values()),display_categories={k:visible[k] for k in TYPES},
                         difference=counts[-1]-sum(visible.values()))
    for area,block in zip(AREAS,root.find('div','finding')):
        claim_sections.append(dict(scope=area,text=block.get('h3')+'。'+block.get('p'),
                       refs=[k for k,x in cards.items() if x['area']==area],mapping='按方向关联，原报告未标引文编号'))
    task=dict(name='俞凯',published_name='Kai Yu',institution='上海交通大学',target_years=[2020,2026],
              required_topics=list(AREAS.values()),goals=['调查2020—2026年三个方向的学术影响，核查后续论文中的方法采用、扩展和明确正面评价。'])
    obj=dict(sha256=hashlib.sha256(raw).hexdigest(),table_total=table[-1][-1],table_category_sum=sum(table[-1][:-1]),
             visible=len(cards),areas=stats,unaccounted=table[-1][-1]-len(cards),
             has_excerpt=sum(bool(x['quote']) for x in cards.values()),has_link=sum(bool(x['links']) for x in cards.values()),
             excerpt_and_link=sum(bool(x['quote'] and x['links']) for x in cards.values()),
             has_location_field=sum(bool(x['section']) for x in cards.values()),
             cards_missing_link=[k for k,x in cards.items() if not x['links']],
             cards_missing_excerpt=[k for k,x in cards.items() if not x['quote']],
             labels=dict(Counter(x['purpose'] for x in cards.values())),
             reported_categories=dict(zip(TYPES,table[-1][:-1])),
             claim_mapping='按方向整理，非 HTML 原有证据编号',usage=None,fulltext_attempts=None)
    data=dict(title=root.get('title'),header=root.get('header'),overview=root.first(section='overview').text(),
              contents=report,claims=claim_sections,statistics=root.first('table').text(),
              limits=root.first(section='limits').text())
    return dict(task=task,report=data,evidence=cards,objective=obj)

