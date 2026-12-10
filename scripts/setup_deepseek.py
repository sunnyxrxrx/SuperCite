"""Configure CitationClaw and probe DeepSeek without printing credentials."""

import argparse
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "https://api.deepseek.com"


def read_credentials(path: Path) -> dict[str, str]:
    """Read labelled credentials or legacy raw DeepSeek and ScraperAPI tokens."""
    credentials: dict[str, str] = {}
    labels = {
        "deepseek": "deepseek",
        "deepseek_api_key": "deepseek",
        "s2": "s2",
        "s2_api_key": "s2",
        "semantic_scholar_api_key": "s2",
        "openalex": "openalex",
        "openalex_api_key": "openalex",
        "scraper": "scraper",
        "scraperapi": "scraper",
        "scraper_api_key": "scraper",
        "scraperapi_api_key": "scraper",
    }
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(.*)", value)
        if match:
            kind = labels.get(match.group(1).lower())
            if not kind:
                raise ValueError("Unknown credential label; credential values are hidden.")
            value = match.group(2)
            if not value:
                continue
        else:
            kind = "deepseek" if value.startswith("sk-") else "scraper"
        if any(character.isspace() for character in value):
            raise ValueError("Each credential must be a single token.")
        if kind in credentials:
            raise ValueError("Duplicate credential type; credential values are hidden.")
        credentials[kind] = value
    if not credentials.get("deepseek"):
        raise ValueError("The API file is missing a DeepSeek credential.")
    return credentials


def read_key(path: Path) -> str:
    return read_credentials(path)["deepseek"]


def redact(text: str, *keys: str) -> str:
    for key in keys:
        if key:
            text = text.replace(key, "[REDACTED]")
    return re.sub(r"\bsk-[A-Za-z0-9*_.-]{8,}", "[REDACTED]", text)


def check_scraper(key: str) -> bool:
    request = urllib.request.Request(
        "https://api.scraperapi.com/account?" + urlencode({"api_key": key})
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    try:
        with opener.open(request, timeout=30) as response:
            status, body = response.status, json.load(response)
        quota = {
            field: body[field]
            for field in ("requestCount", "requestLimit", "concurrencyLimit")
            if isinstance(body.get(field), (int, float))
        }
        success = status == 200 and bool(quota)
        print(json.dumps({
            "check": "scraperapi_account",
            "http_status": status,
            "success": success,
            **quota,
        }))
        return success
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        print(json.dumps({
            "check": "scraperapi_account",
            "success": False,
            "message": redact(str(error), key)[:400],
        }))
        return False

def request_json(key: str, path: str, payload=None, timeout: int = 60):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        BASE_URL + path,
        data=data,
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        try:
            body = json.loads(error.read())
            detail = body.get("error", body)
            message = detail.get("message", "") if isinstance(detail, dict) else ""
            code = detail.get("code") if isinstance(detail, dict) else None
        except (ValueError, AttributeError):
            message, code = "Non-JSON error response", None
        return error.code, {
            "error_code": code,
            "message": redact(message, key)[:400],
        }
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return 0, {"message": redact(str(error), key)[:400]}


def check_api(key: str, model: str, check_web: bool) -> bool:
    status, body = request_json(key, "/models", timeout=25)
    models = [item.get("id") for item in body.get("data", [])]
    print(json.dumps({"check": "models", "http_status": status, "models": models}))
    if status != 200:
        print(json.dumps(body, ensure_ascii=False))
        return False

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with OK only."}],
        "max_tokens": 32,
        "stream": False,
        "thinking": {"type": "disabled"},
    }
    status, body = request_json(key, "/chat/completions", payload)
    choices = body.get("choices", [])
    content = choices[0].get("message", {}).get("content", "") if choices else ""
    success = status == 200 and bool(content.strip())
    print(json.dumps({
        "check": "chat",
        "http_status": status,
        "requested_model": model,
        "response_model": body.get("model"),
        "success": success,
        "usage": body.get("usage", {}),
    }, ensure_ascii=False))
    if not success:
        print(json.dumps(body if status != 200 else {"message": "Empty answer"}))
        return False
    if not check_web:
        return True

    payload.update({
        "messages": [{
            "role": "user",
            "content": (
                "Search the official Shanghai Jiao Tong University faculty website "
                "for Kai Yu (俞凯). Return one official faculty URL and a short "
                "statement about his academic honors. Use a real web search."
            ),
        }],
        "tools": [{"type": "deepseek_web_search"}],
        "max_tokens": 512,
    })
    status, body = request_json(key, "/chat/completions", payload, timeout=120)
    choices = body.get("choices", [])
    message = choices[0].get("message", {}) if choices else {}
    steps = message.get("server_tool_calls", [])
    calls = [call for step in steps for call in step.get("calls", [])]
    searches = [
        call for call in calls
        if call.get("type") == "deepseek_web_search"
        and call.get("status") == "completed"
    ]
    sources = [
        source.get("url") for call in searches for source in call.get("sources", [])
        if source.get("url")
    ]
    annotations = message.get("annotations", [])
    sources.extend(
        item.get("url_citation", {}).get("url")
        for item in annotations
        if item.get("url_citation", {}).get("url")
    )
    success = status == 200 and bool(searches) and bool(message.get("content"))
    print(json.dumps({
        "check": "native_web_search",
        "http_status": status,
        "success": success,
        "completed_search_calls": len(searches),
        "source_urls": list(dict.fromkeys(sources)),
        "usage": body.get("usage", {}),
    }, ensure_ascii=False))
    if status != 200:
        print(json.dumps(body, ensure_ascii=False))
    return success


