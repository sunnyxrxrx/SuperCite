"""The only owner of the investigation loop and its durable commit point."""

import json
from collections import Counter
from time import monotonic

from citationclaw.app.token_meter import METER
from citationclaw import live
from .state import TOOLS, Decision, Verify
from .decision import POLICY, SEQUENTIAL_POLICY, dump
from .budget import active
from .runtime import require, pair
from . import candidates
from .goal_evidence import candidate_options, evidence_by_goal
from .progress import feedback, page_key, snapshot


class RepeatedCandidatePage(ValueError):
    pass


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(dump(value), encoding="utf8")
    temp.replace(path)


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


FIELDS = (
    "works cards edges features sources author reasons versions attempts queue filters batch "
    "rows metadata records evidence profiles audit"
).split()


def compact(value, limit=15000):
    if len(dump(value)) <= limit:
        return value
    if isinstance(value, list):
        count = max(1, len(value))
        return [compact(x, limit // count) for x in value]
    if isinstance(value, dict):
        if limit < 100:
            return "…"
        return {k: compact(v, limit // max(1, len(value))) for k, v in value.items()}
    return str(value)[: max(1, limit)] + "…"


class Supervisor:
    def __init__(self, runtime, model, request):
        self.t, self.model, self.request = runtime, model, request
        self.path = runtime.folder / "state.json"
        self.failed_attempts = {}
        self.goals = {f"G{i}": g for i, g in enumerate(runtime.task.goals, 1)}
        self.state = dict(
            history=[],
            notebook=dict(strategy="", open_questions=[], findings=[]),
            last={},
            pending=None,
            stop=None,
            repeats={},
            status="running",
        )
        if self.path.exists():
            data = load(self.path)
            self.state = data["state"]
            for key in FIELDS:
                setattr(runtime, key, data["facts"][key])
            runtime.schedule = data["facts"].get("schedule")
            if runtime.schedule:
                runtime.initialize_plan()
            runtime.refresh()
            # Rebuild the append-only view if a crash happened between checkpoint and append.
            if self.state["history"]:
                events = runtime.folder / "turns.jsonl"
                committed = [
                    load(runtime.folder / f"turn-{row['turn']}.json")
                    for row in self.state["history"]
                ]
                tmp = events.with_suffix(".tmp")
                tmp.write_text("".join(dump(ev) + "\n" for ev in committed), encoding="utf8")
                tmp.replace(events)
        (runtime.folder / "contexts").mkdir(exist_ok=True)

    def checkpoint(self):
        t, s = self.t, self.state
        if getattr(t, "schedule", None) and "plans" in t.schedule:
            t.store_active()
        if active.get():
            save(t.folder / "requests.json", active.get().requests)
        save(self.path, dict(state=s, facts={**{k: getattr(t, k) for k in FIELDS},
                                            "schedule": getattr(t, "schedule", None)}))
        for name, obj in (("queue", t.queue), ("notebook", s["notebook"]), ("filters", t.filters)):
            save(t.folder / (name + ".json"), obj)

    def reading_coverage(self):
        t = self.t
        attempted = set(t.attempts)
        unprocessed = [v for k, v in t.edges.items() if k not in t.rows and not v.get("duplicate_of")]
        unattempted = [v for v in unprocessed if v["id"] not in attempted]
        slots = t.slots()
        return dict(
            remaining_papers=slots,
            remaining_attempts=max(0, t.task.attempt_cap - len(attempted)),
            unattempted_papers=len({v["id"] for v in unattempted}),
            unprocessed_relations=len(unprocessed),
            unread=unattempted[:8] if attempted and slots else [],
        )

    def context(self):
        t, s = self.t, self.state
        summaries = {}
        for k in t.selected:
            rows = [x for x in t.rows.values() if pair(x)[0] == k and not x.get("Is_Self_Citation")]
            summaries[k] = dict(
                reason=t.reasons[k],
                title=t.works[k]["title"],
                read=len(rows),
                judged=sum(bool(x.get("Citation_Descriptions")) for x in rows),
                impact=Counter(x["Citation_Impact"]["impact"] for x in rows),
                missing=Counter(
                    x["location_status"] for x in rows if not x.get("Citation_Descriptions")
                ),
            )
        authors = [
            {k: p[k] for k in ("key", "name", "relations", "reasons")}
            for p in t.candidates()
            if p["key"] not in t.profiles
        ]
        steps = (
            0
            if t.effective()
            else 1 if t.queue else 2 if t.edges.keys() - t.rows.keys() else 3 if t.works else 4
        )
        remaining = t.task.rounds - len(s["history"])
        budget = active.get()
        warnings = []
        if steps and remaining <= steps + 1:
            warnings.append("预算紧张，优先取得正文或说明缺口")
        if s["history"]:
            prev = s["history"][-1]
            outcome = prev.get("progress", {}).get("outcome")
            if (
                outcome
                in (
                    "failed",
                    "rejected",
                    "no_gain",
                    "revisit",
                    "background_only",
                    "missing_text_or_location",
                )
                or prev["status"] == "partial"
            ):
                warnings.append(outcome or prev["status"])
        retry = [k for k, v in t.sources.items() if not v.get("complete") and not v["collected"]]
        if retry:
            warnings.append(f"采集未完成，0条不代表无引用，可重试原目标 {retry}")
        named = candidates.named_works(t)
        reading = self.reading_coverage()
        goal_evidence = evidence_by_goal(t)
        if not reading["remaining_papers"]:
            warnings.append("本轮有效精读或尝试预算已用完；未尝试候选数见 unattempted_papers。核验已有证据或结束。")
        elif t.attempts and len(t.effective()) < len(set(t.attempts)):
            warnings.append("有未获得有效证据的精读尝试，可从unread自主补位或说明停止理由")
        if any(x["status"] == "excluded" for x in named.values()) and not t.sources:
            warnings.append("指定作品被硬条件排除，禁止放宽条件")
        rejected = [
            load(t.folder / f"turn-{h['turn']}.json")
            for h in s["history"][-2:]
            if h["status"] == "rejected"
        ]
        context = dict(
            minimum_actions_to_first_read=steps,
            evidence_ids=list(t.positions())[-10:],
            attempted_papers=t.attempts,
            named_works=named,
            reflection=warnings,
            goal_progress={
                g: (
                    "resolved" if goal_evidence[g]["status"] == "supported" else
                    "partial" if any(
                        item["papers"] for work in goal_evidence[g]["works"].values()
                        for item in work["support"].values()
                    ) else "open"
                ) if g in goal_evidence else s.get("goal_progress", {}).get(g, "open")
                for g in self.goals
            },
            goal_evidence=goal_evidence,
            candidate_options=candidate_options(t),
            remaining_requests=(
                max(0, t.task.request_limit - (budget.requests if budget else 0))
                if t.task.request_limit
                else None
            ),
            remaining_tokens=(
                max(
                    0,
                    t.task.token_limit
                    - METER.summary(budget.prior if budget else None)["totals"]["total_tokens"],
                )
                if t.task.token_limit
                else None
            ),
            obstacles=s.get("obstacles", [])[-5:],
            alternatives=(
                [
                    dict(id=k, title=v["title"], year=v.get("year"))
                    for k, v in t.cards.items()
                    if k not in t.sources
                ][:8]
                if not t.task.fetch_target_limit or len(t.sources) < t.task.fetch_target_limit
                else []
            ),
            latest_rejection=compact(rejected[-1:], 1500),
            allowed_target_ids=list(t.sources),
            recent_queries=[
                h.get("query", {}) for h in s["history"][-5:] if h["tool"] == "inspect_candidates"
            ],
            original_request=self.request,
            task=t.task.model_dump(exclude={"provenance", "goals"}),
            goals=self.goals,
            targets=summaries,
            candidates=len(t.cards),
            fetched={k: v["collected"] for k, v in t.sources.items()},
            effective_reads=len(t.effective()),
            **reading,
            remaining_rounds=t.task.rounds - len(s["history"]),
            queue=t.queue[:10] if getattr(t, "schedule", None) else t.queue,
            notebook=compact(s["notebook"], 3500),
            recent=s["history"][-3:],
            latest=compact(s["last"]),
            eligible_authors=compact(authors[:10], 3000),
            verified=[
                x["name"] for x in t.profiles.values() if x["verification_status"] == "verified"
            ],
        )
        if getattr(t, "schedule", None):
            context["work_scope"] = t.work_context(remaining)
            context.pop("unread", None)
            context.pop("queue", None)
            if t.schedule["plans"]:
                context["latest"] = compact(s["last"], 3500)
                context["alternatives"] = context["alternatives"][:4]
            context["reflection"] = [w for w in context["reflection"] if "unread" not in w]
        return context

    def validate(self, name, a):
        t, s = self.t, self.state
        sequential = getattr(t, "schedule", None)
        remaining = t.task.rounds - len(s["history"])
        require(set(a.goal_ids) | set(a.goal_progress) <= self.goals.keys(), "Unknown goal")
        refs = set(t.works) | set(t.edges) | set(t.rows) | set(t.positions()) | set(t.profiles)
        require(
            set(a.based_on) <= refs,
            "based_on 必须是可用ID，finding需要 evidence_ids 里的完整位置ID，否则删除 finding 和 based_on",
        )
        if a.finding:
            require(
                set(a.based_on) & t.positions().keys(), "finding 缺少有效原文位置 ID，请在 based_on 引用 evidence_ids 中的完整 ID，或删除 finding"
            )
        if sequential:
            if name == "plan_investigation":
                t.make_plan(a, remaining)
            elif name == "start_work":
                t.validate_start(a, remaining - 1)
            elif name == "close_work":
                t.validate_close(a)
                require(
                    not (t.scholar_verification_room(remaining) and t.pending_scholars()),
                    "当前作品有正向原文及待核验作者，请先核验",
                )
            elif name == "verify_scholars":
                require(
                    t.scholar_verification_room(remaining) and t.pending_scholars(),
                    "没有可核验的正向引用作者或没有可用轮次",
                )
                return f"positive-scholars:{sequential['active']}"
            elif name == "finish_investigation":
                scope = t.comparison(remaining)
                gaps = t.uncovered()
                if remaining > 1:
                    require(not t.trial_pending() or not t.slots(), "先完成所有试读")
                    require(not any(x["verify"] for x in scope.values()), "先核验有正向证据的署名者")
                require(
                    not gaps
                    or (a.stop_reason != "goals_covered" and any(x.strip() for x in a.unresolved)),
                    f"仍有未覆盖范围 {gaps}，在 unresolved 说明",
                )
                if a.stop_reason == "candidate_pool_exhausted":
                    require(
                        not any(x["queue_length"] or x["alternate"] for x in scope.values())
                        and not (
                            t.plan_capacity(remaining)
                            and set(t.startable_works()) - sequential["plans"].keys()
                        ),
                        "还有可读队列或未调查作品",
                    )
                if a.stop_reason == "low_expected_gain" and remaining > 1:
                    require(
                        not any(
                            x["readable"] and x["low_yield"] < 2 and x["effective"]
                            for x in scope.values()
                        ),
                        "仍有可读且未连续低收益的作品，请继续或明确关闭该作品",
                    )
            elif name == "inspect_candidates":
                require(a.kind == "target", "施引队列由程序自动排序")
            elif name == "review_evidence":
                rid = t.positions().get(a.evidence_id, (None, {}))[0]
                require(rid and pair(t.rows[rid])[0] not in sequential["closed"], "只能复核未关闭的作品")
            elif name in ("fetch_citations", "update_queue"):
                raise ValueError("当前模式由 start_work 自动采集和入队")
        if name == "discover_scholar":
            alias = (a.alias or t.task.published_name or t.task.name).strip().casefold()
            if a.alias:
                require(
                    not any(c.isdigit() for c in alias)
                    and not any(
                        candidates.matches(w, alias)
                        for w in t.task.preferred_works + t.task.required_works
                    ),
                    "alias只填写真实署名，不能拼入作品名",
                )
            key = "byline:" + " ".join(alias.split())
            require(key not in s["repeats"], "已查过此署名，请使用已有作品或其他真实署名")
            return key
        if name == "inspect_candidates":
            page = candidates.query(t, a)
            key = "page:" + page_key(a.kind, page)
            if not page["items"]:
                key += page_key(
                    a.kind,
                    [
                        a.keywords,
                        a.filters,
                        a.target_ids,
                        a.offset,
                        a.include_reserve,
                        a.include_abstract,
                        len(t.cards),
                        len(t.edges),
                    ],
                )
            if key in s["repeats"]:
                raise RepeatedCandidatePage(
                    "这页结果已经查看过，改变limit无新增信息。请直接用已有关系入队或说明为什么停止"
                )
            return key
        if name == "fetch_citations":
            pending = set()
            for info in candidates.named_works(t).values():
                if info["required"]:
                    require(info["hits"], "必须调查的作品不在合格范围，请说明冲突或补充真实署名")
                    if not {h["id"] for h in info["hits"]}.intersection(t.sources):
                        pending.update(h["id"] for h in info["hits"])
            require(not pending or pending.intersection(a.target_ids), "优先采集尚未调查的必须作品")
            require(set(a.target_ids) <= t.works.keys(), "Only known work IDs are allowed")
            if t.task.fetch_target_limit:
                require(
                    len(set(a.target_ids) | set(t.sources)) <= t.task.fetch_target_limit,
                    f"采集原作名额已满，只能继续采集 {list(t.sources)} 或结束",
                )
        if name == "review_evidence":
            pos = t.positions().get(a.evidence_id, (None, {}))[1]
            require(
                pos.get("reference_match") == "confirmed" and pos.get("expanded_text"),
                "只有引用已确认且已有扩展原文的位置可复核",
            )
            key = json.dumps([name, a.evidence_id, " ".join(a.reason.casefold().split())])
            require(key not in s["repeats"], "该位置同一疑点已复核；请说明新疑点或换候选")
            return key
        if name == "inspect_evidence":
            require(
                set(a.ids) <= set(t.positions()) | set(t.profiles) | set(t.rows),
                "Unknown evidence IDs",
            )
        if name == "verify_scholars":
            people = t.candidates()
            require(
                set(a.keys) <= {p["key"] for p in people}
                and set(a.relation_ids) <= t.rows.keys()
                and (a.keys or any(set(a.relation_ids) & set(p["relations"]) for p in people)),
                "Choose eligible_authors keys or eligible relations",
            )
        if name == "update_queue":
            t.set_queue(a, check_only=True)
        args = a.model_dump(exclude=set(Decision.model_fields))
        key = json.dumps(
            [name, args, len(t.edges), len(t.rows), len(t.profiles), t.queue[:10], len(t.queue)],
            sort_keys=True
        )
        require(s["repeats"].get(key, 0) < 2, "No further identical attempts")
        if name == "finish_investigation":
            require(a.stop_reason, "请填结构化 stop_reason")
            require(
                a.goals.keys() == self.goals.keys() and all(x.strip() for x in a.goals.values()),
                "Explain every goal",
            )
            open_goals = [
                gid for gid, item in evidence_by_goal(t).items() if item["status"] != "supported"
            ]
            if a.stop_reason == "goals_covered":
                require(not open_goals, f"目标 {open_goals} 缺少支持证据，不能按目标已完成停止")
                require(not a.unresolved and t.positions(), "仍有未决目标或缺少原文证据")
            elif a.stop_reason == "reading_budget_exhausted":
                require(t.slots() == 0, "仍有阅读名额，不能按阅读预算耗尽停止")
            elif a.stop_reason == "candidate_pool_exhausted" and not sequential:
                options = candidate_options(t)
                require(
                    not options["unattempted_papers"] and not options["fetchable_targets"],
                    "还有相关未尝试候选或可采集作品；空预览不等于候选耗尽",
                )
            if open_goals:
                require(any(s.strip() for s in a.unresolved), f"请在 unresolved 说明目标 {open_goals} 的证据缺口")
            if any(
                info["required"] and not any(h["id"] in t.selected for h in info["hits"])
                for info in candidates.named_works(t).values()
            ):
                require(a.unresolved, "必须调查的作品未完成，请在unresolved说明")
            require((t.rows and t.positions()) or a.unresolved, "Report insufficient evidence")
            require(not t.rows or t.selected, "Missing representative works")
        if name == "investigate_papers":
            keys = t.batch_keys(a, rounds=remaining) if sequential else t.batch_keys(a)
            t.check_budget(c for _, c in keys)
        return key

    async def choose(self, context):
        sequential = getattr(self.t, "schedule", None)
        names = (self.t.work_available(context["remaining_rounds"]) if sequential else self.t.available())
        trace = getattr(self.model, "trace", None)
        if trace:
            trace.step = str(len(self.state["history"]) + 1)
        if sequential and names == ["verify_scholars"]:
            tid = next(k for k, v in context["work_scope"]["works"].items() if v["verify"])
            self.t.focus(tid)
            return self.scheduled_verification()
        previous = sequential.get("active") if sequential else None
        read_options = None
        if sequential and "plans" in sequential:
            # Keep failed leads in the report, and give the model only actionable leads.
            scope = context["work_scope"]
            works = {
                tid: dict(work, leads=[lead for lead in work["leads"]
                                      if lead["relation_id"] in work["alternate"]])
                for tid, work in scope["works"].items()
            }
            read_options = {
                tid: dict(readable=work["readable"], low_yield_lead=work["low_yield_lead"],
                          alternate_relation=work["alternate"])
                for tid, work in works.items()
                if work["readable"] or work["alternate"]
            }
            if not read_options:
                names = [name for name in names if name != "investigate_papers"]
            context = dict(context, work_scope=dict(scope, works=works),
                           read_options=read_options if "investigate_papers" in names else {})
        for attempt in range(2):
            raw = None
            try:
                raw = await self.model.request(
                    SEQUENTIAL_POLICY if sequential else POLICY, context, names
                )
                name = raw["tool"]
                save(
                    self.t.folder
                    / "contexts"
                    / f"{len(self.state['history'])+1}-decision-{attempt}.json",
                    raw,
                )
                require(raw != context.get("invalid_action"), "重复提交了刚被拒绝的动作")
                require(name in names, "Unavailable tool")
                args = raw["arguments"]
                if name in ("close_work", "finish_investigation") and isinstance(args, dict):
                    # Closing records a decision. Synthesis rebuilds claims from verified positions.
                    args = {k: v for k, v in args.items() if k not in ("finding", "based_on")}
                if sequential and name == "investigate_papers" and isinstance(args, dict):
                    # In this mode based_on identifies a reading lead, not a finding.
                    args = {k: v for k, v in args.items() if k != "finding"}
                if name == "update_queue" and isinstance(args, dict) and "targets" in args:
                    raise ValueError("请保留原relation_ids，删除targets字段，直接重新入队")
                a = TOOLS[name].model_validate(args)
                if (
                    sequential
                    and name in ("investigate_papers", "close_work", "verify_scholars")
                    and "plans" in sequential
                ):
                    tid = a.target_id
                    require(
                        tid in self.t.reasons and tid not in sequential["closed"],
                        "请选择已启动且未关闭的作品 target_id",
                    )
                    if name == "investigate_papers":
                        options = read_options.get(tid, {})
                        if a.alternate_relation:
                            require(a.alternate_relation in options.get("alternate_relation", []),
                                    "该关系当前不能换版本")
                        else:
                            require(options.get("readable", 0) > 0, "该作品当前没有可读施引")
                    self.t.focus(tid)
                if (
                    sequential
                    and name == "close_work"
                    and (
                        self.t.scholar_verification_room(context["remaining_rounds"])
                        and self.t.pending_scholars()
                    )
                ):
                    return self.scheduled_verification()
                if sequential and name == "verify_scholars":
                    return self.scheduled_verification()
                key = self.validate(name, a)
                require(
                    self.failed_attempts.get(key, 0) < 2,
                    "该操作已失败两次，请换一种检索方式或说明证据缺口。",
                )
                return name, a, key
            except Exception as exc:
                if sequential and "plans" in sequential:
                    self.t.focus(previous)
                if isinstance(exc, RepeatedCandidatePage) and len(names) > 1:
                    # Retry this decision with a different action, not another copy of the same page.
                    names = [n for n in names if n != "inspect_candidates"]
                if isinstance(exc, (KeyError, ValueError)) and raw is not None:
                    context["invalid_action"] = raw
                context["correction"] = (
                    str(exc)[:450]
                    if isinstance(exc, (KeyError, ValueError))
                    else type(exc).__name__
                )
                if read_options is not None and isinstance(raw, dict) and raw.get("tool") == "investigate_papers":
                    context["correction"] += "。请从 read_options 选择合法的作品和阅读方式，或改用其他可用工具。"
                if trace:
                    trace.record("rejection", context["correction"])
                live.emit("decision.rejected", error=context["correction"])
        if active.get() and active.get().exhausted():
            self.state["stop"] = active.get().exhausted()
            return None
        self.pause(context["correction"])

    def scheduled_verification(self):
        authors = self.t.pending_scholars()
        action = Verify(
            target_id=self.t.schedule["active"],
            reason=f"已有正向引用证据，但关联的 {len(authors)} 位署名作者仍待核验。需要核对来源才能将他们计入知名学者统计。",
            action="核对这些作者的身份和学术荣誉。",
            expected_gain="确认哪些作者符合统计条件，标明仍缺证据的身份和荣誉。",
            keys=[p["key"] for p in authors],
        )
        return "verify_scholars", action, self.validate("verify_scholars", action)

    def pause(self, message):
        self.state.update(status="paused", error=message)
        self.checkpoint()
        raise RuntimeError("调查已暂停，可恢复。" + message)

    async def run(self):
        t, s = self.t, self.state
        s["status"] = "running"
        s.pop("error", None)
        if t.seed and not t.works and not s["history"]:
            from .candidates import discover

            s["last"] = await discover(t, "")
            self.checkpoint()
        while not s["stop"]:
            turn = len(s["history"]) + 1
            if active.get() and active.get().exhausted():
                s["stop"] = active.get().exhausted()
                break
            if turn > t.task.rounds:
                s["stop"] = "round_limit"
                break
            start = monotonic()
            sequential = getattr(t, "schedule", None)
            remaining = t.task.rounds - len(s["history"])
            before = METER.summary()["totals"]
            requests = active.get().requests if active.get() else 0
            if live.current.get():
                live.fields.set(dict(turn=turn))
                stage = ("discover" if not t.works else "plan" if sequential and not sequential["plans"]
                         else "trial" if sequential and t.trial_pending() else "investigate")
                live.stage(stage)
            if s["pending"]:
                pending = s["pending"]
                name, key = pending["name"], pending["key"]
                a = TOOLS[name].model_validate(pending["args"])
            else:
                previous=sequential["active"] if sequential else None
                context = self.context()
                save(t.folder / "contexts" / f"{turn}.json", context)
                choice = await self.choose(context)
                if not choice:
                    break
                name, a, key = choice
                s["pending"] = dict(name=name, args=a.model_dump(), key=key, previous=previous)
                if name == "investigate_papers":
                    keys = t.batch_keys(a, rounds=remaining) if sequential else t.batch_keys(a)
                    if sequential:
                        s["pending"]["batch_keys"] = keys
                        if not a.alternate_relation:
                            _, promotion = t.read_selection(a.count, remaining)
                            if promotion:
                                s["pending"]["registry_promotion"] = promotion
                    t.attempts = list(dict.fromkeys(t.attempts + [c for _, c in keys]))
                self.checkpoint()
            scholar_candidates = t.pending_scholars() if sequential and name == "verify_scholars" else []
            if live.current.get():
                from uuid import uuid4
                live.bind(tool_id=uuid4().hex,tool=name,target_id=getattr(a,"target_id",""))
                live.emit(
                    "tool.started", observation=a.observation, action=a.action,
                    reason=a.reason, expected_gain=a.expected_gain, detail=a.model_dump(),
                )
            prior = snapshot(t)
            logs = getattr(t.executor.log_manager, "logs", ())
            last_log = logs[-1] if logs else None
            t.log(f"第 {turn} 轮 {name} · {a.reason}")
            try:
                if name == "finish_investigation":
                    s.update(stop="policy_finish", finish=a.model_dump())
                    result = dict(stop=a.reason, stop_reason=a.stop_reason)
                elif sequential:
                    keys = s["pending"].get("batch_keys")
                    result = await t.execute(name, a, batch_keys=[tuple(k) for k in keys] if keys else None,
                                             rounds=remaining - 1)
                else:
                    result = await t.execute(name, a)
                status = "partial" if result.get("issues") or result.get("issue") else "ok"
            except (ValueError, KeyError) as exc:
                result = dict(issue=str(exc)[:400])
                status = "rejected"
            except Exception as exc:
                trace = getattr(self.model, "trace", None)
                issue = trace.clean(str(exc))[:400] if trace else ""
                result = dict(issue=issue or type(exc).__name__, error_type=type(exc).__name__)
                status = "failed"
            if (
                sequential
                and name == "start_work"
                and status in ("failed", "rejected")
                and a.target_id not in t.reasons
            ):
                sequential["closed"][a.target_id] = dict(
                    outcome="technical_block",
                    reason=result["issue"],
                    seen_evidence=list(t.positions()),
                    unread_relations=0,
                )
            if (
                sequential
                and name == "investigate_papers"
                and not a.alternate_relation
                and status != "rejected"
            ):
                first_reads = sequential.setdefault("first_reads", [])
                if sequential["active"] not in first_reads:
                    first_reads.append(sequential["active"])
                if promotion := s["pending"].get("registry_promotion"):
                    result["registry_promotion"] = promotion
            if scholar_candidates:
                verification = dict(
                    candidates=[
                        dict(person, status=result.get(person["key"],
                                                      "failed" if status in ("failed", "rejected") else "not_searched"))
                        for person in scholar_candidates
                    ],
                )
                sequential.setdefault("scholar_batches", {})[sequential["active"]] = verification
            after = METER.summary()["totals"]
            progress = feedback(t, prior, name, result, status, s)
            if status == "ok" or (status == "partial" and name == "review_evidence"):
                s["repeats"][key] = s["repeats"].get(key, 0) + 1
            if status in ("failed", "rejected"):
                self.failed_attempts[key] = self.failed_attempts.get(key, 0) + 1
            s.setdefault("goal_progress", {}).update(a.goal_progress)
            if status != "ok" or progress["outcome"] in ("no_gain", "missing_text_or_location"):
                s.setdefault("obstacles", []).append(dict(turn=turn, tool=name, result=progress))
            note = s["notebook"]
            if status not in ("failed", "rejected"):
                for field in ("strategy", "open_questions"):
                    if getattr(a, field) is not None:
                        note[field] = getattr(a, field)
                if a.finding:
                    note["findings"].append(dict(content=a.finding, refs=a.based_on))
            entries = list(logs)
            first = next((i + 1 for i, item in enumerate(entries) if item is last_log), 0)
            event = dict(
                logs=entries[first:],
                turn=turn,
                tool=name,
                args=a.model_dump(),
                progress=progress,
                result=result,
                status=status,
                seconds=round(monotonic() - start, 2),
                tokens=after["total_tokens"] - before["total_tokens"],
                calls=after["calls"] - before["calls"],
                requests=active.get().requests - requests if active.get() else 0,
            )
            if sequential:
                t.store_active()
                event.update(
                    previous_target=s["pending"].get("previous"),
                    target_id=getattr(a, "target_id", "") or sequential["active"],
                )
            if scholar_candidates:
                event["scholar_verification"] = verification
            save(t.folder / f"turn-{turn}.json", event)
            s["history"].append(
                dict(
                    tool=name,
                    reason=a.reason,
                    status=status,
                    turn=turn,
                    expected_gain=a.expected_gain,
                    goal_ids=a.goal_ids,
                    progress=progress,
                    query=(
                        a.model_dump(exclude=set(Decision.model_fields))
                        if name == "inspect_candidates"
                        else {}
                    ),
                )
            )
            live.finish_tool(event,t)
            s.update(last=result, pending=None)
            live.snapshot(t,s,remaining-1)
            if getattr(self.model, "trace", None):
                self.model.trace.render("running")
            self.checkpoint()
            with (t.folder / "turns.jsonl").open("a", encoding="utf8") as out:
                print(dump(event), file=out)
            if (
                status == "rejected"
                and len(s["history"]) >= 2
                and s["history"][-2]["status"] == "rejected"
            ):
                self.pause("连续两轮执行被拒绝，请检查参数和候选范围")
        s["status"] = "stopped"
        s["reading_coverage"] = self.reading_coverage()
        s["goal_evidence"] = evidence_by_goal(t)
        if getattr(t, "schedule", None):
            s["work_scope"] = t.work_context(0)
        self.checkpoint()
        return s
