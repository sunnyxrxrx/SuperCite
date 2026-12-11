"""测试 8：外部 API 失败时必须显式降级，不得静默返回空数据冒充"没有结果"。"""
from __future__ import annotations

import io
import urllib.error

import pytest

from citationclaw.enhance import net
from citationclaw.enhance.sources import ArxivSource, HomepageSource


class _FakeResponse(io.BytesIO):
    """最小可用的 urlopen 返回值替身。"""

    def __init__(self, body: bytes, status: int = 200):
        super().__init__(body)
        self.status = status
        self.headers = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    # 重试退避在测试里不真的等待
    monkeypatch.setattr(net.time, "sleep", lambda *_a, **_k: None)


def test_server_error_is_retried_then_raised(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 500, "boom", {}, io.BytesIO(b"server error"))

    monkeypatch.setattr(net.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(net.FetchError) as excinfo:
        net.http_get("https://example.org/api", retries=3)

    assert len(calls) == 3, "5xx 应重试到上限"
    assert excinfo.value.status == 500
    assert "server error" in str(excinfo.value)


def test_client_error_is_not_retried_and_marked_degraded(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 403, "forbidden", {}, io.BytesIO(b"quota"))

    monkeypatch.setattr(net.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(net.FetchError) as excinfo:
        net.http_get("https://example.org/api", retries=3)

    assert len(calls) == 1, "403/404 属于确定性失败，重试只会浪费额度"
    assert excinfo.value.degraded is True, "可降级的错误必须打上 degraded 标记"


def test_allow_404_returns_result_instead_of_raising(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 404, "missing", {}, io.BytesIO(b"nope"))

    monkeypatch.setattr(net.urllib.request, "urlopen", fake_urlopen)
    result = net.http_get("https://example.org/missing", retries=1, allow_404=True)
    assert result.status == 404
    assert result.body == b"nope"


def test_network_error_is_degraded(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(net.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(net.FetchError) as excinfo:
        net.http_get("https://example.org/api", retries=2)
    assert excinfo.value.degraded is True
    assert "dns failure" in str(excinfo.value)


def test_failed_response_is_not_cached(monkeypatch, tmp_path):
    cache = net.HttpCache(tmp_path)
    monkeypatch.setattr(net.urllib.request, "urlopen",
                        lambda request, timeout=None: (_ for _ in ()).throw(
                            urllib.error.HTTPError(request.full_url, 500, "boom", {}, io.BytesIO(b""))))
    with pytest.raises(net.FetchError):
        net.http_get("https://example.org/api", retries=1, cache=cache)
    assert list(tmp_path.rglob("*.json")) == [], "失败响应不能写进缓存，否则下次会把错误当结果"


def test_successful_response_is_served_from_cache(monkeypatch, tmp_path):
    cache = net.HttpCache(tmp_path)
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(1)
        return _FakeResponse(b'{"ok": true}')

    monkeypatch.setattr(net.urllib.request, "urlopen", fake_urlopen)
    first = net.http_get("https://example.org/api", cache=cache)
    second = net.http_get("https://example.org/api", cache=cache)

    assert first.json() == {"ok": True}
    assert second.from_cache is True
    assert len(calls) == 1, "同一 URL 第二次应命中缓存，不重复消耗额度"


def test_homepage_source_degrades_to_snapshot_with_error(monkeypatch):
    monkeypatch.setattr(net.urllib.request, "urlopen",
                        lambda request, timeout=None: (_ for _ in ()).throw(
                            urllib.error.HTTPError(request.full_url, 403, "blocked", {}, io.BytesIO(b""))))
    snapshot = HomepageSource().fetch("https://x-lance.sjtu.edu.cn/~kaiyu/")
    assert snapshot.error, "抓不到主页时必须带出错误原因，而不是返回空文本"
    assert snapshot.text == ""


def test_arxiv_source_returns_empty_string_on_failure(monkeypatch):
    monkeypatch.setattr(net.urllib.request, "urlopen",
                        lambda request, timeout=None: (_ for _ in ()).throw(urllib.error.URLError("timeout")))
    assert ArxivSource().find_pdf("Some Paper Title", ["Kai Yu"]) == "", \
        "arXiv 不可用时宁可返回空串，也不能把别的论文 PDF 当成目标论文"


def test_secret_resolution_prefers_env_over_api_file(monkeypatch, tmp_path):
    api_file = tmp_path / "api"
    api_file.write_text("OPENALEX_API_KEY=from-file\n", encoding="utf-8")

    monkeypatch.setenv("OPENALEX_API_KEY", "from-env")
    assert net.resolve_secret("OPENALEX_API_KEY", api_file) == "from-env"

    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    assert net.resolve_secret("OPENALEX_API_KEY", api_file) == "from-file"

    assert net.resolve_secret("MISSING_KEY", api_file) == ""
