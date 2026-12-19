"""Natural-language, selection and resume entry points for the same investigation loop."""

from asyncio import CancelledError
from datetime import date, datetime
from pathlib import Path

from citationclaw.app.config_manager import DATA_DIR
from citationclaw.app.log_manager import LogManager
from citationclaw.app.task_executor import TaskExecutor
from citationclaw.app.token_meter import install, METER
from citationclaw.core.investigation_planner import PlannerConfig

from .decision import Model
from .budget import Budget, active
from .runtime import Runtime, pair
from .state import Task
from .supervisor import Supervisor, save, load
from .synthesis import synthesize
from .reader import render_report


async def parse(model, request):
    error = ""
    for _ in range(2):
        try:
            return await model.parse(request, error)
        except Exception as exc:
            error = str(exc)[:300] if isinstance(exc, ValueError) else type(exc).__name__
    raise RuntimeError("任务理解失败 " + error)


async def investigate(request="", resume=None, seed=None, output=None, options=None):
    from filelock import FileLock, Timeout
    from citationclaw import live
    from .timeline import Trace
    root = Path(resume or output).resolve() if resume or output else (
        DATA_DIR / ("scholar-result-" + datetime.now().strftime("%Y%m%d_%H%M%S_%f")))
    if resume and not (root / "agent" / "input.json").is_file():
        raise ValueError("找不到任务记录")
    root.mkdir(exist_ok=True, parents=True)
    lock = FileLock(str(root / ".investigation.lock"), timeout=0)
    try:
        lock.acquire()
    except Timeout:
        raise RuntimeError("该任务正在运行，请勿重复启动") from None
    try:
        if resume and (root / "run_manifest.json").exists() and load(root / "run_manifest.json").get("status") in ("complete","partial"):
            print(root / "scholar_dashboard.html")
            return 0
        if not resume:
            (root / "agent").mkdir()
            save(root / "agent" / "input.json",dict(request=request, seed=seed, options=options or {}, sequential=seed is None))
        from citationclaw.app.config_manager import ConfigManager
        manager = ConfigManager()
        trace = Trace(root, manager.get())
        recorder = live.EventRecorder(trace)
        token = live.current.set(recorder)
        context = live.fields.set(dict(turn="parse"))
        try:
            live.emit("run.started", resume=bool(resume and (root/"agent/task.json").exists()))
            live.stage("parse")
            try:
                code = await _run(request, resume, seed, root, options, manager, trace)
            except BaseException as exc:
                live.emit("run.paused", error=type(exc).__name__, message=str(exc)[:400])
                raise
            manifest = load(root / "run_manifest.json")
            status = manifest["status"]
            live.emit("run.paused" if status=="paused" else "run.completed",status=status,
                      message=manifest.get("message"),reason=manifest.get("stop_reason"),
                      tokens=manifest.get("token_usage",{}).get("total_tokens"),requests=manifest.get("http_requests"))
            return code
        finally:
            live.fields.reset(context)
            live.current.reset(token)
    finally:
        lock.release()


