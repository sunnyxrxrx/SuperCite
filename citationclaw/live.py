"""Process-local observation of a single investigation. Never used for decisions."""
import contextvars
import json
import re
import threading
import time
from contextlib import contextmanager, suppress
from datetime import datetime
from functools import wraps
from uuid import uuid4

current = contextvars.ContextVar("live_run", default=None)
fields = contextvars.ContextVar("live_scope", default={})
last_call = contextvars.ContextVar("live_model", default=None)


def safe(value, clean):
    if isinstance(value, dict):
        return {str(k): safe(v, clean) for k, v in value.items() if not re.fullmatch(
            r"(?i)(.*api[_-]?key|authorization|headers|cookies?|password|.*secret|access_token|reasoning_content)", str(k))}
    if isinstance(value, (list, tuple)):
        return [safe(v, clean) for v in value]
    if isinstance(value, str):
        return clean(value)
    return value if isinstance(value, (int, float, bool, type(None))) else clean(str(value))


class EventRecorder:
    def __init__(self, trace):
        self.folder = trace.folder
        self.clean = trace.clean
        self.path = self.folder / "events.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self.stage = None
        with suppress(OSError,ValueError):
            marker = self.folder / "live-start.json"
            if not marker.exists():
                last = max((int(p.stem[5:]) for p in self.folder.glob("turn-*.json")), default=0)
                marker.write_text(json.dumps(dict(legacy=last)),encoding="utf8")
            (self.folder / "event_details").mkdir(exist_ok=True)
            if self.path.exists():
                with self.path.open("rb+") as f:
                    for line in f:
                        with suppress(ValueError):
                            self.seq = max(self.seq, json.loads(line).get("seq", 0))
                    if f.tell():
                        f.seek(-1, 2)
                        if f.read() != b"\n":
                            f.write(b"\n")

    def record(self, kind, data, detail=None):
        with self.lock:
            self.seq += 1
            event = dict(fields.get(), **data)
            event.update(seq=self.seq, run_id=self.folder.parent.name, type=kind,
                         time=datetime.now().astimezone().isoformat(timespec="milliseconds"))
            if detail is not None:
                file = self.folder / "event_details" / f"{self.seq}.json"
                file.write_text(json.dumps(safe(detail, self.clean), ensure_ascii=False), encoding="utf8")
                event["detail"] = str(self.seq)
            line = json.dumps(safe(event, self.clean), ensure_ascii=False, allow_nan=False)
            with self.path.open("ab") as stream:
                stream.write((line + "\n").encode("utf8"))


def emit(kind, *, detail=None, **data):
    if recorder := current.get():
        with suppress(Exception):
            recorder.record(kind, data, detail)


def stage(name):
    if (r := current.get()) and r.stage != name:
        r.stage = name
        emit("stage.changed", stage=name)


def bind(**data):
    fields.set(dict(fields.get(), **data))


@contextmanager
def scope(**data):
    token = fields.set(dict(fields.get(), **data))
    try:
        yield
    finally:
        fields.reset(token)


def observed(label, identify):
    """Scope one coroutine, including concurrent tasks launched inside it."""
    def decorate(fn):
        @wraps(fn)
        async def wrap(*args, **kwargs):
            if not current.get():
                return await fn(*args, **kwargs)
            subject = {}
            with suppress(Exception):
                subject = identify(*args, **kwargs)
            with scope(**subject):
                uid = uuid4().hex
                emit("tool.progress", step=label, item=uid, status="running")
                try:
                    result = await fn(*args, **kwargs)
                except BaseException as exc:
                    emit("tool.progress", step=label, item=uid, status="failed", error=type(exc).__name__)
                    raise
                status = "ok"
                with suppress(Exception):
                    if label == "下载全文" and not result:
                        status = "pdf_unavailable"
                    if label == "引用判读":
                        row = args[1]
                        if row.get("citing_desc_source")=="unavailable":
                            status = "pdf_unavailable"
                        elif not row.get("Citation_Evidence"):
                            status = "reference_not_found"
                emit("tool.progress", step=label, item=uid, status=status)
                return result
        return wrap
    return decorate


def paper(p):
    return dict(subject=p.get("Paper_Title") or p.get("paper_title") or p.get("title") or p.get("name"),
                citing_id=p.get("Citing_Paper_ID") or p.get("paper_id") or p.get("id") or p.get("paperId"))


def model_start(kwargs, module):
    if not current.get():
        return None
    with suppress(Exception):
        uid = uuid4().hex
        last_call.set(uid)
        meta = dict(call_id=uid, parent_id=fields.get().get("tool_id"),
                    module=module, model=kwargs.get("model"))
        emit("model.started", **meta, detail={k: kwargs[k] for k in ("messages","tools","response_format") if k in kwargs})
        return meta


