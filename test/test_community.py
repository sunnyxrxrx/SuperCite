import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from citationclaw.core.community_links import discover, repository, text_repositories
from citationclaw.core.community_report import generate
from citationclaw.core.document_schema import SourceCandidate
from citationclaw.core.github_metrics import lookup
from citationclaw.core.html_fulltext import HTMLFullTextParser
from citationclaw.core.shared_cache import SharedCache
from citationclaw.core.tei_fulltext import TEIFullTextParser
from scripts.run_community import main

FIX = Path(__file__).parent / "fixtures"
EXAMPLES = FIX.parents[1] / "examples/community"
URL = "https://github.com/Example/Tool"
RESPONSE = dict(full_name="Example/Tool", private=False, stargazers_count=27, watchers_count=27,
                subscribers_count=4, forks_count=9, open_issues_count=0, license=None)


def doc(paper="p1"):
    return dict(identity_status="matched", parse_status="partial", canonical_paper_id=paper,
                paragraphs=[dict(text=f"10{URL}.git/tree/main?token=secret and github.com/example/tool.",
                                 paragraph_id="p1")], title="<script>alert(1)</script>")


def response(status=200, data=RESPONSE, **headers):
    r = Mock(status_code=status, headers=headers)
    r.json.return_value = data
    return r


@pytest.mark.parametrize("url", ["https://evilgithub.com/a/b", "https://github.com.evil/a/b",
    "https://github.com@evil.org/a/b", "https://github.com/settings/security",
    "https://github.com/a/..", "https://github.com/a/b%2fother", "https://github.com/orgs/a"])
def test_invalid(url):
    assert repository(url) is None
    assert not list(text_repositories(url))


@pytest.mark.parametrize("kind", ["html", "tei_xml"])
def test_anchor_and_locator(kind):
    c = SourceCandidate("s", "p", "v", "fixture", "https://example.org/paper", kind)
    if kind == "html":
        raw = (FIX/"stage2_article.html").read_text(encoding="utf8").replace(
            "</h1>", f'<span class="ltx_note"><a href="{URL}?token=secret">code</a></span></h1>')
        parser = HTMLFullTextParser()
    else:
        raw = (FIX/"stage2_article.tei.xml").read_text(encoding="utf8").replace(
            "<body>", f'<body><ref target="{URL}">code</ref>')
        parser = TEIFullTextParser()
    parsed = parser.parse(raw.encode(), c)
    link, = parsed.parser_metadata["github_links"]
    assert link["url"] == URL and link["source_locator"]["kind"] == kind


def test_attribution_and_cache(tmp_path):
    rows, skipped = discover([doc(), doc("p2"), dict(doc("p3"), identity_status="uncertain")])
    assert len(rows) == 2 and skipped == 1 and "secret" not in str(rows)
    assert all(r["relation"] == "mentioned" for r in rows)
    session = Mock()
    session.get.return_value = response()
    clock = [100]
    cache = SharedCache(tmp_path, clock=lambda: clock[0])
    assert lookup(rows, cache, live=True, session=session)["http_requests"] == 1
    assert session.get.call_args.kwargs["allow_redirects"] is False
    assert rows[0]["github"]["watchers"] == 4
    assert rows[0]["github"]["open_issues_and_prs"] == 0
    assert lookup(rows, cache, session=session)["cache_hits"] == 1
    clock[0] += 86401
    lookup(rows, cache, session=session)
    assert rows[0]["github"]["status"] == "offline" and session.get.call_count == 1


@pytest.mark.parametrize("reply,expected", [
    (response(404), "not_found_or_private"), (response(301), "moved"),
    (response(403), "forbidden"), (requests.Timeout(), "timeout"),
    (response(data=dict(RESPONSE, private=True)), "repository_mismatch"),
    (response(data=dict(RESPONSE, full_name="Other/Tool")), "repository_mismatch"),
    (response(data=dict(RESPONSE, stargazers_count=-1)), "invalid_response")])
