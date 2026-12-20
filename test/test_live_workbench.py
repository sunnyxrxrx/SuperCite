import asyncio
import json
import time

import httpx
import pytest
from filelock import FileLock
from openai import AsyncOpenAI

from citationclaw import live
from citationclaw.agent import workbench as web
from citationclaw.agent.timeline import Trace
from citationclaw.app.token_meter import install, METER


def test_model_observation(tmp_path):
    install()
    METER.reset()
    trace = Trace(tmp_path)
    trace.secrets.append("hidden-test-secret")
    recorder = live.EventRecorder(trace)

    async def responder(req):
        await asyncio.sleep(0.01)
        return httpx.Response(200, json=dict(
            model="demo", id="reply", object="chat.completion", created=1,
            choices=[dict(index=0, message=dict(role="assistant", content='{"label":"ok"}'),
                          finish_reason="stop")],
            usage=dict(prompt_tokens=2, completion_tokens=5, total_tokens=7)
        ))

    async def run():
        token = live.current.set(recorder)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as http:
                client = AsyncOpenAI(api_key="test",http_client=http)

                @live.observed("paper", live.paper)
                async def call(p):
                    await client.chat.completions.create(model="demo", messages=[
                        dict(role="user",content=p["title"]+" hidden-test-secret")])

                with live.scope(tool_id="T",turn=8):
                    await asyncio.gather(*(call(dict(title=str(i),id=i)) for i in (1,2)))
        finally:
            live.current.reset(token)

    asyncio.run(run())
    events=[json.loads(line) for line in recorder.path.read_text(encoding="utf8").splitlines()]
    assert [e["seq"] for e in events]==list(range(1,9))
    models=[e for e in events if e["type"].startswith("model.")]
    assert len(models)==4 and {e["parent_id"] for e in models}=={"T"}
    assert {e["subject"] for e in models}=={"1","2"}
    for e in models:
        payload=(trace.folder/"event_details"/(str(e["seq"])+".json")).read_text(encoding="utf8")
        assert "hidden-test-secret" not in payload
        if e["type"]=="model.completed":
            assert json.loads(payload)["choices"][0]["message"]["parsed"]["label"]=="ok"
        assert {x["subject"] for x in models if x["call_id"]==e["call_id"]}=={e["subject"]}
    assert METER.summary()["totals"]["total_tokens"]==14
    METER.reset()


def test_recovery_and_partial_writes(tmp_path):
    trace=Trace(tmp_path)
    r=live.EventRecorder(trace)
    r.record("run.started",{})
    with r.path.open("ab") as f:
        f.write(b'{"seq":')
    offset,lines=web.tail(r.path,0,0)
    assert len(lines)==1
    resumed=live.EventRecorder(trace)
    resumed.record("run.started",{"resume":True})
    assert [i for i,_ in web.tail(r.path,offset,1)[1]]==[2]
    assert [i for i,_ in web.tail(r.path,0,0)[1]]==[1,2]


def test_api(tmp_path,monkeypatch):
    monkeypatch.setattr(web,"DATA_DIR",tmp_path)
    rid="scholar-result-demo"
    root=tmp_path/rid
    root.mkdir()
    trace=Trace(root)
    web.save(trace.folder/"input.json",dict(request="example",options={}))
    r=live.EventRecorder(trace)
    r.record("run.started",{})
    r.record("model.started",{},dict(api_key="redact",messages=["hello"]))
    r.record("run.paused",{})
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                     base_url="http://127.0.0.1:8765") as client:
            url="/api/runs/"+rid
            assert (await client.get(url)).json()["status"]=="paused"
            assert (await client.get(url+"/details/2")).json()==dict(messages=["hello"])
            assert (await client.get(url+"/artifacts/config.json")).status_code==404
            assert (await client.get(url,headers={"host":"example.org"})).status_code==403
            with FileLock(str(root/".investigation.lock")):
                assert (await client.get(url)).json()["status"]=="running"
                assert (await client.post(url+"/resume",headers={"x-workbench":"1"})).status_code==409
            assert (await client.post(url+"/resume",headers={"origin":"https://example.org"})).status_code==403
            response=await client.get(url+"/events",headers={"last-event-id":"2"})
            assert "id: 3" in response.text and "id: 2" not in response.text and "event: end" in response.text
    asyncio.run(run())


def test_observer_failure_isolated(tmp_path,monkeypatch):
    r=live.EventRecorder(Trace(tmp_path))
    token=live.current.set(r)
    try:
        def broken(*args):
            raise OSError()
        monkeypatch.setattr(r,"record",broken)
        live.emit("tool.progress",status="ok")
    finally:
        live.current.reset(token)


