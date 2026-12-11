"""统一的 HTTP 访问层：缓存、重试、限流退避与显式降级。

设计目标
--------
1. 所有外部请求都能被缓存，保证同一轮分析可复现，且重跑不重复消耗额度。
2. 失败必须显式返回结构化错误（:class:`FetchError`），由上层决定降级方式，
   不允许静默返回空数据被当成"没有这个人/没有这篇论文"。
3. 不引入新依赖，只用标准库，避免影响原项目的依赖边界。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

USER_AGENT = (
    "CitationClaw-Enhance/1.0 (academic citation analysis; "
    "https://github.com/sunnyxrxrx/CitationClaw)"
)

DEFAULT_TIMEOUT = 40
DEFAULT_RETRIES = 3


class FetchError(RuntimeError):
    """外部数据源不可用。``degraded=True`` 表示可以继续进行下去。"""

    def __init__(self, url: str, status: int | None = None, message: str = "", degraded: bool = False):
        self.url = url
        self.status = status
        self.degraded = degraded
        super().__init__(f"{message or 'request failed'} ({status or 'n/a'}) {url}")


@dataclass
class FetchResult:
    url: str
    status: int
    body: bytes
    headers: dict
    from_cache: bool = False

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


class HttpCache:
    """按 URL+参数 哈希落盘的原始响应缓存（只缓存成功响应）。"""

    def __init__(self, root: Path | str | None):
        self.root = Path(root) if root else None
        if self.root:
            self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.root / digest[:2] / f"{digest}.json"

    def get(self, key: str) -> FetchResult | None:
        if not self.root:
            return None
        path = self._path(key)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        return FetchResult(
            url=payload.get("url", key), status=payload.get("status", 200),
            body=payload["body"].encode("utf-8"), headers=payload.get("headers") or {}, from_cache=True,
        )

    def put(self, key: str, result: FetchResult) -> None:
        if not self.root:
            return
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "url": result.url, "status": result.status,
            "headers": {k: v for k, v in result.headers.items() if k.lower() in {"content-type", "retry-after"}},
            "body": result.body.decode("utf-8", errors="replace"),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def build_url(url: str, params: dict | None = None) -> str:
    if not params:
        return url
    clean = {k: v for k, v in params.items() if v is not None and v != ""}
    if not clean:
        return url
    sep = "&" if urllib.parse.urlparse(url).query else "?"
    return f"{url}{sep}{urllib.parse.urlencode(clean, doseq=True)}"


def http_get(
    url: str,
    params: dict | None = None,
    *,
    headers: dict | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    cache: HttpCache | None = None,
    cache_key: str | None = None,
    allow_404: bool = False,
) -> FetchResult:
    """GET 请求。429/5xx 会按 ``Retry-After`` 或指数退避重试。"""

    full_url = build_url(url, params)
    if cache:
        cached = cache.get(cache_key or full_url)
        if cached is not None:
            return cached

    request_headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        request_headers.update(headers)

    last_error: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            request = urllib.request.Request(full_url, headers=request_headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
                result = FetchResult(
                    url=full_url, status=response.status, body=body,
                    headers={k: v for k, v in response.headers.items()},
                )
            if cache:
                cache.put(cache_key or full_url, result)
            return result
        except urllib.error.HTTPError as error:
            body = b""
            try:
                body = error.read()
            except Exception:  # pragma: no cover - 读取失败不影响主流程
                pass
            if error.code == 404 and allow_404:
                result = FetchResult(url=full_url, status=404, body=body, headers=dict(error.headers or {}))
                if cache:
                    cache.put(cache_key or full_url, result)
                return result
            wait = _retry_wait(error, attempt)
            last_error = FetchError(
                full_url, error.code,
                f"HTTP {error.code} {_error_tail(body)}",
                degraded=error.code in {401, 403, 404},
            )
            if error.code in {400, 401, 403, 404} or attempt == retries - 1:
                raise last_error from None
            time.sleep(wait)
            continue
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = FetchError(full_url, None, f"{type(error).__name__}: {error}", degraded=True)
            if attempt == retries - 1:
                raise last_error from None
            time.sleep(min(2 ** attempt, 8))
            continue
    raise last_error or FetchError(full_url, None, "unknown failure")


def _retry_wait(error: urllib.error.HTTPError, attempt: int) -> float:
    retry_after = (error.headers or {}).get("Retry-After", "") if error.headers else ""
    if str(retry_after).strip().isdigit():
        return min(float(retry_after), 30.0)
    if error.code == 429:
        return min(2 ** attempt + 1, 20)
    return min(2 ** attempt, 8)


def _error_tail(body: bytes, limit: int = 160) -> str:
    try:
        text = body.decode("utf-8", errors="replace")
    except Exception:  # pragma: no cover
        return ""
    return " ".join(text.split())[:limit]


def load_api_env(path: Path | str | None) -> dict:
    """读取项目根的 ``api`` 文件（KEY=VALUE），缺失时返回空字典。"""

    if not path:
        return {}
    file = Path(path)
    if not file.is_file():
        return {}
    values: dict = {}
    for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def resolve_secret(name: str, env_file: Path | str | None = None) -> str:
    """优先级：进程环境变量 > 项目 api 文件。"""

    value = os.environ.get(name, "").strip()
    if value:
        return value
    return load_api_env(env_file).get(name, "")