def test_failures_never_zero_or_cache_success(tmp_path, reply, expected):
    rows, _ = discover([doc()])
    session = Mock()
    session.get.side_effect = [reply, response()]
    cache = SharedCache(tmp_path)
    lookup(rows, cache, live=True, session=session)
    assert rows[0]["github"]["status"] == expected and "stars" not in rows[0]["github"]
    assert lookup(rows, cache, live=True, session=session)["measured"] == 1


def test_rate_limit_and_budget(tmp_path):
    rows = [dict(repository="one/a"), dict(repository="two/b")]
    session = Mock()
    session.get.return_value = response(429, **{"Retry-After": "10"})
    cache = SharedCache(tmp_path)
    assert lookup(rows, cache, live=True, session=session, budget=0)["http_requests"] == 0
    assert lookup(rows, cache, live=True, session=session)["http_requests"] == 1
    assert lookup(rows, cache, live=True, session=session)["http_requests"] == 0
    assert all(r["github"]["status"] == "rate_limited" for r in rows)


def test_cli_snapshot(tmp_path):
    output = tmp_path/"out"
    assert main(["--projects", str(EXAMPLES/"f5_projects.json"), "--snapshot", str(EXAMPLES/"f5_snapshot.json"),
                 "--output-dir", str(output)]) == 0
    data = json.loads((output/"repositories.jsonl").read_text("utf8"))
    assert data["relation"] == "curated_project" and data["github"]["origin"] == "snapshot"
    assert "15,757" in (output/"community.html").read_text("utf8")


def test_report_escapes_paper(tmp_path):
    generate([doc()], [], tmp_path/"report", SharedCache(tmp_path/"cache"))
    assert "<script>" not in (tmp_path/"report/community.html").read_text("utf8")


def test_same_paper_curated_and_observed_keep_both_proofs():
    project = dict(paper_id="p1", title="Example Tool", repository_url=URL,
                   evidence_url=URL, basis="Manually checked")
    rows, _ = discover([doc(), doc()], [project])
    assert len(rows) == 1 and rows[0]["relation"] == "curated_project"
    assert [e["kind"] for e in rows[0]["evidence"]] == ["curated", "text"]


def test_batch_round_trip(tmp_path):
    folder = tmp_path/"batch/W000/result"
    folder.mkdir(parents=True)
    (folder/"unified_documents.jsonl").write_text(json.dumps(dict(doc(), title="")), encoding="utf8")
    (folder/"input_records.jsonl").write_text(json.dumps(dict(canonical_citing_paper_id="p1",
                                               Paper_Title="Example title")), encoding="utf8")
    out = tmp_path/"report"
    main(["--input", str(tmp_path/"batch"), "--output-dir", str(out), "--cache-root", str(tmp_path/"cache")])
    row = json.loads((out/"repositories.jsonl").read_text("utf8"))
    assert row["title"] == "Example title" and row["github"]["status"] == "offline"
    assert json.loads((out/"manifest.json").read_text("utf8"))["papers_with_links"] == 1


def test_stage4_community_failure_does_not_change_investigation(tmp_path):
    from scripts.run_cached_study import main as study
    target = FIX.parents[1]/"docs/upgrade_records/stage2_20261212/target_f5.json"
    args = ["--local-manifest", str(FIX/"stage2_replay.json"), "--target-metadata", str(target),
            "--cache-root", str(tmp_path/"cache"), "--agent", "--agent-decision-mode", "fixed"]
    for name, flags in [("plain", []), ("enabled", ["--community", "--community-projects", str(tmp_path/"missing.json")])]:
        assert study(args + ["--output-dir", str(tmp_path/name)] + flags) == 0
    plain, enabled = [json.loads((tmp_path/n/"run_manifest.jsonl").read_text("utf8")) for n in ("plain","enabled")]
    assert enabled["community"]["status"] == "failed"
    assert plain["result"]["status_counts"] == enabled["result"]["status_counts"]
    assert (tmp_path/"plain/citation_evidence.jsonl").read_bytes() == (tmp_path/"enabled/citation_evidence.jsonl").read_bytes()
