"""The only owner of the investigation loop and its durable commit point."""

import json
from collections import Counter
from time import monotonic

from citationclaw.app.token_meter import METER
from .state import TOOLS, Decision
from .decision import POLICY, dump
from .budget import active
from .runtime import require, pair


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
            runtime.refresh()
            # Rebuild the append-only view if a crash happened between checkpoint and append.
            if self.state["history"]:
                events = runtime.folder / "events.jsonl"
                committed = [
                    load(runtime.folder / f"turn-{row['turn']}.json") for row in self.state["history"]
                ]
                tmp = events.with_suffix(".tmp")
                tmp.write_text("".join(dump(ev) + "\n" for ev in committed), encoding="utf8")
                tmp.replace(events)
        (runtime.folder / "contexts").mkdir(exist_ok=True)

    def checkpoint(self):
        t, s = self.t, self.state
        if active.get():
            save(t.folder / "requests.json", active.get().requests)
        save(self.path, dict(state=s, facts={k: getattr(t, k) for k in FIELDS}))
        for name, obj in (("queue", t.queue), ("notebook", s["notebook"]), ("filters", t.filters)):
            save(t.folder / (name + ".json"), obj)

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
                missing=Counter(x["location_status"] for x in rows if not x.get("Citation_Descriptions")),
            )
        authors = [
            {k: p[k] for k in ("key", "name", "relations", "reasons")}
            for p in t.candidates()
            if p["key"] not in t.profiles
        ]
        steps = 0 if t.rows else 1 if t.queue else 2 if t.edges else 3 if t.works else 4
        rejected = [
            load(t.folder / f"turn-{h['turn']}.json")
            for h in s["history"][-2:]
            if h["status"] == "rejected"
        ]
        return dict(
            minimum_actions_to_first_read=steps,
            latest_rejection=compact(rejected[-1:], 1500),
            allowed_target_ids=list(t.sources),
            recent_queries=[
                load(t.folder / f"turn-{h['turn']}.json")["args"].get("keywords")
                for h in s["history"][-5:]
                if h["tool"] == "inspect_candidates"
            ],
            original_request=self.request,
            task=t.task.model_dump(exclude={"provenance", "goals"}),
            goals=self.goals,
            targets=summaries,
            candidates=len(t.cards),
            fetched={k: v["collected"] for k, v in t.sources.items()},
            remaining_papers=t.task.paper_limit - len(t.attempts),
            remaining_rounds=t.task.rounds - len(s["history"]),
            queue=t.queue,
            notebook=compact(s["notebook"], 3500),
            recent=s["history"][-3:],
            latest=compact(s["last"]),
            eligible_authors=compact(authors[:10], 3000),
            verified=[x["name"] for x in t.profiles.values() if x["verification_status"] == "verified"],
        )

    def validate(self, name, a):
        t, s = self.t, self.state
        require(set(a.goal_ids) <= self.goals.keys(), "Unknown goal")
        refs = set(t.works) | set(t.edges) | set(t.rows) | set(t.positions()) | set(t.profiles)
        require(set(a.based_on) <= refs, "Unknown basis")
        if a.finding:
            require(set(a.based_on) & t.positions().keys(), "未取得原文时请删除finding和based_on参数")
        if name == "fetch_citations":
            require(set(a.target_ids) <= t.works.keys(), "Only known work IDs are allowed")
            if t.task.fetch_target_limit:
                require(
                    len(set(a.target_ids) | set(t.sources)) <= t.task.fetch_target_limit, "Retrieval limit"
                )
        if name == "review_evidence":
            require(a.evidence_id in t.positions(), "Position not found")
        if name == "inspect_evidence":
            require(
                set(a.ids) <= set(t.positions()) | set(t.profiles) | set(t.rows), "Unknown evidence IDs"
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
        key = json.dumps([name, args, len(t.edges), len(t.rows), len(t.profiles), t.queue], sort_keys=True)
        require(s["repeats"].get(key, 0) < 2, "No further identical attempts")
        if name == "finish_investigation":
            require(
                a.goals.keys() == self.goals.keys() and all(x.strip() for x in a.goals.values()),
                "Explain every goal",
            )
            require((t.rows and t.positions()) or a.unresolved, "Report insufficient evidence")
            require(not t.rows or t.selected, "Missing representative works")
        if name == "investigate_papers":
            keys = t.batch_keys(a)
            require(
                len(set(t.attempts) | {c for _, c in keys}) <= t.task.paper_limit, "Paper budget exceeded"
            )
        return key

    async def choose(self, context):
        names = self.t.available()
        for attempt in range(2):
            try:
                raw = await self.model.request(POLICY, context, names)
                name = raw["tool"]
                save(
                    self.t.folder / "contexts" / f"{len(self.state['history'])+1}-decision-{attempt}.json",
                    raw,
                )
                require(name in names, "Unavailable tool")
                a = TOOLS[name].model_validate(raw["arguments"])
                key = self.validate(name, a)
                return name, a, key
            except Exception as exc:
                if isinstance(exc, (KeyError, ValueError)) and hasattr(self.model, "native"):
                    self.model.native = False
                context["correction"] = (
                    str(exc)[:450] if isinstance(exc, (KeyError, ValueError)) else type(exc).__name__
                )
        if active.get() and active.get().exhausted():
            self.state["stop"] = active.get().exhausted()
            return None
        self.pause(context["correction"])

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
            before = METER.summary()["totals"]
            requests = active.get().requests if active.get() else 0
            if s["pending"]:
                pending = s["pending"]
                name, key = pending["name"], pending["key"]
                a = TOOLS[name].model_validate(pending["args"])
            else:
                context = self.context()
                save(t.folder / "contexts" / f"{turn}.json", context)
                choice = await self.choose(context)
                if not choice:
                    break
                name, a, key = choice
                s["pending"] = dict(name=name, args=a.model_dump(), key=key)
                if name == "investigate_papers":
                    t.attempts = list(dict.fromkeys(t.attempts + [c for _, c in t.batch_keys(a)]))
                self.checkpoint()
            t.log(f"第 {turn} 轮 {name} · {a.reason}")
            try:
                if name == "finish_investigation":
                    s.update(stop="policy_finish", finish=a.model_dump())
                    result = dict(stop=a.reason)
                else:
                    result = await t.execute(name, a)
                status = "partial" if result.get("issues") or result.get("issue") else "ok"
            except (ValueError, KeyError) as exc:
                result = dict(issue=str(exc)[:400])
                status = "rejected"
            except Exception as exc:
                result = dict(issue=type(exc).__name__)
                status = "failed"
            after = METER.summary()["totals"]
            s["repeats"][key] = s["repeats"].get(key, 0) + 1
            note = s["notebook"]
            if status not in ("failed", "rejected"):
                for field in ("strategy", "open_questions"):
                    if getattr(a, field) is not None:
                        note[field] = getattr(a, field)
                if a.finding:
                    note["findings"].append(dict(content=a.finding, refs=a.based_on))
            event = dict(
                turn=turn,
                tool=name,
                args=a.model_dump(),
                result=result,
                status=status,
                seconds=round(monotonic() - start, 2),
                tokens=after["total_tokens"] - before["total_tokens"],
                calls=after["calls"] - before["calls"],
                requests=active.get().requests - requests if active.get() else 0,
            )
            save(t.folder / f"turn-{turn}.json", event)
            s["history"].append(dict(tool=name, reason=a.reason, status=status, turn=turn))
            s.update(last=result, pending=None)
            self.checkpoint()
            with (t.folder / "events.jsonl").open("a", encoding="utf8") as out:
                print(dump(event), file=out)
            if status == "rejected" and len(s["history"]) >= 2 and s["history"][-2]["status"] == "rejected":
                self.pause("连续两轮执行被拒绝，请检查参数和候选范围")
        s["status"] = "stopped"
        self.checkpoint()
        return s
