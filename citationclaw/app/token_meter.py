"""Token 用量计量。

"""
from __future__ import annotations

from datetime import datetime
import inspect
import json
from pathlib import Path
import threading
import time
import unicodedata

# 调用方模块 -> 业务阶段名。未列出的模块回退到模块路径末两段。
STAGE_LABELS = {
    "citationclaw.core.byline_search": "Phase 0 · 研究方向筛选",
    "citationclaw.app.task_executor": "施引分析与描述抽取",
    "citationclaw.app.main": "Web 会话",
    "citationclaw.core.dashboard_generator": "看板洞察与问答语料",
    "citationclaw.core.scholar_search_agent": "知名学者检索",
    "citationclaw.core.author_searcher": "学者深度检索",
    "citationclaw.agent.decision": "任务理解、调查决策与整合",
    "citationclaw.app.decision": "调查调度",
    "citationclaw.core.paper_profiler": "论文画像",
    "citationclaw.core.pdf_author_extractor": "PDF 作者抽取",
    "citationclaw.core.pdf_downloader": "PDF 获取与补全",
    "citationclaw.core.author_record_postprocess": "作者记录清洗",
    "citationclaw.core.structured_author_fetcher": "结构化作者补全",
    "citationclaw.core.entity_matcher": "实体匹配",
    "citationclaw.core.pipeline_adapter": "流水线适配",
    "citationclaw.skills.phase2_author_intel": "施引作者情报",
    "citationclaw.core.scholar_verification": "知名学者评估",
    "citationclaw.core.scholar_investigation": "知名学者评估",
    "citationclaw.core.citation_impact": "施引抽取",
    "citationclaw.skills.phase4_scholar_assess": "知名学者评估",
    "citationclaw.skills.phase3_citation_extract": "施引抽取",
    "citationclaw.skills.phase5_report": "报告生成",
}

NOTE = (
    "token 数来自每次响应的 usage 字段；流式调用或供应商未返回 usage 时只计调用次数，"
    "不推算 token；本页不折算金额。"
)


def stage_for(module: str) -> str:
    """模块名转业务阶段名。"""

    if not module:
        return "未标注调用方"
    if module in STAGE_LABELS:
        return STAGE_LABELS[module]
    if module.startswith(("asyncio.", "concurrent.")):
        # 帧链被事件循环/线程池覆盖，拿不到业务模块。
        return "异步调度（未标注调用方）"
    parts = module.split(".")
    if len(parts) >= 2 and parts[0] == "citationclaw":
        return ".".join(parts[-2:])
    return module


