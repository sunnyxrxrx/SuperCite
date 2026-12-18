import json
import csv
from unittest.mock import Mock


from citationclaw.core.ecosystem_activity import BASE, hub, Reader
from citationclaw.core.yu_insights import analyze
from citationclaw.core.space_usage import inspect_code, python_paths
from citationclaw.core.github_metrics import lookup
from citationclaw.core.shared_cache import SharedCache
from citationclaw.core.community_verification import title_search_url, acronym_matches
from scripts.yu_ecosystem import survey, rebuild
from test_ecosystem_activity import Replies, Response


def test_arithmetic():
    def item(model, n, tags):
        return dict(model=model, base=BASE, relation="finetune", languages=tags, downloads_30d=n)

    a = analyze(
        dict(
            derivatives=[
                item("a/X", 3, ["en", "EN", "fr"]),
                item("a/x", 999, ["zh"]),
                item("a/Y", 0, []),
                item("b/m", None, "fr"),
                item("b/n", 2, ["it"]),
                item("x/z", False, []),
            ]
        )
    )
    assert (a["n"], a["zero"], a["missing"], a["total"], a["multilingual"]) == (5, 1, 2, 5, 1)
    assert a["languages"][0]["tag"] == "fr" and a["languages"][0]["n"] == 2
    assert a["rows"][0]["model"] == "a/X" and a["rows"][-1]["rank"] is None
    assert analyze({})["total"] is None
    assert analyze(dict(derivatives=[item("a/a", 0, [])]))["top_share"] is None


def test_global_model_and_alias():
    code = (
        "import f5_tts.api as api\nm=api.F5TTS()\ndef run(text):\n    voice=m\n    return voice.infer(text)"
    )
    assert inspect_code(code)["lines"] == [1, 2, 5]
    assert inspect_code(code.replace("run(text)", "run(text,m)"))["status"] == "import_only"
    assert inspect_code(code.replace("voice=m", "m=other()\n    voice=m"))["status"] == "import_only"
    assert inspect_code("from f5_tts.api import F5TTS\nF5TTS().infer()")["lines"] == [1, 2, 2]
    assert inspect_code("import f5_tts.api as f\nf=other\nf.F5TTS().infer()")["status"] == "import_only"
    assert inspect_code("def :")["status"] == "parse_error"


def test_space_fallback():
    info = dict(
        id="lab/f5",
        sha="f" * 40,
        siblings=[{"rfilename": x} for x in ["app.py", "src/inference.py", "../secret.py", "../../f5.py"]],
    )
    assert python_paths(info) == ["app.py", "src/inference.py"]
    responses = Replies(
        Response(dict(id=BASE, spaces=["lab/f5"], downloads=4)),
        *[Response([]) for i in range(4)],
        Response(info),
        Response("print(1)"),
        Response("from f5_tts.api import F5TTS\nm=F5TTS()\ndef run():\n return m.infer()"),
    )
    reader = Reader(responses, 8)
    result = hub(reader, space_limit=12)
    assert result["spaces_checked"] == 1 and result["files_read"] == 2
    assert result["usage"][0]["url"].endswith("src/inference.py#L4") and reader.calls == 8


def test_title_recovery_and_ambiguity(tmp_path):
    paper = {
        "canonical_paper_id": "doi:10.1234/demo",
        "title": "SampleNet: Speech generation using a novel method",
    }
    assert not title_search_url(dict(paper, identity_status="ambiguous"))
    assert acronym_matches("Multilingual Brain Surgeon: A paper", "org/MBS")

    def reply(body):
        r = Mock(status_code=200, headers={})
        r.json.return_value = body
        return r

    s = Mock()
    s.get.side_effect = [
        reply(dict(items=[])),
        reply(dict(items=[dict(full_name="org/SampleNet", private=False, fork=False)])),
        Mock(status_code=404, headers={}),
    ]
    rows = []
    stats = lookup(rows, SharedCache(tmp_path), session=s, papers=[paper], budget=5, live=True)
    assert stats["project_searches"][0]["strategy"] == "title"
    assert rows[0]["relation"] == "candidate" and rows[0]["repository"] == "org/SampleNet"
    assert stats["http_requests"] == 3


def test_replay_no_http(tmp_path, monkeypatch):
    def fail(*a, **kw):
        raise AssertionError("No network calls in replay")

    monkeypatch.setattr("requests.Session.get", fail)
    src = tmp_path / "offline"
    survey(src)
    d = json.loads((src / "ecosystem.json").read_text(encoding="utf8"))
    d["activity"]["hub"] = dict(
        derivatives=[
            dict(model="test/model", base=BASE, languages=["en"], downloads_30d=20, relation="adapter")
        ]
    )
    (src / "ecosystem.json").write_text(json.dumps(d), encoding="utf8")
    before = (src / "ecosystem.json").read_bytes()
    folder = tmp_path / "report"
    assert rebuild(src, folder)["derivative_models"] == 1
    assert (src / "ecosystem.json").read_bytes() == before
    assert "test/model" in (folder / "index.html").read_text(encoding="utf8")
    with (folder / "derivatives.csv").open(encoding="utf-8-sig") as f:
        assert list(csv.DictReader(f))[0]["downloads_30d"] == "20"
