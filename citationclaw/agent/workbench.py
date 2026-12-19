"""Local, single-user workbench. Workers never depend on a browser connection."""
import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from citationclaw import live
from citationclaw.app.config_manager import DATA_DIR, ConfigManager
from .timeline import Trace
from .supervisor import save

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
STATIC = Path(__file__).resolve().parents[1] / "static" / "workbench"
app.mount("/assets", StaticFiles(directory=str(STATIC), check_dir=False), name="assets")
workers = {}
exports = {"investigation.html","scholar_dashboard.html","scholar_results.xlsx","report_evidence.json",
           "scholar_results_with_citing_desc.xlsx","scholar_results_all_renowned_scholar.xlsx",
           "scholar_results_top-tier_scholar.xlsx","scholar_results.json","token_usage.json"}
hosts = {"127.0.0.1:8765","localhost:8765"}


@app.middleware("http")
async def local_only(request: Request, call_next):
    host = request.headers.get("host")
    origin = request.headers.get("origin")
    if host not in hosts or (origin and origin != "http://" + host) or (
        request.method != "GET" and request.headers.get("x-workbench") != "1"
    ):
        return JSONResponse({"detail":"仅支持本地同源访问"},status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    if "/artifacts/" in request.url.path:
        response.headers["Content-Security-Policy"] = "sandbox allow-scripts allow-popups allow-downloads; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"
    return response


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request: str = Field(min_length=1,max_length=12000)
    read_window_enabled: bool | None = None
    paper_limit: PositiveInt | None = None
    target_limit: PositiveInt | None = None
    rounds: PositiveInt | None = None
    attempt_limit: PositiveInt | None = None
    per_target: PositiveInt | None = None
    token_limit: PositiveInt | None = None
    request_limit: PositiveInt | None = None


def read(file, default=None):
    try:
        return json.loads(file.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {} if default is None else default


def directory(rid):
    if not re.fullmatch(r"scholar-result-[a-zA-Z0-9_-]+", rid):
        raise HTTPException(404)
    root = DATA_DIR / rid
    if root.resolve().parent != DATA_DIR.resolve() or (root/"agent").resolve().parent != root.resolve() or not (root/"agent/input.json").is_file():
        raise HTTPException(404)
    return root


def busy(root):
    process = workers.get(root)
    if process:
        if process.poll() is None:
            return True
        workers.pop(root,None)
    lock = root / ".investigation.lock"
    if lock.exists():
        try:
            with FileLock(str(lock),timeout=0):
                pass
        except Timeout:
            return True
    return False


def info(root, full=False):
    a = root/"agent"
    origin = read(a/"input.json")
    task = read(a/"task.json")
    manifest = read(root/"run_manifest.json")
    status = "running" if busy(root) else (manifest.get("status") if manifest.get("status") in {"complete","partial"} else "paused")

    result = dict(id=root.name,status=status,name=task.get("name") or (origin.get("request") or "作品清单")[:24],
                  created=(a/"input.json").stat().st_mtime)
    if full:
        result.update(request=origin.get("request"),task=task,options={k:v for k,v in origin.get("options",{}).items() if k in Options.model_fields},
                      message=manifest.get("message"),reason=manifest.get("stop_reason"),
                      artifacts=sorted(name for name in exports if (root/name).is_file()))
        if not (a/"live-start.json").exists() or read(a/"live-start.json").get("legacy"):
            result.update(legacy=legacy(root))
    return result


def legacy(root):
    """Previous turns are immutable; read call details only on demand."""
    a=root/"agent"
    boundary=read(a/"live-start.json").get("legacy",10**8)
    turns=[]
    for path in sorted(a.glob("turn-*.json"),key=lambda f:int(f.stem[5:])):
        row=read(path)
        n=row.get("turn")
        if not n or n>boundary:
            continue
        args=row.get("args",{})
        turns.append(dict(turn=n,tool=row.get("tool"),target_id=row.get("target_id"),reason=args.get("reason"),
                          observation=args.get("observation"),action=args.get("action"),
                          expected_gain=args.get("expected_gain"),status=row.get("status"),tokens=row.get("tokens"),
                          seconds=row.get("seconds"),detail="turn-"+str(n),preview=live.preview(row),gain=row.get("result",{}).get("gain")))
    calls=[]
    for f in sorted((a/"calls").glob("*.json")):
        c=read(f)
        if c.get("call_id") or not c.get("step"):
            continue
        calls.append(dict(turn=c["step"],detail="call-"+f.stem,model=c.get("model"),error=c.get("error") or c.get("rejection")))
    checkpoint=read(a/"state.json")
    state=checkpoint.get("state",{})
    manifest=read(root/"run_manifest.json")
    return dict(turns=turns,calls=calls,scope=live.compact(state.get("work_scope") or manifest.get("work_scope"),checkpoint.get("facts",{}).get("rows")),
                goals=live.goal_counts(state.get("goal_evidence",{})),progress=state.get("goal_progress"),
                effective=manifest.get("effective_reads"),attempted=manifest.get("attempted"),rounds=len(turns),
                gaps=(state.get("finish") or {}).get("unresolved",[]),requests=manifest.get("http_requests"),
                tokens=manifest.get("token_usage",{}).get("total_tokens"))


def launch(root):
    if busy(root):
        raise HTTPException(409,"任务正在执行")
    if read(root/"run_manifest.json").get("status") in ("complete","partial"):
        raise HTTPException(409,"任务已经完成")
    if not ConfigManager().get().openai_api_key:
        raise HTTPException(400,"请先在本地配置主模型密钥")
    workers[root]=subprocess.Popen(
        [sys.executable,"-X","utf8","-m","citationclaw.agent.workbench",root.name],
        cwd=Path(__file__).resolve().parents[2],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,start_new_session=os.name!="nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
    return {"id":root.name}


@app.get("/")
def home():
    return FileResponse(STATIC/"index.html")


@app.get("/api/runs")
def runs():
    items=[]
    for root in DATA_DIR.glob("scholar-result-*"):
        if (root/"agent/input.json").is_file():
            try:
                items.append(info(directory(root.name)))
            except (HTTPException,OSError):
                continue
    return sorted(items,key=lambda r:r["created"],reverse=True)


@app.post("/api/runs")
async def create(body:Options):
    if not body.request.strip():
        raise HTTPException(400,"请输入调查需求")
    if not ConfigManager().get().openai_api_key:
        raise HTTPException(400,"请先在本地配置主模型密钥")
    root=DATA_DIR/("scholar-result-"+datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    (root/"agent").mkdir(parents=True)
    save(root/"agent/input.json",dict(request=body.request.strip(),seed=None,sequential=True,
        options=body.model_dump(exclude_none=True,exclude={"request"})))
    return launch(root)


@app.get("/api/runs/{rid}")
def get_run(rid:str):
    return info(directory(rid),True)


@app.post("/api/runs/{rid}/resume")
async def resume(rid:str):
    return launch(directory(rid))


def enrich_read_details(folder, data):
    """Use the original batch when replaying calls saved before cache flags were recorded."""
    evidence = data.get("evidence", [])
    if evidence and all("citing_desc_source" in row for row in evidence):
        return
    batches = set()
    for item in data.get("result", {}).get("items", []):
        for ref in item.get("positions", []):
            match = re.search(r"@(batch-[0-9]+):", ref)
            if match:
                batches.add(match[1])
    cached = {}
    for batch in batches:
        source = folder / batch / "scholar_citing_desc.evidence.jsonl"
        if not source.is_file() or not source.resolve().is_relative_to(folder.resolve()):
            continue
        for line in source.read_text(encoding="utf8").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            cached[record.get("relation_id")] = record
    for item in data.get("result", {}).get("items", []):
        record = cached.get(item.get("relation"))
        if not record:
            continue
        for row in evidence:
            if row.get("Paper_Title") == item.get("title"):
                row["Citation_Relation_ID"] = item.get("relation")
                row["Fulltext_Source"] = record.get("fulltext_source")
                if str(record.get("status")).startswith("cached_"):
                    row["citing_desc_source"] = "cache"


@app.get("/api/runs/{rid}/details/{eid}")
def details(rid:str,eid:str):
    root=directory(rid)
    a=root/"agent"
    if re.fullmatch(r"[0-9]+",eid):
        path=a/"event_details"/(eid+".json")
    elif re.fullmatch(r"turn-[0-9]+",eid):
        path=a/(eid+".json")
    elif re.fullmatch(r"call-[a-zA-Z0-9_-]+",eid):
        path=a/"calls"/(eid[5:]+".json")
    else:
        raise HTTPException(404)
    if not path.is_file() or not path.resolve().is_relative_to(a.resolve()):
        raise HTTPException(404)
    data=read(path)
    if eid.isdigit():
        if isinstance(data,dict) and data.get("tool")=="investigate_papers" and "result" in data:
            enrich_read_details(a,data)
        return data
    if eid.startswith("turn-"):
        if data.get("tool") == "verify_scholars":
            profiles=read(a/"state.json").get("facts",{}).get("profiles",{})
            data["profiles"]=[profiles[k] for k in data.get("args",{}).get("keys",[]) if k in profiles]
        if data.get("tool") == "investigate_papers":
            rows=read(a/"state.json").get("facts",{}).get("rows",{})
            data["evidence"]=[{k:row.get(k) for k in ("Paper_Title","Citation_Evidence","Citation_Descriptions","location_status")}
                              for i in data["result"].get("items",[]) if (row:=rows.get(i.get("relation")))]
            enrich_read_details(a,data)
    return live.safe(data,Trace(root,ConfigManager().get()).clean)


@app.get("/api/runs/{rid}/artifacts/{name}")
def artifact(rid:str,name:str):
    root=directory(rid)
    path=root/name
    if name not in exports or not path.is_file() or path.resolve().parent!=root.resolve():
        raise HTTPException(404)
    return FileResponse(path,filename=None if name.endswith(".html") else name)


def tail(path,offset,after):
    lines=[]
    if path.exists():
        with path.open("rb") as f:
            f.seek(offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break
                offset+=len(line)
                try:
                    event=json.loads(line)
                    if event.get("seq",0)>after:
                        lines.append((event["seq"],line.decode().strip()))
                except ValueError:
                    continue
    return offset,lines


@app.get("/api/runs/{rid}/events")
async def events(rid:str,request:Request,after:int=0):
    root=directory(rid)
    last=request.headers.get("last-event-id","")
    cursor=max(after,int(last) if last.isdecimal() else 0)
    async def stream():
        offset=0
        idle=0
        while True:
            offset,lines=await asyncio.to_thread(tail,root/"agent/events.jsonl",offset,cursor)
            for seq,line in lines:
                yield f"id: {seq}\ndata: {line}\n\n"
            idle=0 if lines else idle+1
            if idle%40==1:
                yield ": keepalive\n\n"
            if idle>=2 and not busy(root):
                yield "event: end\ndata: {}\n\n"
                break
            await asyncio.sleep(.25)
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"X-Accel-Buffering":"no"})


if __name__=="__main__":
    from .cli import investigate
    sys.exit(asyncio.run(investigate(resume=directory(sys.argv[1]))))
