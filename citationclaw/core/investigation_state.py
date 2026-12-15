"""Serializable per-relation state and authoritative, non-model-controlled budgets."""
from dataclasses import dataclass,field,asdict
import time
from citationclaw.core.document_schema import stable_id,now

STATUSES={'verified_positive','verified_substantive_neutral','verified_negative','verified_background_only',
          'ambiguous','fulltext_unavailable','citation_not_located','parse_failed','model_failed','budget_exhausted',
          'cancelled','running','not_checked','verified_comparison_only','verified_other','model_not_configured'}

class BudgetExhausted(RuntimeError):pass

@dataclass
class InvestigationState:
    investigation_id:str
    target_paper_id:str
    citing_paper_id:str
    relation_id:str
    identity_status:str='unresolved'
    document_status:str='not_requested'
    current_document_version:str|None=None
    available_sources:list=field(default_factory=list)
    attempted_sources:list=field(default_factory=list)
    citation_candidates:list=field(default_factory=list)
    accepted_evidence:list=field(default_factory=list)
    rejected_evidence:list=field(default_factory=list)
    current_reading_level:int=0
    unresolved_questions:list=field(default_factory=list)
    remaining_tool_budget:int=16
    remaining_model_budget:int=8
    remaining_time_budget:float=120.
    investigation_status:str='running'
    evidence_grade:str='D'
    stop_reason:str|None=None
    version_verified:bool=False
    model_errors:list=field(default_factory=list)
    document_history:list=field(default_factory=list)
    database_sources:list=field(default_factory=list)
    data_kind:str='unspecified_input'
    source_exclusions:list=field(default_factory=list)

    def to_dict(self):return asdict(self)

class RelationBudget:
    def __init__(self,state,*,sources=4,seconds=120.,clock=time.monotonic):
        self.state,self.sources,self.clock=state,sources,clock
        self.deadline=clock()+seconds
        self.sources_used=0
        self.calls={'tools':0,'models':0,'sources':0}
    def remaining(self):
        self.state.remaining_time_budget=max(0.,self.deadline-self.clock())
        return self.state.remaining_time_budget
    def check(self):
        if self.remaining()<=0:raise BudgetExhausted('relation_time_budget')
    def take(self,kind):
        self.check()
        field={'tools':'remaining_tool_budget','models':'remaining_model_budget'}.get(kind)
        if kind=='sources':
            if self.sources_used>=self.sources:raise BudgetExhausted('source_attempt_budget')
            self.sources_used+=1
        elif field:
            if getattr(self.state,field)<=0:raise BudgetExhausted(kind+'_budget')
            setattr(self.state,field,getattr(self.state,field)-1)
        else:raise ValueError('Unknown budget counter')
        self.calls[kind]+=1
    def snapshot(self):
        return {'tools':self.state.remaining_tool_budget,'models':self.state.remaining_model_budget,
                'source_attempts':max(0,self.sources-self.sources_used),'seconds':self.remaining()}

def new_state(target_id,citing_id,relation_id,config,run_id):
    return InvestigationState(stable_id('investigation',run_id,relation_id),target_id,citing_id,relation_id,
        remaining_tool_budget=config.agent_tool_budget,remaining_model_budget=config.agent_model_budget,
        remaining_time_budget=config.agent_time_budget_seconds)
