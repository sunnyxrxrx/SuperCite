"""Deterministic, source-preserving reading tools. Never downloads or calls an LLM."""
import copy
import re
from citationclaw.core.unified_citations import citation_contexts, target_references


class DocumentReader:
    def __init__(self,document=None,*,identity=None,budget=8000):
        if budget<1:raise ValueError("Reading budget must be positive")
        self.document,self.identity,self.budget=document,identity or {},budget
        self.used=0

    def _result(self,items,level,**extra):
        result=[];blocked_by_marker=False
        for item in items:
            remaining=max(0,self.budget-self.used)
            if not remaining:break
            value=copy.deepcopy(item);text=str(value.get("text") or "")
            if value.get('citation_marker') and len(value['citation_marker'])>remaining:
                blocked_by_marker=True;break
            start=0
            if len(text)>remaining:
                marker=value.get("citation_marker")
                position=text.find(marker) if marker else 0
                start=max(0,position-remaining//2) if position>=0 else 0
                start=min(start,max(0,len(text)-remaining))
            value["text"]=text[start:start+remaining]
            value["truncated"]=start>0 or start+remaining<len(text)
            value["extracted_text_span"]=[start,start+len(value["text"])]
            self.used+=len(value["text"])
            result.append(value)
        return {"level":level,"items":result,"used_chars":self.used,"budget_chars":self.budget,
                "budget_exhausted":self.used>=self.budget or blocked_by_marker,**extra}

    @staticmethod
    def _unit(p):
        return {k:copy.deepcopy(p.get(k)) for k in ("paragraph_id","table_id","section_id","section_title","text","source_locator","citation_mentions")}

    def get_document_overview(self):
        doc=self.document
        info=self.identity if doc is None else doc.to_dict()
        return self._result([{"text":info.get("abstract") or "","title":info.get("title"),"authors":info.get("authors",[]),
            "document_id":info.get("document_id"),"canonical_paper_id":info.get("canonical_paper_id"),
            "sections":[{"section_id":s['section_id'],"title":s.get('title')} for s in info.get('sections',[])],
            "fulltext_loaded":doc is not None}],0)

    def find_reference(self,target):
        if self.document is None:return self._result([],0,status="document_not_loaded")
        return self._result([{**{k:r.get(k) for k in ('reference_id','title','year','doi','arxiv_id','reference_label','source_locator')},"text":r['raw_reference']} for r in target_references(self.document,target)],1)

    def locate_citation(self,target):
        if self.document is None:return self._result([],0,status="document_not_loaded")
        items=[]
        for c in citation_contexts(self.document,target):
            if c.get('match_type')!='direct':continue
            value=dict(c);text=c['text'];marker=c.get('citation_marker')
            if c.get('table_id'):
                table=next((t for t in self.document.tables if t['table_id']==c['table_id']),{})
                cells=[(i,cell) for row in table.get('rows',[]) if row.get('text')==text for i,cell in enumerate(row.get('cells',[])) if marker and marker in cell]
                if len(cells)==1:
                    value.update(reading_unit='table_cell',cell_index_in_extracted_row=cells[0][0]);text=cells[0][1]
            elif marker:
                parts=re.split(r'(?<=[.!?])\s+(?=[A-Z])',text)
                text=next((part for part in parts if marker in part),text)
            value['text']=text;items.append(value)
        return self._result(items,1)

    def get_paragraph(self,paragraph_id):
        items=[self._unit(p) for p in self.document.paragraphs if p['paragraph_id']==paragraph_id] if self.document else []
        return self._result(items,2,status='ok' if items else 'not_found')

    def get_neighbor_paragraphs(self,paragraph_id,radius=1):
        if not 0<=radius<=5:raise ValueError('Neighbor radius must be 0..5')
        paragraphs=self.document.paragraphs if self.document else []
        index=next((i for i,p in enumerate(paragraphs) if p['paragraph_id']==paragraph_id),None)
        if index is None:return self._result([],2,status='not_found')
        source=paragraphs[index]
        if self.document.source_type=='pdf' and (source.get('source_locator') or {}).get('block_index') is None:
            return self._result([],2,status='unknown_pdf_adjacency')
        neighbors=[self._unit(p) for i,p in enumerate(paragraphs[max(0,index-radius):index+radius+1],max(0,index-radius)) if i!=index]
        return self._result(neighbors,2,adjacency='document_extraction_order')

    def get_section(self,section_id):
        paragraphs=[self._unit(p) for p in self.document.paragraphs if section_id and p.get('section_id')==section_id] if self.document else []
        tables=[self._unit(t) for t in self.document.tables if section_id and t.get('section_id')==section_id] if self.document else []
        return self._result(paragraphs+tables,3,status='ok' if paragraphs or tables else 'not_found',order='grouped_extraction_units')

    def get_table(self,table_id):
        table=next((t for t in self.document.tables if t['table_id']==table_id),None) if self.document else None
        if not table:return self._result([],2,status='not_found')
        items=[{'table_id':table_id,'text':table.get('caption') or '', 'source_locator':table.get('source_locator'),'kind':'caption'}]
        items.extend({'table_id':table_id,'text':r['text'],'source_locator':r.get('source_locator'),'kind':'row'} for r in table.get('rows',[]))
        return self._result(items,2)

    def expand_context(self,target,level=2):
        if level not in range(5):raise ValueError('Reading level must be 0..4')
        if level==0:return self.get_document_overview()
        if level==1:return self.locate_citation(target)
        if self.document is None:return self._result([],level,status='document_not_loaded')
        contexts=[c for c in citation_contexts(self.document,target) if c.get('match_type')=='direct']
        if level==4:return self._result([self._unit(p) for p in [*self.document.paragraphs,*self.document.tables]],4,order='grouped_extraction_units')
        if level==3:
            pids={c.get('paragraph_id') for c in contexts}
            section_ids={p.get('section_id') for p in self.document.paragraphs if p['paragraph_id'] in pids}-{None}
            return self._result([self._unit(p) for p in [*self.document.paragraphs,*self.document.tables] if p.get('section_id') in section_ids],3,order='grouped_extraction_units')
        return self._result(contexts,2)


def initial_contexts(doc,target,*,budget=8000,level=2):
    """Fixed initial scope. No autonomous expansion or format-dependent model path."""
    original=citation_contexts(doc,target)
    reader=DocumentReader(doc,budget=budget)
    references=[c for c in original if c.get('section')=='References']
    selected=reader._result(references,level)['items']
    directs=[c for c in original if c.get('match_type')=='direct']
    selected+=reader._result(directs,level)['items'] if level>=2 else reader.locate_citation(target)['items']
    if level>=2:
        seen={c.get('paragraph_id') for c in selected}
        for context in directs:
            if context.get('table_id'):
                extra=reader.get_table(context['table_id'])['items']
                for p in extra:
                    if p.get('kind')=='caption' and p.get('text'):
                        p.update(paragraph_id=context['table_id']+':caption',section=context.get('section') or 'Unknown',match_type='context',evidence_eligible=False)
                        selected.append(p)
            else:extra=reader.get_neighbor_paragraphs(context.get('paragraph_id'))['items']
            for p in extra:
                pid=p.get('paragraph_id')
                if pid and pid not in seen:
                    p.update(section=p.get('section_title') or 'Unknown',match_type='context',evidence_eligible=False)
                    selected.append(p);seen.add(pid)
    return selected,{"level":level,"used_chars":reader.used,"budget_chars":budget,"truncated":any(c.get('truncated') for c in selected)}