def test_cli_pause_then_resume(tmp_path,monkeypatch):
    from citationclaw.agent import cli
    root=tmp_path/"scholar-result-example"

    async def fake_run(request,resume,seed,output,options,manager,trace):
        assert web.busy(root)
        if not resume:
            live.emit("decision.rejected",error="invalid action")
            raise RuntimeError("pause here")
        web.save(output/"run_manifest.json",dict(status="complete"))
        return 0

    monkeypatch.setattr(cli,"_run",fake_run)
    with pytest.raises(RuntimeError,match="pause here"):
        asyncio.run(cli.investigate("sample",output=root))
    assert not web.busy(root)
    assert asyncio.run(cli.investigate(resume=root))==0
    rows=[json.loads(l) for l in (root/"agent/events.jsonl").read_text(encoding="utf8").splitlines()]
    assert [r["seq"] for r in rows]==list(range(1,len(rows)+1))
    assert [r["type"] for r in rows if r["type"].startswith("run.")]==[
        "run.started","run.paused","run.started","run.completed"]
    assert not web.busy(root)


@pytest.mark.parametrize("window", [False, True])
def test_launch_and_history(tmp_path,monkeypatch,window):
    from types import SimpleNamespace
    monkeypatch.setattr(web,"DATA_DIR",tmp_path)
    monkeypatch.setattr(web,"ConfigManager",lambda:SimpleNamespace(get=lambda:SimpleNamespace(openai_api_key="unused")))
    commands=[]
    def fake(command,**kwargs):
        commands.append(command)
        return SimpleNamespace(poll=lambda:None)
    monkeypatch.setattr(web.subprocess,"Popen",fake)
    monkeypatch.setattr(web,"workers",{})
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                     base_url="http://127.0.0.1:8765",headers={"x-workbench":"1"}) as c:
            assert (await c.post("/api/runs",json=dict(request="x",rounds=-1))).status_code==422
            options=dict(paper_limit=7,read_window_enabled=window)
            res=await c.post("/api/runs",json=dict(request="example",**options))
            rid=res.json()["id"]
            assert commands[0][-1]==rid and "example" not in commands[0]
            path="/api/runs/"+rid
            assert (await c.get(path)).json()["options"]==options
            assert (await c.post(path+"/resume")).status_code==409
            web.workers.clear()
            root=web.directory(rid)
            with FileLock(str(root/".investigation.lock")):
                assert (await c.get(path)).json()["status"]=="running"
            web.save(root/"agent/turn-1.json",dict(turn=1,tool="start_work",status="ok",args={},result={}))
            data=(await c.get(path)).json()
            assert data["status"]=="paused" and len(data["legacy"]["turns"])==1
            assert (await c.post(path+"/resume")).status_code==200
            assert web.read(root/"agent/input.json")["options"]==options
    asyncio.run(run())


@pytest.mark.parametrize("window", [False, True])
@pytest.mark.asyncio
async def test_resume_passes_saved_window_to_runtime(tmp_path, monkeypatch, window):
    from unittest.mock import Mock
    from citationclaw.agent import cli
    from citationclaw.agent.state import Task
    from citationclaw.app.config_manager import AppConfig

    (tmp_path/"agent").mkdir()
    web.save(tmp_path/"agent/input.json", dict(request="example", seed=None, sequential=True,
             options=dict(read_window_enabled=window)))
    web.save(tmp_path/"agent/task.json", Task(name="Example", author_id="A1", goals=["采用"]).model_dump())
    config = AppConfig(openai_api_key="unused", read_window_enabled=not window)
    runtime = Mock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(cli, "Runtime", runtime)
    monkeypatch.setattr(cli, "TaskExecutor", Mock())
    with pytest.raises(asyncio.CancelledError):
        await cli._run("", tmp_path, None, tmp_path, {}, Mock(get=lambda: config), Mock())
    assert runtime.call_args.args[1].read_window_enabled is window


def test_sse_while_task_active(tmp_path,monkeypatch):
    monkeypatch.setattr(web,"DATA_DIR",tmp_path)
    root=tmp_path/"scholar-result-live"
    root.mkdir()
    r=live.EventRecorder(Trace(root))
    web.save(root/"agent/input.json",dict(request="live"))
    async def run():
        with FileLock(str(root/".investigation.lock")):
            response=await web.events(root.name,web.Request({"type":"http","headers":[]}))
            iterator=response.body_iterator
            assert "keepalive" in await anext(iterator)
            r.record("model.started",{})
            line=await asyncio.wait_for(anext(iterator),timeout=1)
            assert "model.started" in line
            await iterator.aclose()
    asyncio.run(run())
