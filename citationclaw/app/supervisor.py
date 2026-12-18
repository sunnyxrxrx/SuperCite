"""Bounded investigation loop. Only the supervisor can execute or stop a run."""
import asyncio
import json
from time import monotonic

from .context import build_context
from .decision import decide
from .investigation_tools import write
from .token_meter import METER


class InvestigationSupervisor:
    def __init__(self, tools, *, rounds=6, policy=decide):
        self.tools, self.rounds, self.policy = tools, rounds, policy
        self.tried, self.history = set(), []
        self.failures = []
        self.stop = None

    async def call(self, name, func, *args, **kwargs):
        if self.tools.executor.should_cancel:
            raise asyncio.CancelledError
        start = monotonic()
        meter = METER.summary()["totals"]
        event = dict(tool=name, status="ok")
        try:
            value = await func(*args, **kwargs)
            event["result"] = value
            if value.get("issue") or value.get("issues"):
                event["status"] = "partial"
            return value
        except Exception as exc:
            event.update(status="failed", error=type(exc).__name__)
            self.failures.append(name)
            raise
        finally:
            after = METER.summary()["totals"]
            event["cost"] = dict(seconds=round(monotonic()-start, 3),
                                 tokens=after["total_tokens"]-meter["total_tokens"],
                                 model_calls=after["calls"]-meter["calls"])
            with (self.tools.folder / "events.jsonl").open("a", encoding="utf8") as stream:
                print(json.dumps(event, ensure_ascii=False), file=stream)

    def checkpoint(self):
        t = self.tools
        state = dict(stop=self.stop, selected=t.selected, spent=t.spent, remaining=t.cfg.budget-t.spent,
                     relations=list(t.rows), scholars=list(t.profiles), decisions=self.history,
                     failures=self.failures)
        write(t.folder / "state.json", state)
        return state

    async def choose(self, context):
        menu = context["menu"]
        try:
            result = await self.policy(self.tools.config, context)
            index = result["index"]
            if type(index) is not int or not 0 <= index < len(menu) or not isinstance(result["reason"], str):
                raise ValueError("Invalid decision")
            return dict(action=menu[index], reason=result["reason"][:300], source="model")
        except Exception as exc:
            default = next((m for m in menu if m["tool"] != "verify"), menu[-1])
            return dict(action=default, reason=f"规划不可用，按缺口和排名补查 ({type(exc).__name__})",
                        source="fallback")

    async def read(self, count, focus=None, plan_only=False):
        t = self.tools
        async def select():
            choices = t.select_papers(count, focus)
            return dict(focus=focus, relations=[(a, b, v) for (a, b), v in choices.items()])
        result = await self.call("select_papers", select)
        choices = {(a, b): v for a, b, v in result["relations"]}
        if plan_only:
            t.freeze(choices)
        elif choices:
            await self.call("investigate_papers", t.investigate_papers, choices)

    async def dispatch(self, action, reason):
        t = self.tools
        name = action["tool"]
        if name in ("focus", "read"):
            if name == "focus":
                self.tried.add(("focus", action["target"]))
            await self.read(action["count"], action.get("target"))
        elif name == "fetch":
            key = action["target"]
            self.tried.add(("fetch", key))
            await self.call("fetch_citations", t.fetch_citations, t.sources[key]["target_metadata"],
                            list(t.sources).index(key)+1)
            if t.pool is None:
                await self.call("rank_candidates", t.rank_candidates)
        elif name == "review":
            rid, eid = action["relation"], action["evidence"]
            self.tried.add(("review", rid, eid))
            await self.call("review_evidence", t.review_evidence, rid, eid, reason)
        elif name == "alternate":
            rid = action["relation"]
            self.tried.add(("alternate", action["citing"]))
            await self.call("investigate_papers", t.try_alternate, rid)
        elif name == "verify":
            await self.call("verify_scholars", t.verify_scholars, {action["key"]})
        else:
            raise ValueError("Unknown action")

    async def run(self, selection, plan_only=False):
        t = self.tools
        papers = selection["selected_publications"]
        for i, paper in enumerate(papers, 1):
            await self.call("fetch_citations", t.fetch_citations, paper, i)
        await self.call("rank_candidates", t.rank_candidates)
        initial = t.cfg.budget if plan_only else max(1, (t.cfg.budget * 3 + 4) // 5)
        await self.read(initial, plan_only=plan_only)
        if plan_only:
            self.stop = "plan_only"
            return self.checkpoint()
        for turn in range(self.rounds):
            self.checkpoint()
            context = build_context(t, self.tried, self.rounds-turn, self.history)
            author = selection.get("author") or {}
            context["scholar"] = {k: author.get(k) for k in ("name", "institution_id", "direction", "authorId")}
            if all(a["tool"] in ("finish", "verify") for a in context["menu"]):
                self.stop = "no_more_actions"
                break
            write(t.folder / f"context-{turn+1}.json", context)
            decision = await self.call("decide", self.choose, context)
            self.history.append(decision)
            action = decision["action"]
            t.log(f"Supervisor {turn+1} · {action['tool']} · {decision['reason']}")
            if action["tool"] == "finish":
                self.stop = "policy_finish"
                break
            try:
                await self.dispatch(action, decision["reason"])
            except Exception as exc:
                if t.pool is None or t.executor.should_cancel:
                    raise
                decision["error"] = type(exc).__name__
                t.log(f"补查失败 {type(exc).__name__}，保留已有证据")
                if action["tool"] in ("read", "focus"):
                    self.stop = "batch_failed"
                    break
        else:
            self.stop = "round_limit"
        try:
            await self.call("verify_scholars", t.verify_scholars)
        except Exception as exc:
            t.log(f"学者核验未完成 {type(exc).__name__}，仅导出已有核验依据")
        state = self.checkpoint()
        await self.call("generate_report", t.generate_report)
        return state
