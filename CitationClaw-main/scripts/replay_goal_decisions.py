"""Compare decision prompts after Yu Kai's first batch, without reading new papers."""

import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citationclaw.agent.decision import Model, POLICY
from citationclaw.agent.runtime import Runtime, pair
from citationclaw.agent.state import TOOLS, Task
from citationclaw.agent.supervisor import RepeatedCandidatePage, Supervisor, compact, load
from citationclaw.app.config_manager import ConfigManager
from citationclaw.app.log_manager import LogManager
from citationclaw.app.task_executor import TaskExecutor
from citationclaw.core.investigation_planner import PlannerConfig


def restore(run, output, manager):
    agent = run / "agent"
    recorded = load(agent / "contexts" / "5.json")
    task = Task.model_validate(dict(
        load(agent / "task.json"),
        citation_checks={
            "G2": {"uses": ["方法采用", "方法扩展"], "match": "any"},
            "G3": {"uses": ["方法采用", "方法扩展"]},
        },
    ))
    t = Runtime(
        TaskExecutor(LogManager(), manager), manager.get(), output, PlannerConfig(), task, fresh=True
    )
    facts = load(agent / "state.json")["facts"]
    for key, value in facts.items():
        setattr(t, key, value)
    # The pool was fetched in turn 2 and never expanded; only the first batch is visible here.
    t.rows = {r: row for r, row in t.rows.items() if t.versions[r] == "batch-001"}
    t.versions = {r: t.versions[r] for r in t.rows}
    for field in ("evidence", "metadata", "records"):
        setattr(t, field, {r: row for r, row in getattr(t, field).items() if r in t.rows})
    t.attempts = list(dict.fromkeys(pair(row)[1] for row in t.rows.values()))
    t.queue, t.profiles = recorded["queue"], {}
    t.reasons = {k: v["reason"] for k, v in recorded["targets"].items()}
    t.refresh()
    sup = Supervisor(t, None, recorded["original_request"])
    if set(t.attempts) != set(recorded["attempted_papers"]) or t.slots() != recorded["remaining_papers"]:
        raise ValueError("重建的批次和历史记录不符")
    observed = sup.context()
    context = dict(
        recorded,
        goal_evidence=observed["goal_evidence"],
        goal_progress={**recorded["goal_progress"], **{
            k: observed["goal_progress"][k] for k in t.task.citation_checks
        }},
        candidate_options=observed["candidate_options"],
    )
    trace = next(
        call for path in sorted((agent / "calls").glob("*.json"))
        if (call := load(path))["step"] == "5" and call["input"].get("tools")
    )
    old_prompt = next(m["content"] for m in trace["input"]["messages"] if m["role"] == "system")
    return sup, recorded, context, old_prompt, trace["input"]["tools"]


async def decide(model, sup, prompt, context, specs, *, current):
    context = deepcopy(context)
    available = {spec["function"]["name"]: spec for spec in specs}
    names = list(available)
    moves = []
    local_reads = {"inspect_candidates", "inspect_evidence"}
    sup.state["repeats"] = {}
    for _ in range(6):
        try:
            raw = await model.request(prompt, context, names, tool_specs=[available[n] for n in names])
        except ValueError as exc:
            context["correction"] = str(exc)
            moves.append(dict(tool="invalid_response", rejected=str(exc)))
            continue
        name = raw["tool"]
        args = raw["arguments"]
        move = dict(tool=name, arguments=args)
        moves.append(move)
        if name not in names:
            move["rejected"] = "Unavailable tool"
            break
        try:
            action = TOOLS[name].model_validate(args)
            if current or name != "finish_investigation":
                key = sup.validate(name, action)
        except (ValueError, KeyError) as exc:
            move["rejected"] = str(exc)
            context["correction"] = move["rejected"]
            if current and isinstance(exc, RepeatedCandidatePage):
                names = [n for n in names if n != "inspect_candidates"]
            continue
        if name not in local_reads:
            if name == "update_queue":
                move["picks"] = [sup.t.edges[r]["title"] for r in action.relation_ids]
            break
        if sum(m["tool"] in local_reads and "observation" in m for m in moves) == 3:
            move["not_executed"] = "local observation cap"
            break
        observation = await sup.t.execute(name, action)
        sup.state["repeats"][key] = 1
        move["observation"] = observation
        context["latest"] = compact(observation)
        context.pop("correction", None)
        context["remaining_rounds"] -= 1
        context["recent"] = [*context["recent"], dict(
            tool=name, reason=action.reason, goal_ids=action.goal_ids, status="ok"
        )][-3:]
        if name == "inspect_candidates":
            context["recent_queries"] = [*context["recent_queries"], args][-5:]
    return moves


async def main(run, live):
    manager = ConfigManager()
    with TemporaryDirectory(prefix="citationclaw-goal-replay-") as path:
        sup, recorded, current, old_prompt, old_specs = restore(run, Path(path), manager)
        result = {
            "remaining_attempts": current["remaining_attempts"],
            "frozen_goals": current["goal_evidence"],
            "candidate_options": current["candidate_options"],
            "historical_decision": load(run / "agent" / "turn-5.json")["args"],
        }
        config = manager.get()
        if live:
            if not config.openai_api_key:
                raise ValueError("决策回放需要配置主模型密钥；也可去掉 --live 检查冻结现场")
            result["model"] = config.openai_model
            for label, prompt, ctx, specs in (
                ("A", old_prompt, recorded, old_specs),
                ("B", POLICY, recorded, old_specs),
                ("C", POLICY, current, Model.tool_schemas(current, sup.t.available())),
            ):
                moves = await decide(Model(config), sup, prompt, ctx, specs, current=label == "C")
                result[label] = moves
                print(f"{label}: {', '.join(m['tool'] for m in moves)}", file=sys.stderr, flush=True)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="俞凯首批 8 篇的调查目录")
    parser.add_argument("--live", action="store_true", help="仅调用决策模型；不联网搜论文")
    args = parser.parse_args()
    asyncio.run(main(args.run, args.live))