def configure(
    key: str, model: str, scraper_key: str | None = None, *, s2_key: str | None = None,
    openalex_key: str | None = None,
):
    sys.path.insert(0, str(ROOT))
    from citationclaw.app.config_manager import ConfigManager

    manager = ConfigManager()
    updates = dict(
        openai_api_key=key,
        openai_base_url=BASE_URL,
        openai_model=model,
        light_api_key=key,
        light_base_url=BASE_URL,
        dashboard_model=model,
        renowned_scholar_model=model,
        author_verify_model=model,
        parallel_author_search=2,
        test_mode=False,
        debug_mode=False,
    )
    if scraper_key:
        updates["scraper_api_keys"] = [scraper_key]
    if s2_key:
        updates["s2_api_key"] = s2_key
    if openalex_key:
        updates["openalex_api_key"] = openalex_key
    manager.update(**updates)
    os.chmod(manager.config_path, 0o600)
    print(json.dumps({
        "configured": True,
        "config_path": str(manager.config_path),
        "base_url": BASE_URL,
        "model": model,
        "test_mode": False,
        "scraperapi_configured": bool(manager.get().scraper_api_keys),
        "s2_configured": bool(manager.get().s2_api_key),
        "openalex_configured": bool(manager.get().openalex_api_key),
    }))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-file", type=Path, default=ROOT / "api")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--check-web", action="store_true")
    parser.add_argument("--check-scraper", action="store_true")
    parser.add_argument("--configure", action="store_true")
    args = parser.parse_args()
    credentials = read_credentials(args.api_file)
    key = credentials["deepseek"]
    scraper_key = credentials.get("scraper")
    os.chmod(args.api_file, 0o600)
    if args.check or args.check_web:
        if not check_api(key, args.model, args.check_web):
            raise SystemExit(1)
    if args.check_scraper:
        if not scraper_key:
            raise SystemExit("The API file is missing a ScraperAPI credential.")
        if not check_scraper(scraper_key):
            raise SystemExit(1)
    if args.configure:
        configure(key, args.model, scraper_key, s2_key=credentials.get("s2"),
                  openalex_key=credentials.get("openalex"))
    if not (args.check or args.check_web or args.check_scraper or args.configure):
        parser.error("Choose --check, --check-web, --check-scraper, or --configure.")


if __name__ == "__main__":
    main()
