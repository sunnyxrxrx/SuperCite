import json
from datetime import date
from urllib.parse import unquote_plus

import pytest
import requests

from citationclaw.core.ecosystem_activity import (
    BASE,
    Reader,
    activity,
    derivatives,
    history,
    hub,
    inference_lines,
    reviewed,
)
from citationclaw.core.shared_cache import SharedCache
from citationclaw.core.yu_discovery import AUTHOR, prepare
from scripts.yu_ecosystem import EXAMPLES, survey


class Response:
    def __init__(self, obj, status=200):
        self.status_code = status
        self.headers = {}
        self.data = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, _):
        yield self.data


class Replies:
    def __init__(self, *responses):
        self.responses = iter(responses)

    def get(self, url, **kwargs):
        assert not kwargs["allow_redirects"]
        return next(self.responses)


def test_year_and_issue_filters():
    weeks = [{"week": i * 604800, "total": 2} for i in range(52)]
    replies = Replies(
        Response(weeks),
        Response([{"id": i} for i in range(1, 101)]),
        Response([{"id": 100}, {"id": 101}]),
        Response(dict(total_count=0, incomplete_results=False)),
        Response(dict(total_count=9, incomplete_results=True)),
    )
    reader = Reader(replies, 5)
    result = activity(reader, BASE, date(2026, 12, 17))
    assert result["commits_52w"] == 104
    assert result["contributors"] == 101 and not result["lower_bound"]
    assert result["created_30d"] == 0 and result["closed_30d"] is None
    assert "is:issue created:2026-11-18..2026-12-17" in unquote_plus(reader.log[-2]["url"])
    assert reader.log[-1]["status"] == "incomplete_search"


def test_pending_and_budget_are_missing():
    reader = Reader(Replies(Response({}, 202), Response([dict(id=i + 1) for i in range(100)])), 2)
    result = activity(reader, BASE, date.today())
    assert result["lower_bound"] and result["contributors"] == 100
    assert result["commits_52w"] is result["created_30d"] is None
    assert reader.calls == 2 and reader.log[0]["status"] == "pending"
    assert reader.log[-1]["status"] == "budget_exhausted"


def test_network_backoff_and_host_boundary():
    reader = Reader(Replies(Response({}, 429), Response({}, 302)), 4)
    assert not reader.get("https://api.github.com/a")
    assert not reader.get("https://api.github.com/b")
    assert not reader.get("https://huggingface.co/api/models")
    assert reader.calls == 2 and reader.log[1]["status"] == "blocked"
    with pytest.raises(ValueError):
        reader.get("https://huggingface.co.example.invalid/abc")


def test_reuse_detection():
    code = "from f5_tts.api import F5TTS as T\nx=T()\nresult=x.infer(text)"
    assert inference_lines(code) == [1, 2, 3]
    assert not inference_lines(code.replace("x=T()", "x=T()\nx=other()"))
    assert not inference_lines(code.replace("from f5_tts", "from another"))
    assert not inference_lines(code.replace("x.infer", "y.infer"))
    assert not inference_lines("F5TTS().infer(")


def test_hub_rejects_name_and_different_base():
    data = [
        dict(id="user/F5-TTS"),
        dict(
            id="user/other", tags=["base_model:finetune:" + BASE], cardData={"base_model": "unrelated/model"}
        ),
        dict(id="user/../other", cardData={"base_model": BASE}),
        dict(id="user/actual", cardData={"base_model": [BASE], "language": ["fr", "fr"]}, downloads=0),
        dict(id="user/actual", cardData={"base_model": BASE}),
        dict(id="user/quant", tags=["base_model:quantized:" + BASE]),
    ]
    items = list(derivatives(data))
    assert [v["model"] for v in items] == ["user/actual", "user/quant"]
    assert items[0]["languages"] == ["fr"] and items[0]["downloads_30d"] == 0
    assert items[1]["relation"] == "quantized"


def test_hub_pin_and_limit():
    model = dict(id=BASE, downloads=49, spaces=["a/b", "a/b", "../bad"])
    item = dict(id="student/f", cardData=dict(base_model=BASE, language="de"))
    reader = Reader(
        Replies(
            Response(model),
            *[Response([item]) for _ in range(4)],
            Response(dict(id="a/b", sha="a" * 40)),
            Response("from f5_tts.api import F5TTS\nm=F5TTS()\nm.infer()"),
        ),
        7,
    )
    data = hub(reader)
    assert data["downloads_30d"] == 49 and data["languages"] == ["de"]
    assert data["spaces_checked"] == 1 and data["usage"][0]["url"].endswith("a" * 40 + "/app.py#L3")
    assert len(data["derivatives"]) == 1


def test_history_keeps_real_days_only(tmp_path):
    cache = SharedCache(tmp_path)
    g = dict(
        status="ok",
        github_id=1,
        observed_at="2026-12-01",
        stars=10,
        forks=1,
        api_url="https://api.github.com/repos/a/b",
        origin="live",
    )
    project = dict(github=g)
    history(project, cache)
    history(project, cache)
    g.update(observed_at="2026-12-05", stars=7)
    assert [r["stars"] for r in history(project, cache)] == [10, 7]