class TokenMeter:
    """线程安全的 token 累加器。"""

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._records: list[dict] = []
            self._unmetered: list[dict] = []
            self._started_at = time.time()

    def record(
        self,
        *,
        model: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        module: str = "",
        stream: bool = False,
        elapsed: float = 0.0,
    ) -> None:
        """记录一次调用。``module`` 为空时按「未标注调用方」统计。"""

        prompt_tokens = int(prompt_tokens or 0)
        completion_tokens = int(completion_tokens or 0)
        total_tokens = int(total_tokens or 0)
        if total_tokens <= 0:
            total_tokens = prompt_tokens + completion_tokens
        record = {
            "t": round(time.time() - self._started_at, 2),
            "model": model or "unknown",
            "stage": stage_for(module),
            "module": module,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "elapsed": round(elapsed, 3),
        }
        with self._lock:
            self._records.append(record)

    def record_unmetered(self, *, model: str, module: str, stream: bool = False) -> None:
        """记录一次拿不到 usage 的调用。"""

        with self._lock:
            self._unmetered.append({
                "t": round(time.time() - self._started_at, 2),
                "model": model or "unknown",
                "stage": stage_for(module),
                "module": module,
                "stream": bool(stream),
            })

    @staticmethod
    def _aggregate(records: list[dict], key: str) -> list[dict]:
        buckets: dict[str, dict] = {}
        for record in records:
            name = record[key]
            bucket = buckets.setdefault(name, {
                key: name, "calls": 0, "prompt_tokens": 0,
                "completion_tokens": 0, "total_tokens": 0, "elapsed": 0.0,
            })
            bucket["calls"] += 1
            bucket["prompt_tokens"] += record["prompt_tokens"]
            bucket["completion_tokens"] += record["completion_tokens"]
            bucket["total_tokens"] += record["total_tokens"]
            bucket["elapsed"] = round(bucket["elapsed"] + record["elapsed"], 3)
        rows = list(buckets.values())
        rows.sort(key=lambda item: (-item["total_tokens"], -item["calls"], item[key]))
        return rows

    def summary(self, prior: dict | None = None) -> dict:
        """当前累计结果的快照。"""

        with self._lock:
            records = list(self._records)
            unmetered = list(self._unmetered)
            started_at = self._started_at

        duration = time.time() - started_at
        if prior is not None:
            offset = prior["duration_seconds"]
            records = prior["records"] + [dict(item, t=item["t"] + offset) for item in records]
            unmetered = prior["unmetered"] + unmetered
            duration += offset

        by_stage = self._aggregate(records, "stage")
        by_model = self._aggregate(records, "model")
        # 明细里带上阶段中文名，看板直接消费
        detail = sorted(records, key=lambda item: item["t"])
        totals = {
            "calls": len(records) + len(unmetered),
            "metered_calls": len(records),
            "unmetered_calls": len(unmetered),
            "prompt_tokens": sum(item["prompt_tokens"] for item in records),
            "completion_tokens": sum(item["completion_tokens"] for item in records),
            "total_tokens": sum(item["total_tokens"] for item in records),
        }
        totals["average_tokens"] = (
            round(totals["total_tokens"] / len(records), 1) if records else 0.0
        )
        return {
            "schema_version": 1,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "duration_seconds": round(duration, 1),
            "totals": totals,
            "by_stage": by_stage,
            "by_model": by_model,
            "unmetered": unmetered,
            "records": detail,
            "notes": [NOTE],
        }

    def write_json(self, path) -> Path:
        """把汇总写到 ``path``，返回实际路径。"""

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.summary(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        return path

    def render_terminal(self, width: int = 74, *, summary: dict | None = None) -> str:
        """终端汇总块。"""

        data = self.summary() if summary is None else summary
        totals = data["totals"]

        def comma(value) -> str:
            return f"{value:,}"

        def bar(value: int, peak: int, cells: int = 12) -> str:
            if peak <= 0:
                return ""
            filled = max(1, round(value / peak * cells)) if value else 0
            return "#" * filled + "." * (cells - filled)

        def display_width(text: str) -> int:
            return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)

        def ljust(text: str, size: int) -> str:
            return text + " " * max(0, size - display_width(text))

        def rjust(text: str, size: int) -> str:
            return " " * max(0, size - display_width(text)) + text

        lines = ["=" * width, "Token 用量汇总", "=" * width]
        lines.append(
            f"调用 {comma(totals['calls'])} 次（计量 {comma(totals['metered_calls'])}，"
            f"未计量 {comma(totals['unmetered_calls'])}）｜耗时 {data['duration_seconds']:.0f}s"
        )
        lines.append(
            f"prompt {comma(totals['prompt_tokens'])} ｜ completion {comma(totals['completion_tokens'])}"
            f" ｜ 合计 {comma(totals['total_tokens'])} ｜ 均次 {comma(totals['average_tokens'])}"
        )
        if data["by_model"]:
            lines.append("-" * width)
            peak = max(item["total_tokens"] for item in data["by_model"]) or 1
            lines.append("按模型：")
            for item in data["by_model"]:
                share = item["total_tokens"] / totals["total_tokens"] * 100 if totals["total_tokens"] else 0
                lines.append(
                    f"  {ljust(item['model'][:34], 34)} {rjust(comma(item['total_tokens']), 11)} "
                    f"{share:5.1f}% {rjust(str(item['calls']), 4)} 次  {bar(item['total_tokens'], peak)}"
                )
        if data["by_stage"]:
            lines.append("-" * width)
            peak = max(item["total_tokens"] for item in data["by_stage"]) or 1
            lines.append("按阶段：")
            for item in data["by_stage"]:
                share = item["total_tokens"] / totals["total_tokens"] * 100 if totals["total_tokens"] else 0
                lines.append(
                    f"  {ljust(item['stage'][:16], 32)} {rjust(comma(item['total_tokens']), 11)} "
                    f"{share:5.1f}% {rjust(str(item['calls']), 4)} 次  {bar(item['total_tokens'], peak)}"
                )
        if totals["unmetered_calls"]:
            lines.append("-" * width)
            lines.append(
                f"未计量 {totals['unmetered_calls']} 次调用没有 usage（流式或供应商未返回），只计数不推算 token。"
            )
        lines.append("=" * width)
        return "\n".join(lines)


