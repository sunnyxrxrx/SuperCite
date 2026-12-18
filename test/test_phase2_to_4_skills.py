import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from citationclaw.app.config_manager import AppConfig
from citationclaw.core.citation_identity import relation_key
from citationclaw.core.pipeline_records import read_records, write_records
from citationclaw.skills.base import SkillContext
from citationclaw.skills.phase2_metadata import MetadataCollectionSkill
from citationclaw.skills.phase2_pdf_authors import PDFAuthorsSkill
from citationclaw.skills.phase4_scholar_assess import ScholarAssessSkill


def context(**kwargs):
    return SkillContext(config=AppConfig(), log=lambda _: None, **kwargs)


def metadata():
    return {
        "s2_id": "c" * 40, "title": "Shared", "sources": ["s2"],
        "authors": [{"name": "Bob Jones", "affiliation": "Old University", "h_index": 0}],
        "year": 2023, "doi": "",
    }


def stage_record(target="a", self_cite=False):
    meta = metadata()
    paper = {
        "paper_title": "Shared", "paper_link": "https://offline.invalid/shared",
        "paper_year": 2023, "metadata": meta,
        "target_metadata": {
            "s2_id": target * 40, "title": "Target " + target,
            "year": 2020, "authors": [{"name": "Alice Smith"}],
        },
    }
    return {
        "relation_id": f"{target * 40}::{'c' * 40}",
        "paper": paper, "metadata": meta, "canonical_title": "Target " + target,
        "self_citation": {"is_self_citation": self_cite},
        "api_authors_snapshot": list(meta["authors"]),
        "pdf_path": None, "pdf_authors_snapshot": [],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["embedded", "cache", "query", "failed"])
async def test_metadata_skill_reuses_or_falls_back_without_losing_relation(
    monkeypatch, tmp_path, source,
):
    from citationclaw.skills import phase2_metadata as module

    calls = []
    closed = []
    target = stage_record()["paper"]["target_metadata"]
    paper = stage_record()["paper"]
    paper["authors_raw"] = {"author_0_Bob Jones": ""}
    if source != "embedded":
        paper["metadata"] = None
    input_file = tmp_path / "phase1.jsonl"
    input_file.write_text(json.dumps(paper))

    class Cache:
        async def get(self, **kwargs):
            calls.append("cache")
            return metadata() if source == "cache" else None

        async def update(self, *args):
            calls.append("update")

        async def flush(self):
            pass

    class Collector:
        def __init__(self, **kwargs):
            pass

        async def collect(self, title, **kwargs):
            calls.append("query")
            assert title == "Shared"
            if source == "failed":
                raise RuntimeError("injected failure")
            return metadata()

        async def close(self):
            closed.append(True)

    monkeypatch.setattr(module, "MetadataCollector", Collector)
    result = await MetadataCollectionSkill().run(
        context(), input_file=input_file, output_file=tmp_path / "metadata.jsonl",
        target_title=target["title"], target_metadata_map={target["title"]: target},
        metadata_cache=Cache(),
    )
    records = read_records(Path(result.data["output_file"]))
    assert len(records) == 1
    assert records[0]["paper"]["target_metadata"]["s2_id"] == "a" * 40
    assert records[0]["metadata"]["authors"][0]["name"] == "Bob Jones"
    assert closed == [True]
    if source == "embedded":
        assert calls == []
    elif source == "cache":
        assert calls == ["cache"]
    elif source == "query":
        assert calls == ["cache", "query", "update"]
    else:
        assert calls == ["cache", "query"]
    expected = {
        "Target_Paper_ID": target["s2_id"],
        "Citing_Paper_ID": records[0]["metadata"].get("s2_id"),
        "Paper_Link": paper["paper_link"],
    }
    assert records[0]["relation_id"] == relation_key(expected)