def test_reviewed_commit_dates():
    data = json.loads((EXAMPLES / "f5_activity.json").read_text(encoding="utf8"))
    sample = reviewed(data)["commits"]
    assert sample["total"] == sum(sample["months"].values()) == 74
    assert len(sample["months"]) == 13 and sample["months"]["2026-06"] == 0
    sample["entries"].append(sample["entries"][0])
    with pytest.raises(ValueError):
        reviewed(data)


def test_openalex_attribution(monkeypatch):
    async def works(limit):
        return [
            dict(title="First", authors=[{"openalex_id": AUTHOR}], doi="10.1234/sample"),
            dict(title="Other Kai Yu", authors=[{"openalex_id": "A99"}], doi="10.1234/other"),
        ]

    monkeypatch.setattr("citationclaw.core.yu_discovery.from_author", works)
    papers, docs, report = prepare([], None, author_id=AUTHOR)
    assert report["selected"] == 1 and papers[0]["canonical_paper_id"] == "doi:10.1234/sample"
    assert not docs and report["skipped"] == 1


def test_find_non_curated_project_from_selection(tmp_path):
    paper = dict(
        title="NewThing: A speech project",
        doi="10.1234/test",
        authors=[{"openalex_id": AUTHOR}],
        abstract="Available at https://github.com/lab/NewThing.",
    )
    (tmp_path / "selected_publications.json").write_text(
        json.dumps(dict(selected_publications=[paper, paper]))
    )
    snapshot = json.loads((EXAMPLES / "f5_snapshot.json").read_text())
    item = snapshot[0]
    item["repository"].update(full_name="lab/NewThing", id=102, description=paper["title"])
    item["readme_excerpt"] = paper["title"] + " doi:10.1234/test"
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(snapshot))
    summary = survey(tmp_path / "out", source=tmp_path, snapshot=path)
    assert summary["selected_papers"] == 1 and summary["confirmed_pairs"] == 1
    data = json.loads((tmp_path / "out/ecosystem.json").read_text(encoding="utf8"))
    found = data["discovery"]["matches"][0]
    assert found["verification"]["status"] == "cross_linked" and found["repository"] == "lab/NewThing"
    assert summary["curated_repositories"] == 3 and summary["other_mentioned_repositories"] == 0


def test_live_failures_still_export(monkeypatch, tmp_path):
    def proxy_error(*args, **kwargs):
        raise requests.exceptions.ProxyError("hidden private host")

    monkeypatch.setattr(requests.Session, "get", proxy_error)
    summary = survey(tmp_path / "out", activity_budget=9)
    assert summary["activity_requests"] == 2 and summary["activity_status"] == "partial"
    html = (tmp_path / "out/index.html").read_text(encoding="utf8")
    assert "ProxyError" in html and "hidden private host" not in html and "缺测" in html


def test_based_on_official_is_not_a_claim():
    from citationclaw.core.community_verification import assess

    title = "Speech Example: A Study of Voice"
    row = dict(
        title=title,
        repository="other/SpeechExample",
        evidence=[],
        repository_url="https://github.com/other/SpeechExample",
        github=dict(status="ok", fork=False, description=f'Based on Official code of "{title}"'),
    )
    result = assess(
        row, {"arxiv": "2410.06885"}, dict(status="ok", text=f"Official code for {title} arXiv:2410.06885")
    )
    assert result["status"] == "review" and not result["official_claim"]
    assert result["identifier_match"] and result["derivative_excerpt"]


def test_space_entry_reads_manifest_paths_only():
    from citationclaw.core.ecosystem_activity import space_entry

    assert space_entry({"cardData": {"app_file": "src/demo.py"}}) == "src/demo.py"
    assert (
        space_entry({"siblings": [{"rfilename": "Dockerfile"}, {"rfilename": "tts/gradio_api.py"}]})
        == "tts/gradio_api.py"
    )
    assert (
        space_entry({"cardData": {"app_file": "../bad.py"}, "siblings": [{"rfilename": "../bad.py"}]}) is None
    )


def test_pending_rechecked_after_other_calls(tmp_path, monkeypatch):
    from citationclaw.core.ecosystem_activity import collect_activity

    monkeypatch.setattr("citationclaw.core.ecosystem_activity.time.sleep", lambda _: None)
    issues = Response(dict(total_count=0, incomplete_results=False))
    weeks = Response([dict(week=i * 604800, total=0) for i in range(52)])
    responses = Replies(Response({}, 202), Response([{"id": 1}]), issues, issues, weeks)
    result = collect_activity(
        [dict(repository="lab/other", github={})], 5, SharedCache(tmp_path), session=responses
    )
    assert result["requests"] == 5 and result["github"][0]["commits_52w"] == 0
    assert result["log"][0]["status"] == "pending"
    assert result["log"][0]["resolved_by"] == result["log"][-1]["observed_at"]
