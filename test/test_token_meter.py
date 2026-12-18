"""token_meter 的端到端测试：用本地假 OpenAI 服务验证拦截与聚合。"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from citationclaw.app.token_meter import METER, install, installed


def _start_server(with_usage: bool = True):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            self.rfile.read(length)
            payload = {
                "id": "chatcmpl-test", "object": "chat.completion", "created": 1,
                "model": "fake-model",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"},
                             "finish_reason": "stop"}],
            }
            if with_usage:
                payload["usage"] = {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/v1"


@pytest.fixture()
def meter():
    METER.reset()
    install()
    yield METER
    METER.reset()


def test_async_call_is_metered(meter):
    from openai import AsyncOpenAI

    server, base_url = _start_server()
    try:
        async def call():
            client = AsyncOpenAI(api_key="test", base_url=base_url)
            await client.chat.completions.create(
                model="fake-model", messages=[{"role": "user", "content": "hi"}],
            )

        asyncio.run(call())
        summary = meter.summary()
        assert summary["totals"]["prompt_tokens"] == 10
        assert summary["totals"]["completion_tokens"] == 20
        assert summary["totals"]["total_tokens"] == 30
        assert summary["totals"]["metered_calls"] == 1
        assert summary["by_stage"][0]["stage"]
        assert summary["records"][0]["model"] == "fake-model"
    finally:
        server.shutdown()


def test_sync_call_is_metered(meter):
    from openai import OpenAI

    server, base_url = _start_server()
    try:
        client = OpenAI(api_key="test", base_url=base_url)
        client.chat.completions.create(model="fake-model", messages=[{"role": "user", "content": "hi"}])
        assert meter.summary()["totals"]["total_tokens"] == 30
    finally:
        server.shutdown()


def test_missing_usage_counts_as_unmetered(meter):
    from openai import AsyncOpenAI

    server, base_url = _start_server(with_usage=False)
    try:
        async def call():
            client = AsyncOpenAI(api_key="test", base_url=base_url)
            await client.chat.completions.create(
                model="fake-model", messages=[{"role": "user", "content": "hi"}],
            )

        asyncio.run(call())
        summary = meter.summary()
        assert summary["totals"]["unmetered_calls"] == 1
        assert summary["totals"]["total_tokens"] == 0
        assert len(summary["unmetered"]) == 1
    finally:
        server.shutdown()


def test_terminal_and_json(meter, tmp_path):
    meter.record(model="m1", prompt_tokens=100, completion_tokens=50, module="citationclaw.app.task_executor")
    text = meter.render_terminal()
    assert "Token 用量汇总" in text
    assert "施引分析与描述抽取" in text
    path = meter.write_json(tmp_path / "token_usage.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["totals"]["total_tokens"] == 150
    assert data["by_stage"][0]["stage"] == "施引分析与描述抽取"


def test_install_is_idempotent():
    assert install() is False
    assert installed() is True


def test_selection_usage_is_combined_without_mutating_current_run():
    from citationclaw.app.token_meter import TokenMeter

    selection = TokenMeter()
    selection.record(model="fake", prompt_tokens=20, completion_tokens=5,
                     module="citationclaw.core.byline_search")
    selection.record_unmetered(model="fake", module="citationclaw.core.byline_search")
    run = TokenMeter()
    run.record(model="fake", prompt_tokens=10, completion_tokens=2,
               module="citationclaw.core.paper_profiler")

    prior = selection.summary()
    for _ in range(2):
        combined = run.summary(prior)
        assert combined["totals"]["total_tokens"] == 37
        assert combined["totals"]["calls"] == 3
        assert combined["totals"]["unmetered_calls"] == 1
        assert len(combined["by_stage"]) == 2
    assert run.summary()["totals"]["total_tokens"] == 12


def test_pipeline_injects_panel_by_default():
    """默认在报告末尾注入板块，--no-token-panel 才关。"""

    from scripts.run_scholar_pipeline import build_parser

    parser = build_parser()
    assert parser.parse_args(["--selection-file", "x.json"]).no_token_panel is False
    assert parser.parse_args(["--selection-file", "x.json", "--no-token-panel"]).no_token_panel is True


async def _wait_for_call(client):
    # 复刻 scholar_search_agent 的写法：wait_for 把协程包成 Task
    return await asyncio.wait_for(
        client.chat.completions.create(model="fake", messages=[{"role": "user", "content": "hi"}]),
        timeout=30,
    )


async def _threaded_call(client):
    def _sync():
        return client.chat.completions.create(model="fake", messages=[{"role": "user", "content": "hi"}])

    return await asyncio.to_thread(_sync)


def test_wait_for_keeps_business_module(meter):
    """asyncio.wait_for 包装后仍归到业务模块，而不是 asyncio.events。"""

    from openai import AsyncOpenAI

    server, base_url = _start_server()
    try:
        client = AsyncOpenAI(api_key="test", base_url=base_url)
        asyncio.run(_wait_for_call(client))
        record = meter.summary()["records"][0]
        assert record["module"] == __name__
        assert record["stage"] != "异步调度（未标注调用方）"
    finally:
        server.shutdown()


def test_to_thread_keeps_business_module(meter):
    """线程池里执行的同步调用也应归到提交它的模块。"""

    from openai import OpenAI

    server, base_url = _start_server()
    try:
        client = OpenAI(api_key="test", base_url=base_url)
        asyncio.run(_threaded_call(client))
        record = meter.summary()["records"][0]
        assert record["module"] == __name__
    finally:
        server.shutdown()