@pytest.mark.asyncio
async def test_metadata_snapshot_precedes_author_metric_enrichment(monkeypatch, tmp_path):
    from citationclaw.skills import phase2_metadata as module

    record = stage_record()
    record["paper"]["metadata"]["authors"][0]["openalex_id"] = "A1"
    input_file = tmp_path / "phase1.jsonl"
    input_file.write_text(json.dumps(record["paper"]))

    class Collector:
        def __init__(self, **kwargs):
            self.openalex = self

        async def get_author(self, author_id):
            return {"h_index": 25}

        async def close(self):
            pass

    monkeypatch.setattr(module, "MetadataCollector", Collector)
    result = await MetadataCollectionSkill().run(
        context(), input_file=input_file, output_file=tmp_path / "metadata.jsonl",
    )
    prepared = read_records(Path(result.data["output_file"]))[0]
    assert prepared["api_authors_snapshot"][0]["h_index"] == 0
    assert prepared["metadata"]["authors"][0]["h_index"] == 25


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["fresh", "cached", "missing", "error"])
async def test_pdf_skill_shared_document_cache_failure_and_cleanup(monkeypatch, tmp_path, mode):
    from citationclaw.skills import phase2_pdf_authors as module

    records = [stage_record("a", True), stage_record("b")]
    input_file = tmp_path / "metadata.jsonl"
    write_records(input_file, records)
    original = input_file.read_bytes()
    calls = {"download": 0, "parse": 0, "authors": 0, "closed": 0}
    pdf_authors = [{"name": "Bob Jones", "affiliation": "New University", "email": "bob@example.edu"}]

    class Downloader:
        def __init__(self, **kwargs):
            pass

        async def batch_download(self, papers, **kwargs):
            calls["download"] += len(papers)
            if mode == "error":
                raise RuntimeError("download failed")
            return [None if mode == "missing" else tmp_path / "shared.pdf"] * len(papers)

        async def close(self):
            calls["closed"] += 1

    class Parser:
        def __init__(self, **kwargs):
            pass

        def paper_key(self, paper):
            return "shared"

        def parse_pymupdf(self, *args):
            calls["parse"] += 1
            return {"first_page_blocks": [], "source": "offline"}

    class Cache:
        def has(self, key):
            return mode == "cached"

        def get_authors(self, key):
            return pdf_authors

        def store(self, *args):
            pass

        def store_authors(self, *args):
            pass

    class Extractor:
        def __init__(self, **kwargs):
            pass

        async def extract(self, *args):
            calls["authors"] += 1
            return pdf_authors

    monkeypatch.setattr(module, "PDFDownloader", Downloader)
    monkeypatch.setattr(module, "MinerUParser", Parser)
    monkeypatch.setattr(module, "PDFParseCache", Cache)
    monkeypatch.setattr(module, "PDFAuthorExtractor", Extractor)
    kwargs = {
        "input_file": input_file,
        "output_file": tmp_path / "pdf_authors.jsonl",
    }
    ctx = SkillContext(config=AppConfig(pdf_parser_backend="pymupdf"), log=lambda _: None)
    if mode == "error":
        with pytest.raises(RuntimeError, match="download failed"):
            await PDFAuthorsSkill().run(ctx, **kwargs)
    else:
        result = await PDFAuthorsSkill().run(ctx, **kwargs)
        prepared = read_records(Path(result.data["output_file"]))
        assert [r["relation_id"] for r in prepared] == [r["relation_id"] for r in records]
        assert len(prepared) == 2
        assert prepared[0]["pdf_path"] == prepared[1]["pdf_path"]
        assert prepared[0]["self_citation"]["is_self_citation"]
        if mode == "missing":
            assert all(r["pdf_path"] is None for r in prepared)
        else:
            assert all(r["metadata"]["authors"][0]["affiliation"] == "New University" for r in prepared)
            assert all(r["api_authors_snapshot"][0]["affiliation"] == "Old University" for r in prepared)
        assert calls["parse"] == (1 if mode == "fresh" else 0)
        assert calls["authors"] == (1 if mode == "fresh" else 0)
    assert calls["download"] == 1
    assert calls["closed"] == 1
    assert input_file.read_bytes() == original


