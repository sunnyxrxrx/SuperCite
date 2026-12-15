"""Observed counters only; unknown tokens/prices remain null."""
import time
from contextvars import ContextVar
ACTIVE_METRICS=ContextVar('citationclaw_resource_metrics',default=None)


class ResourceMetrics:
    def __init__(self):
        self.started=time.perf_counter()
        self.counts={k:0 for k in ("metadata_api_requests","source_discovery_requests","html_fetch_count","xml_fetch_count","pdf_download_count","transferred_bytes","document_cache_hits","parsed_cache_hits","evidence_cache_hits","llm_call_count","parse_count","local_material_reads")}
        self.input_tokens=self.output_tokens=0
        self.token_responses=0
        self.usage_missing=False
        self.events=[]
        self.llm_call_limit=None

    def add(self,key,count=1,**details):
        if key=='llm_call_count' and self.llm_call_limit is not None and self.counts[key]+count>self.llm_call_limit:
            from citationclaw.core.investigation_state import BudgetExhausted
            raise BudgetExhausted('task_model_budget')
        self.counts[key]+=count
        self.events.append({"counter":key,"delta":count,"elapsed_time":time.perf_counter()-self.started,**details})

    def model_audit(self,event):
        if event.get("event")=="model_request":self.add("llm_call_count")
        if event.get("event")=="model_response":
            usage=(event.get("response") or {}).get("usage") or {}
            if isinstance(usage.get("prompt_tokens"),int) and isinstance(usage.get("completion_tokens"),int):
                self.input_tokens+=usage["prompt_tokens"];self.output_tokens+=usage["completion_tokens"];self.token_responses+=1
            else:self.usage_missing=True

    def snapshot(self):
        known=self.token_responses>0 and not self.usage_missing and self.token_responses==self.counts["llm_call_count"]
        return {**self.counts,"llm_input_tokens":self.input_tokens if known else None,
            "llm_output_tokens":self.output_tokens if known else None,"token_usage_status":"observed" if known else "unknown",
            "elapsed_time":time.perf_counter()-self.started,"api_cost":None,"api_cost_status":"unknown",
            "bytes_definition":"HTTP decoded application-body bytes consumed, not estimated wire size; local replay reads excluded",
            "llm_call_definition":"Observed chat completion invocations, including extraction/review; SDK internal retries not separately counted"}
