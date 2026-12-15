"""Phase 0 方向分类：批次标签数不齐时的自动拆分重试。"""
import asyncio
import json

import pytest

from citationclaw.core import byline_search


class _Result:
    def __init__(self, content):
        self.choices = [type("C", (), {"message": type("M", (), {"content": content})()})()]


class _FakeClient:
    """只保留 chat.completions.create，并按批大小返回不同质量的标签。"""

    def __init__(self, calls, **kwargs):
        self.calls = calls
        self.base_url = kwargs.get("base_url", "")
        self.chat = type("Chat", (), {"completions": self})()

    async def create(self, **kwargs):
        rows = json.loads(kwargs["messages"][1]["content"].split("\n共 ")[0])
        n = len(rows)
        self.calls.append(n)
        labels = [2] * n
        if n >= 20: 
            labels = labels[:-2]
        return _Result(json.dumps({"labels": labels}))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Config:
    openai_api_key = "k"
    openai_base_url = "https://api.deepseek.com"
    openai_model = "deepseek-flash"


def test_split_retry_when_labels_short(tmp_path, monkeypatch):
    calls = []

    import openai

    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: _FakeClient(calls, **kw))
    monkeypatch.setattr(byline_search, "make_async_client", lambda **kw: None)

    works = [{"title": f"paper {i}", "primary_topic": "t", "abstract": ""} for i in range(25)]
    asyncio.run(byline_search.screen(works, "语音识别", _Config(), tmp_path))

    assert all(w["direction_first"] == 2 for w in works)
    assert calls[0] == 25, calls          # 先按满批请求
    assert 25 not in calls[1:], calls     # 失败后只请求更小的批次
    assert sum(calls[1:]) == 25, calls    # 拆分后覆盖全部 25 篇
    assert list(tmp_path.glob("*.split")), "应写入拆分标记，避免下次重复试满批"


def test_single_item_failure_raises(tmp_path, monkeypatch):
    calls = []

    import openai

    class _AlwaysShort(_FakeClient):
        async def create(self, **kwargs):
            self.calls.append(1)
            return _Result(json.dumps({"labels": []}))

    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: _AlwaysShort(calls, **kw))
    monkeypatch.setattr(byline_search, "make_async_client", lambda **kw: None)

    works = [{"title": "only", "primary_topic": "t", "abstract": ""}]
    with pytest.raises(RuntimeError, match="方向分类失败"):
        asyncio.run(byline_search.screen(works, "语音识别", _Config(), tmp_path))