@pytest.mark.asyncio
async def test_pdf_author_batch_fills_all_records_by_id(monkeypatch, tmp_path):
    from citationclaw.core import s2_client
    from citationclaw.skills import phase2_pdf_authors as module

    records = [stage_record("a", True), stage_record("b", True)]
    for record in records:
        record["metadata"]["authors"] = [
            {"s2_id": "123", "name": "Same Name", "affiliation": ""},
            {"s2_id": "456", "name": "Same Name", "affiliation": ""},
        ]
    calls = []

    class Downloader:
        def __init__(self, **kwargs):
            assert kwargs["cache_dir"] == tmp_path / "cache/pdf_cache"

        async def close(self):
            pass

    class Client:
        def __init__(self, **kwargs):
            pass

        async def get_author_batch(self, ids, fields):
            calls.append(ids)
            return [
                {"authorId": "123", "affiliations": ["University A"], "hIndex": 10},
                {"authorId": "456", "affiliations": ["University B"], "hIndex": 20},
            ]

        async def close(self):
            pass

    monkeypatch.setattr(module, "PDFDownloader", Downloader)
    monkeypatch.setattr(module, "MinerUParser", lambda **kwargs: object())
    monkeypatch.setattr(module, "PDFAuthorExtractor", lambda **kwargs: object())
    monkeypatch.setattr(s2_client, "S2Client", Client)
    input_file = tmp_path / "metadata.jsonl"
    output_file = tmp_path / "authors.jsonl"
    write_records(input_file, records)
    await PDFAuthorsSkill().run(
        context(), input_file=input_file, output_file=output_file, cache_dir=tmp_path / "cache",
    )
    assert calls == [["123", "456"]]
    for record in read_records(output_file):
        authors = record["metadata"]["authors"]
        assert [author["affiliation"] for author in authors] == ["University A", "University B"]
        assert [author["h_index"] for author in authors] == [10, 20]


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_cache", [False, True])
async def test_scholar_skill_uses_current_search_api_and_preserves_self_citation(
    monkeypatch, tmp_path, empty_cache,
):
    from citationclaw.skills import phase4_scholar_assess as module
    from citationclaw.core.scholar_search_agent import ScholarSearchAgent

    records = [stage_record("a"), stage_record("b", True)]
    input_file = tmp_path / "pdf.jsonl"
    write_records(input_file, records)
    calls = {"search": 0, "closed": 0, "postprocess": 0}

    class Agent:
        _extract_name_keys = staticmethod(ScholarSearchAgent._extract_name_keys)

        def __init__(self, api_key, base_url, model, log_callback):
            pass

        async def search_paper_authors(self, paper_title, authors):
            calls["search"] += 1
            assert paper_title == "Shared"
            return [SimpleNamespace(
                name="Bob Jones", tier="Fellow", honors="IEEE Fellow",
                affiliation="Old University", country="Japan", position="Professor",
            )]

        async def close(self):
            calls["closed"] += 1

    class Cache:
        def stats(self):
            return {"total_entries": int(empty_cache), "hits": 0, "misses": 0}

        def get(self, title):
            return [] if empty_cache else None

        async def update(self, title, result):
            pass

        async def flush(self):
            pass

    class Postprocessor:
        def __init__(self, log):
            pass

        async def enrich_unknown_affiliations(self, *args):
            calls["postprocess"] += 1

        async def validate_and_fix_records(self, *args):
            calls["postprocess"] += 1
            return 0

    monkeypatch.setattr(module, "ScholarSearchAgent", Agent)
    monkeypatch.setattr(module, "AuthorRecordPostprocessor", Postprocessor)
    monkeypatch.setattr(module, "ScholarPreFilter",
                        lambda: SimpleNamespace(filter_candidates=lambda authors: (authors, [])))
    result = await ScholarAssessSkill().run(
        context(), input_file=input_file, output_file=tmp_path / "merged.jsonl",
        scholar_cache=Cache(),
    )
    exported = [
        next(iter(json.loads(line).values()))
        for line in Path(result.data["output_file"]).read_text().splitlines()
    ]
    assert len(exported) == 2
    assert result.data["relation_ids"] == [r["relation_id"] for r in records]
    assert exported[1]["Is_Self_Citation"]
    assert exported[1]["Formated Renowned Scholar"] == []
    assert bool(exported[0]["Formated Renowned Scholar"]) is not empty_cache
    assert calls == {"search": int(not empty_cache), "closed": 1, "postprocess": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("skill", [MetadataCollectionSkill, PDFAuthorsSkill, ScholarAssessSkill])
async def test_cancelled_stage_does_not_construct_clients(monkeypatch, tmp_path, skill):
    from citationclaw.skills import phase2_metadata, phase2_pdf_authors, phase4_scholar_assess

    def forbidden(*args, **kwargs):
        raise AssertionError("Cancelled stage must not construct a client")

    monkeypatch.setattr(phase2_metadata, "MetadataCollector", forbidden)
    monkeypatch.setattr(phase2_pdf_authors, "PDFDownloader", forbidden)
    monkeypatch.setattr(phase4_scholar_assess, "ScholarSearchAgent", forbidden)
    input_file = tmp_path / "input.jsonl"
    write_records(input_file, [stage_record()])
    result = await skill().run(
        context(cancel_check=lambda: True),
        input_file=input_file, output_file=tmp_path / "cancelled.jsonl",
    )
    assert result.data["cancelled"]
    assert Path(result.data["output_file"]).exists()


def test_duplicate_intermediate_relations_are_rejected(tmp_path):
    path = tmp_path / "duplicate.jsonl"
    write_records(path, [stage_record(), stage_record()])
    with pytest.raises(ValueError, match="Duplicate"):
        read_records(path)


@pytest.mark.parametrize("name, expected", [
    ("read_citation_batch", ["phase2_metadata", "phase2_pdf_authors", "phase3_citation_extract"]),
    ("_run_phases_2_to_4", ["phase4_scholar_assess", "phase4_export"]),
])
def test_task_executor_phases_2_to_4_only_orchestrates_skills(name, expected):
    path = Path(__file__).resolve().parents[1] / "citationclaw/app/task_executor.py"
    tree = ast.parse(path.read_text())
    method = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name
    )
    stages = [
        node.args[0].value for node in sorted(ast.walk(method), key=lambda n: getattr(n, "lineno", 0))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_run_skill"
    ]
    assert stages == expected
    assert not any(
        isinstance(node, ast.Name) and node.id in (
            "MetadataCollector", "PDFDownloader", "ScholarSearchAgent", "MinerUParser",
        )
        for node in ast.walk(method)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("skill", [MetadataCollectionSkill, PDFAuthorsSkill, ScholarAssessSkill])
async def test_empty_stage_produces_valid_empty_output(tmp_path, skill):
    input_file = tmp_path / "empty.jsonl"
    input_file.write_text("")
    result = await skill().run(
        context(), input_file=input_file, output_file=tmp_path / "output.jsonl",
    )
    assert result.data["total"] == 0
    assert result.data["relation_ids"] == []
    assert Path(result.data["output_file"]).read_text() == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [True, False])