async def _run(request, resume, seed, output, options, manager, trace):
    from citationclaw import live
    install()
    if seed is None:
        METER.reset()
    config = manager.get()
    if not config.openai_api_key:
        raise ValueError("请先配置主模型密钥")
    if resume:
        output = Path(resume).resolve()
        origin = load(output / "agent" / "input.json")
        request, seed, options = origin["request"], origin["seed"], origin["options"]
    else:
        options = options or {}
    print(f"调查目录 {output}", flush=True)
    folder = output / "agent"
    if not resume:
        sequential = seed is None
    elif (folder / "state.json").exists():
        sequential = load(folder / "state.json")["facts"].get("schedule") is not None
    else:
        sequential = origin.get("sequential", False)
    model = Model(config)
    model.trace = trace
    print(f"调查过程 {output / 'investigation.html'}", flush=True)
    model.trace.render("running")
    manifest = dict(status="running", result_dir=str(output), model=config.openai_model)
    prior = load(output / "token_usage.json") if (output / "token_usage.json").exists() else None
    if not resume and options.get("phase0"):
        prior = options["phase0"]
    budget = Budget(
        prior, load(folder / "requests.json") if (folder / "requests.json").exists() else 0
    )
    token = active.set(budget)
    try:
        if (folder / "task.json").exists():
            task = Task.model_validate(load(folder / "task.json"))
            if not seed and task.author_id.startswith("I"):
                task = await parse(model, request)
        elif seed:
            author = seed["author"]
            task = Task(
                name=author.get("name") or str(author.get("authorId")),
                author_id=str(author.get("authorId") or "").split("/")[-1],
                institution=author.get("institution_id") or "",
                source=seed.get("citation_source", "semantic_scholar"),
                goals=["选取代表作并核查采用、扩展及明确评价", "核验重要引用作者身份与荣誉"],
                citation_checks={"G1": {"uses": ["方法采用", "方法扩展", "明确评价"]}},
            )
        else:
            task = await parse(model, request)
        task = Task.model_validate(
            {
                **task.model_dump(),
                **{k: v for k, v in options.items() if k in Task.model_fields and v is not None},
            }
        )
        if not sequential and not task.per_target:
            task.per_target = 100
        save(folder / "task.json", task.model_dump())
        budget.task = task
        live.emit("task.parsed",task=task.model_dump())
        if not seed and (task.source != "openalex" or not (task.author_id or task.institution or task.homepage)):
            raise ValueError("需要 OpenAlex 作者 ID、姓名与机构，或学者的个人主页。S2 请先完成分组确认。")
        cfg = PlannerConfig(
            author_id=task.author_id or None,
            year=date.today().year,
            target_count=task.target_limit,
            budget=task.attempt_cap,
        )
        config = config.model_copy(
            update=dict(
                citation_source=task.source,
                read_window_enabled=options.get("read_window_enabled", config.read_window_enabled),
                max_citing_papers=task.per_target or 0,
                enable_citing_description=True,
                enable_dashboard=True,
                service_tier="full",
                pdf_parser_backend="pymupdf",
                dashboard_skip_citing_analysis=True,
                test_mode=False,
            )
        )
        executor = TaskExecutor(LogManager(), manager)
        executor.is_running = True
        t = Runtime(executor, config, output, cfg, task, seed, options.get("fresh", False),
                    sequential=sequential)
        sup = Supervisor(t, model, request)
        live.snapshot(t, sup.state, task.rounds - len(sup.state["history"]))
        state = await sup.run()
        live.fields.set(dict(turn="summary"))
        live.stage("summary")
        model.trace.step = "summary"
        # Archive excluded targets in the checkpoint, never include them in final statistics.
        for mapping in (t.rows, t.metadata, t.records, t.evidence):
            for rid in list(mapping):
                if rid not in t.rows or pair(t.rows[rid])[0] not in t.selected:
                    del mapping[rid]
        t.refresh()
        findings = load(folder / "synthesis.json") if (folder / "synthesis.json").exists() else {}
        if findings.get("schema") != 3:
            findings = await synthesize(t, model, state, limited=bool(budget.exhausted()))
        live.fields.set(dict(turn="report"))
        live.stage("report")
        await t.generate_report()
        expected = {tuple(pair(x)) for x in t.rows.values()}
        if t.rows:
            exported = load(output / "scholar_results.json")
            if len(exported) != len(expected) or {pair(x) for x in exported} != expected:
                raise ValueError("导出关系与调查记录不一致")
        works = [s["target_metadata"] for s in load(output / "phase1_5" / "collections.json")]
        selection = dict(author=t.author, citation_source=task.source, selected_publications=works)
        save(output / "selected_publications.json", selection)
        save(
            output / "candidate_publications.json",
            dict(selection, selected_publications=list(t.works.values())),
        )
        from scripts.run_scholar_pipeline import empty_outputs

        if not t.rows:
            empty_outputs(output, selection, [t.sources[k] for k in t.selected if k in t.sources])
        report = output / "scholar_dashboard.html"
        manifest.update(
            status=(
                "partial"
                if not t.selected
                or any(x.get("error") for x in t.sources.values())
                or any(x["status"] == "failed" for x in state["history"])
                else "complete"
            ),
            citation_source=task.source,
            candidate_count=len(t.works),
            selected_count=len(works),
            unique_pdfs=len({x.get("PDF_Path") for x in t.rows.values() if x.get("PDF_Path")}),
            reviewed_citation_paragraphs=sum(
                len(x.get("Citation_Descriptions") or []) for x in t.rows.values()
            ),
            citation_relations=len(t.rows),
            unique_citing_papers=t.spent,
            per_paper_max=task.per_target,
            work_scope=state.get("work_scope"),
            stop=state["stop"],
            stop_reason=state.get("finish", {}).get("stop_reason"),
            attempted=len(t.attempts),
            effective_reads=len(t.effective()),
            attempt_limit=task.attempt_cap,
            rounds=len(state["history"]),
            outputs=dict(html=str(report), synthesis=str(folder / "synthesis.json"),
                         evidence=str(output / "report_evidence.json")),
        )
        render_report(output, findings["report"], output)
        print(report, flush=True)
        return 0 if manifest["status"] == "complete" else 2
    except CancelledError:
        manifest.update(status="paused", message="调查已中断，可从本轮目录恢复。")
        raise
    except Exception as exc:
        manifest.update(status="paused", error=type(exc).__name__)
        print(
            f'暂停 {type(exc).__name__}。恢复命令 python scripts/run_scholar.py resume "{output}"'
        )
        from scripts.run_scholar_pipeline import redact

        secrets = [
            str(v) for k, v in config.model_dump().items() if v and ("key" in k or "token" in k)
        ]
        manifest["message"] = redact(str(exc), *secrets)[:400]
        print(manifest["message"])
        return 2
    finally:
        active.reset(token)
        save(folder / "requests.json", budget.requests)
        manifest["http_requests"] = budget.requests
        totals = METER.summary(prior)
        save(output / "token_usage.json", totals)
        manifest["token_usage"] = totals["totals"]
        manifest.setdefault("outputs", {})["timeline"] = str(output / "investigation.html")
        save(output / "run_manifest.json", manifest)
        model.trace.render(manifest["status"])
        if manifest.get("outputs", {}).get("html") and not options.get("no_token_panel"):
            from citationclaw.app.token_panel import inject

            try:
                inject(report, totals)
            except Exception as error:
                print("用量面板未能注入，详见 token_usage.json", type(error).__name__)