def model_end(meta, started, response=None, error=None):
    if not meta:
        return
    with suppress(Exception):
        seconds = round(time.time()-started, 3)
        if error is not None:
            emit("model.failed", **meta, seconds=seconds, error=type(error).__name__, detail=str(error)[:600])
            return
        usage = getattr(response, "usage", None)
        detail = response.model_dump(mode="json") if hasattr(response, "model_dump") else {}
        for choice in detail.get("choices", []):
            msg = choice.get("message") or {}
            with suppress(ValueError, TypeError):
                msg["parsed"] = json.loads((msg.get("content") or "").strip().removeprefix("```json").removesuffix("```").strip())
            for tool in msg.get("tool_calls") or []:
                with suppress(ValueError, TypeError, KeyError):
                    tool["parsed"] = json.loads(tool["function"]["arguments"])
        emit("model.completed", **meta, seconds=seconds, tokens=getattr(usage,"total_tokens",None), detail=detail)


def snapshot(t, state, rounds):
    if not current.get():
        return
    with suppress(Exception):
        from citationclaw.agent.budget import active
        from citationclaw.agent.goal_evidence import evidence_by_goal
        from citationclaw.app.token_meter import METER
        budget = active.get()
        work = t.work_context(rounds) if t.schedule else {}
        goals = evidence_by_goal(t)
        emit("state.updated", task=t.task.model_dump(), scope=compact(work,t.rows),
             effective=len(t.effective()), attempted=len(set(t.attempts)), rounds=len(state["history"]),
             requests=budget.requests if budget else 0,
             tokens=METER.summary(budget.prior if budget else None)["totals"]["total_tokens"],
             goals=goal_counts(goals), progress=state.get("goal_progress",{}),
             gaps=state.get("finish",{}).get("unresolved",[]))


def compact(work, rows=None):
    works = {k:{n:v for n,v in x.items() if n in (
        "title","status","trial","topics","effective","attempts","low_yield","support","leads","queue_length"
    )} for k,x in (work or {}).get("works",{}).items()}


    if rows:
        from citationclaw.app.investigation_tools import pair
        seen = set()
        for row in rows.values():
            target, citing = pair(row)
            if target not in works or row.get("Is_Self_Citation"):
                continue
            w = works[target]
            w.setdefault("adoptions",0)
            w.setdefault("positives",0)
            location = row.get("location_status")
            if location and location != "located":
                w["blocked"] = w.get("blocked",0)+1
            valid = {e.get("evidence_id") for e in row.get("Citation_Evidence") or []
                     if e.get("reference_match")=="confirmed" and e.get("analysis_status")=="completed" and e.get("sentence")}
            for desc in row.get("Citation_Descriptions") or []:
                if desc.get("evidence_id") not in valid or desc.get("impact") in (None,"未知"):
                    continue
                for field,matched in (("adoptions",desc.get("purpose")=="方法采用" and desc.get("contribution")),
                                      ("positives",desc.get("sentiment")=="正面")):
                    key=target,citing,field
                    if matched and key not in seen:
                        w[field]+=1
                        seen.add(key)
    return works


def preview(event):
    x = event.get("result",{})
    if x.get("total") is not None:
        return f"发现 {x['total']} 篇候选作品"
    if "plan" in x:
        return f"选取 {len(x['plan'])} 篇代表作 · 剩余 {x.get('extra_budget',0)} 篇追加额度"
    if "ordered_candidates" in x:
        return f"已将 {x['ordered_candidates']} 条施引关系加入队列"
    if event.get("scholar_verification"):
        people = event["scholar_verification"]["candidates"]
        return f"核验 {len(people)} 位署名作者 · {sum(c['status']=='verified' for c in people)} 位通过"
    return x.get("stop","")


def goal_counts(goals):
    return {k:dict(status=g["status"], count=sum(
        item["papers"] for w in g["works"].values() for item in w["support"].values()),
        pending=sum(w.get("pending_count",0) for w in g["works"].values()))
        for k,g in goals.items()}


def finish_tool(event, t):
    if not current.get():
        return
    with suppress(Exception):
        data = dict(event)
        if event["tool"] == "verify_scholars":
            data["profiles"] = [t.profiles[k] for k in event["args"].get("keys",[]) if k in t.profiles]
        if event["tool"] == "discover_scholar":
            data["candidates"] = sorted(t.cards.values(), key=lambda card: bool(card.get("reserve")))
        if event["tool"] == "investigate_papers":
            ids = {i.get("relation") for i in event["result"].get("items",[])}
            rows = [row for rid, row in t.rows.items() if rid in ids]
            if batch := event["result"].get("batch"):
                from citationclaw.app.investigation_tools import lines
                path = t.folder / batch / "scholar_citing_desc.jsonl"
                if path.is_file():
                    rows = lines(path)
            data["evidence"] = [
                {k:row.get(k) for k in ("Paper_Title","Citation_Relation_ID","Citation_Evidence","Citation_Descriptions","location_status","citing_desc_source","Fulltext_Source")}
                for row in rows
            ]
        emit("tool.failed" if event["status"] in ("failed","rejected") else "tool.completed",
             status=event["status"], seconds=event["seconds"], tokens=event["tokens"],
             preview=preview(event),gain=event["result"].get("gain"), issue=event["result"].get("issue"), detail=data)