async def test_orchestrator_stops_on_cancel_or_relation_order_change(
    monkeypatch, tmp_path, cancelled,
):
    from citationclaw.app.task_executor import TaskExecutor
    from citationclaw.app.log_manager import LogManager

    executor = TaskExecutor(LogManager(), SimpleNamespace())
    calls = []

    async def skill(name, config, **kwargs):
        calls.append(name)
        return {
            "output_file": str(tmp_path / name),
            "total": 1, "cancelled": cancelled,
            "relation_ids": ["wrong" if name == "phase4_scholar_assess" else "correct"],
            "pdf_paths": [None],
        }

    monkeypatch.setattr(executor, "_run_skill", skill)
    kwargs = dict(citing_files=[], result_dir=tmp_path, output_prefix="test", config=AppConfig())
    if cancelled:
        assert await executor._run_phases_2_to_4(**kwargs) is None
        assert calls == ["phase2_metadata"]
    else:
        with pytest.raises(ValueError, match="relation order"):
            await executor._run_phases_2_to_4(**kwargs)
        assert calls == ["phase2_metadata", "phase2_pdf_authors", "phase3_citation_extract", "phase4_scholar_assess"]


@pytest.mark.asyncio
async def test_country_postprocessing_retains_other_fields(tmp_path):
    from citationclaw.core.author_record_postprocess import AuthorRecordPostprocessor

    path = tmp_path / "records.jsonl"
    path.write_text(json.dumps({"1": {
        "Citation_Relation_ID": "a::c",
        "First_Author_Country": "US",
        "First_Author_Institution": "Example University",
    }}) + "\n")
    result = await AuthorRecordPostprocessor(lambda _: None).validate_and_fix_records(path, AppConfig())
    assert result == 1
    record = json.loads(path.read_text())["1"]
    assert record["First_Author_Country"] == "美国"
    assert record["Citation_Relation_ID"] == "a::c"