METER = TokenMeter()
_installed = False


def _caller_module() -> str:
    """取真正的业务调用方模块。

    """

    frame = inspect.currentframe()
    fallback = ""
    try:
        current = frame.f_back if frame else None
        while current is not None:
            module = current.f_globals.get("__name__", "")
            if module and module != __name__:
                if module.startswith("citationclaw."):
                    return module
                if not module.startswith(
                    ("openai", "asyncio", "concurrent", "threading", "anyio", "httpx")
                ):
                    fallback = fallback or module
            current = current.f_back
    finally:
        del frame
    return fallback


def _request_model(kwargs: dict) -> str:
    return str(kwargs.get("model") or "")


def _capture(response, kwargs: dict, module: str, started: float, stream: bool) -> None:
    """从响应里取 usage 入账；取不到只记未计量。"""

    model = str(getattr(response, "model", "") or _request_model(kwargs) or "unknown")
    usage = getattr(response, "usage", None)
    prompt = getattr(usage, "prompt_tokens", None) if usage is not None else None
    completion = getattr(usage, "completion_tokens", None) if usage is not None else None
    total = getattr(usage, "total_tokens", None) if usage is not None else None
    if prompt is None and completion is None and total is None:
        METER.record_unmetered(model=model, module=module, stream=stream)
        return
    METER.record(
        model=model,
        prompt_tokens=prompt or 0,
        completion_tokens=completion or 0,
        total_tokens=total or 0,
        module=module,
        stream=stream,
        elapsed=time.time() - started,
    )


def install() -> bool:

    global _installed
    if _installed:
        return False
    try:
        from openai.resources.chat.completions import AsyncCompletions, Completions
    except Exception:
        return False

    from citationclaw import live

    sync_create = Completions.create
    async_create = AsyncCompletions.create

    def wrapped_create(self, *args, **kwargs):
        started = time.time()
        stream = bool(kwargs.get("stream"))
        meta = live.model_start(kwargs, _caller_module()) if live.current.get() else None
        try:
            response = sync_create(self, *args, **kwargs)
        except BaseException as exc:
            live.model_end(meta, started, error=exc)
            raise
        live.model_end(meta, started, response=response)
        try:
            _capture(response, kwargs, _caller_module(), started, stream)
        except Exception:
            # 计量失败不影响主流程
            pass
        return response

    async def wrapped_async_create(self, *args, **kwargs):
        started = time.time()
        stream = bool(kwargs.get("stream"))
        meta = live.model_start(kwargs, _caller_module()) if live.current.get() else None
        try:
            response = await async_create(self, *args, **kwargs)
        except BaseException as exc:
            live.model_end(meta, started, error=exc)
            raise
        live.model_end(meta, started, response=response)
        try:
            _capture(response, kwargs, _caller_module(), started, stream)
        except Exception:
            pass
        return response

    wrapped_create.__wrapped__ = sync_create
    wrapped_async_create.__wrapped__ = async_create
    Completions.create = wrapped_create
    AsyncCompletions.create = wrapped_async_create
    _installed = True
    return True


def installed() -> bool:
    return _installed
