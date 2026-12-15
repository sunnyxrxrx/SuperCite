"""Per-work and per-topic citation findings, coverage, and linked evidence."""

import json
import re
from collections import Counter, defaultdict
from html import escape

from citationclaw.config.prompt_loader import PromptLoader
from citationclaw.core.citation_identity import document_key, index_work_id, relation_key
from citationclaw.core.evidence_audit import enrich_evidence, EVIDENCE_FIELDS


# Only used when the classification call fails or is disabled.
_TITLE_RULES = {
    "tts": ("语音合成（TTS）", r"text[\s-]+to[\s-]+speech|\btts\b|speech synthesis|voice cloning|voice conversion|prosody modelling|prosody modeling"),
    "tse": ("目标说话人提取（TSE）", r"target[\s-]+(?:speaker|speech) extraction"),
    "enhancement": ("语音增强与分离", r"speech enhancement|speech separation|audio denoising|sound event enhancement"),
    "asr": ("语音识别（ASR）", r"automatic speech recognition|\basr\b|speech recognition|telephone speech transcription"),
    "representation": ("语音表征与离散单元", r"speech (?:discrete )?tokens|speech tokeniz|speech representation|speech codec"),
    "vad": ("语音活动检测与说话人日志（VAD / Diarization）", r"voice activity detection|speaker diarization|speaker segmentation|\bvad\b"),
    "speaker": ("说话人识别", r"speaker verification|speaker recognition|speaker identification"),
    "audio_language": ("音频理解与音频文本对齐", r"audio caption|audio[\s-]text retrieval|text[\s-]to[\s-]audio grounding|sound event detection"),
    "audio_generation": ("音频生成", r"sound generation|audio generation|audio synthesis"),
    "multimodal": ("音视频与多模态", r"talking (?:face|head)|audio[\s-]visual|multi[\s-]modal"),
    "health": ("语音情感与健康分析", r"depression detection|emotion recognition|mental health"),
    "nlp": ("自然语言处理", r"machine translation|question answering|text summarization"),
    "other": ("其他或主题未确定", r"(?!)"),
}
_FALLBACK_ORDER = (
    "tse", "vad", "representation", "asr", "enhancement", "speaker", "health",
    "multimodal", "tts", "audio_language", "audio_generation", "nlp",
)


def _text(value):
    text = str(value).strip() if value is not None else ""
    return "" if text.lower() in ("nan", "none", "null") else text


def _collection_state(collection):
    if not collection:
        return "unknown"
    if collection.get("error") or collection.get("cancelled"):
        return "partial" if collection.get("collected") else "failed"
    if collection.get("collected") == 0:
        return "empty"
    return "complete" if collection.get("complete") else "sampled"


def _known_count(value):
    return value if type(value) is int and value >= 0 else None


def _findings(work, ask_json):
    by_purpose = defaultdict(list)
    for item in work["evidence"]:
        if item.get("include_in_positive_findings"):
            by_purpose[item["purpose"]].append(item)
    # Sample within each purpose, prioritizing distinct citing relationships.
    sample = []
    for items in by_purpose.values():
        first_by_relation = {}
        for item in items:
            first_by_relation.setdefault(item["relation_id"], item)
        ordered = list(first_by_relation.values())
        first_ids = {item["evidence_id"] for item in ordered}
        ordered += [item for item in items if item["evidence_id"] not in first_ids]
        sample.extend(ordered[:4])
    if not sample:
        return [], "no_evidence"

    findings = {}
    if ask_json is not None:
        prompt = PromptLoader().render(
            "work_citation_summary", title=work["title"],
            citation_index=_index_label(work),
            indexed_citation_count=_indexed_count(work) if _indexed_count(work) is not None else "未知",
            relation_count=work["relation_count"], evidence_json=json.dumps([
                {key: item[key] for key in (
                    "evidence_id", "citing_title", "summary", "sentence", *EVIDENCE_FIELDS,
                )} for item in sample
            ], ensure_ascii=False),
        )
        data = ask_json(prompt)
        supplied = {item["evidence_id"]: item for item in sample}
        if isinstance(data, dict) and isinstance(data.get("findings"), list):
            for item in data["findings"]:
                if not isinstance(item, dict):
                    continue
                purpose, text, ids = item.get("purpose"), item.get("text"), item.get("evidence_ids")
                if (
                    isinstance(purpose, str) and purpose in by_purpose and purpose not in findings
                    and isinstance(text, str) and text.strip()
                    and isinstance(ids, list) and ids
                    and all(isinstance(key, str) and key in supplied and supplied[key]["purpose"] == purpose
                            for key in ids)
                ):
                    findings[purpose] = {
                        "purpose": purpose, "text": text.strip(), "evidence_ids": list(dict.fromkeys(ids)),
                        "source": "synthesis",
                    }
    result = []
    for purpose, items in by_purpose.items():
        if purpose in findings:
            result.append(findings[purpose])
        else:
            item = items[0]
            result.append({
                "purpose": purpose, "text": item["summary"],
                "evidence_ids": [item["evidence_id"]], "source": "reviewed_summary",
            })
    status = "synthesized" if len(findings) == len(result) else ("partial" if findings else "reviewed_summaries")
    return result, status


def _indexed_count(work):
    return work.get("indexed_citation_count", work.get("s2_citation_count"))


def _index_label(work):
    return "OpenAlex" if work.get("citation_index") == "openalex" else "S2"


def build_work_analyses(rows, citing_pairs, targets=(), collections=(), ask_json=None):
    works = {}
    id_by_title = defaultdict(set)
    collection_metadata = [collection.get("target_metadata") or {} for collection in collections]
    for title, target_id in [
        *((target.get("title"), index_work_id(target)) for target in (*targets, *collection_metadata)),
        *((row.get("Citing_Paper"), row.get("Target_Paper_ID")) for row in rows),
    ]:
        if _text(title) and _text(target_id):
            id_by_title[_text(title).casefold()].add(_text(target_id))

    def work_key(title, target_id):
        if target_id:
            return ("id", target_id)
        title_key = title.casefold()
        ids = id_by_title[title_key]
        if len(ids) == 1:
            return ("id", next(iter(ids)))
        return ("title", title_key) if not ids else None

    def add(title, target_id="", metadata=None):
        key = work_key(title, target_id)
        if key is None:
            return None
        if key not in works:
            metadata = metadata or {}
            count = _known_count(metadata.get("cited_by_count"))
            citation_index = "openalex" if target_id.startswith("openalex:") else "semantic_scholar"
            works[key] = {
                "anchor": f"work-{len(works) + 1}", "target_id": key[1] if key[0] == "id" else "", "title": title,
                "year": metadata.get("year"), "selection_reason": _text(metadata.get("selection_reason")),
                "abstract": _text(metadata.get("abstract")),
                "citation_index": citation_index,
                "indexed_citation_count": count,
                "indexed_citation_count_source": "target_metadata" if count is not None else None,
                "relation_count": 0, "citing_paper_count": 0, "pdf_relation_count": 0,
                "reviewed_relation_count": 0, "reviewed_paragraph_count": 0,
                "collection_state": "unknown", "relation_statuses": {}, "evidence": [],
            }
            if citation_index == "semantic_scholar":
                works[key].update(s2_citation_count=count, s2_citation_count_source=works[key]["indexed_citation_count_source"])
        return works[key]

    # Seed with the requested works, including those with no citation rows.
    for target in targets:
        title, target_id = _text(target.get("title")), index_work_id(target)
        if title:
            add(title, target_id, target)

    for collection, metadata in zip(collections, collection_metadata):
        title = _text(metadata.get("title"))
        target_id = index_work_id(metadata) or _text(collection.get("target_id"))
        work = works.get(("id", target_id)) if target_id else None
        if work is None and title:
            work = add(title, target_id, metadata)
        if work is not None:
            work["collection_state"] = _collection_state(collection)
            count = _known_count(collection.get("indexed_citation_count"))
            if count is not None:
                work.update(indexed_citation_count=count, indexed_citation_count_source="citation_index")
                if work["citation_index"] == "semantic_scholar":
                    work.update(s2_citation_count=count, s2_citation_count_source="citation_index")

    relations = {}
    papers = defaultdict(set)
    for row in rows:
        title = _text(row.get("Citing_Paper"))
        if not title or not document_key(row):
            continue
        work = add(title, _text(row.get("Target_Paper_ID")))
        if not work:
            continue
        relation = relation_key(row)
        bucket = (work["anchor"], relation)
        if bucket in relations:
            continue
        relations[bucket] = work
        papers[work["anchor"]].add(document_key(row))
        work["relation_count"] += 1
        pdf = _text(row.get("PDF_Download")).lower() in ("true", "1", "1.0")
        work["pdf_relation_count"] += pdf
        state = _text(row.get("citing_desc_source")) or "unknown"
        work["relation_statuses"][state] = work["relation_statuses"].get(state, 0) + 1

    evidence_seen = set()
    reviewed_relations = defaultdict(set)
    for pair in citing_pairs:
        paragraph_id = pair.get("paragraph_id")
        if not paragraph_id:
            continue  # Legacy, unreviewed descriptions are not synthesis evidence.
        title = _text(pair.get("citing_paper"))
        target_id = _text(pair.get("target_id"))
        work = works.get(work_key(title, target_id))
        relation = pair["relation_id"]
        if not work or (work["anchor"], relation) not in relations:
            continue
        key = (work["anchor"], relation, paragraph_id)
        if key in evidence_seen:
            continue
        evidence_seen.add(key)
        evidence = enrich_evidence({
            **{field: pair.get(field) for field in EVIDENCE_FIELDS},
            "evidence_id": f"{work['anchor']}-e{len(work['evidence']) + 1}",
            "relation_id": relation, "paragraph_id": paragraph_id, "citing_title": pair["paper_title"],
            "section": pair["section"], "purpose": pair["purpose"], "summary": pair["summary"],
            "sentence": pair["description"],
        })
        if evidence["verification_status"] == "verified":
            reviewed_relations[work["anchor"]].add(relation)
        work["evidence"].append(evidence)

    for work in works.values():
        work["citing_paper_count"] = len(papers[work["anchor"]])
        work["reviewed_relation_count"] = len(reviewed_relations[work["anchor"]])
        work["reviewed_paragraph_count"] = sum(item["verification_status"] == "verified" for item in work["evidence"])
        work["positive_finding_paragraph_count"] = sum(item["include_in_positive_findings"] for item in work["evidence"])
        work["excluded_evidence_count"] = len(work["evidence"]) - work["positive_finding_paragraph_count"]
        work["purpose_counts"] = dict(Counter(item["purpose"] for item in work["evidence"]))
        work["findings"], work["analysis_status"] = _findings(work, ask_json)
    return list(works.values())


def _fallback_topic(work):
    return next((key for key in _FALLBACK_ORDER if re.search(_TITLE_RULES[key][1], work["title"], re.I)), "other")


def _work_data(work):
    return {
        "work_id": work["anchor"], "title": work["title"], "year": work["year"],
        "abstract": _text(work.get("abstract"))[:600],
        ("indexed_citation_count" if _index_label(work) == "OpenAlex" else "s2_citation_count"): _indexed_count(work),
        "relation_count": work["relation_count"],
        "reviewed_paragraph_count": work["reviewed_paragraph_count"],
    }


def _topic_summary(topic, works, ask_json):
    by_purpose = defaultdict(list)
    for work in works:
        for item in work["evidence"]:
            if not item.get("include_in_positive_findings"):
                continue
            by_purpose[item["purpose"]].append({
                **item, "work_id": work["anchor"], "target_title": work["title"],
            })
    ranked = sorted(by_purpose, key=lambda purpose: (
        -len({item["work_id"] for item in by_purpose[purpose]}), -len(by_purpose[purpose]), purpose,
    ))
    sample = []
    for purpose in ranked:
        items = by_purpose[purpose]
        # Keep multiple works visible even when the first one has more paragraphs.
        first_by_work = {}
        for item in items:
            first_by_work.setdefault(item["work_id"], item)
        first_ids = {item["evidence_id"] for item in first_by_work.values()}
        distinct_first = list(first_by_work.values()) + [item for item in items if item["evidence_id"] not in first_ids]
        sample.extend(distinct_first[:5])
    lookup = {item["evidence_id"]: item for item in sample}
    findings = []
    introductions = {}
    if ask_json is not None:
        prompt = PromptLoader().render(
            "topic_citation_summary", topic=topic,
            representative_ids=", ".join(work["anchor"] for work in works[:2]),
            works_json=json.dumps([_work_data(work) for work in works], ensure_ascii=False),
            evidence_json=json.dumps([
                {key: item[key] for key in (
                    "evidence_id", "target_title", "summary", "sentence", *EVIDENCE_FIELDS,
                )} for item in sample
            ], ensure_ascii=False),
        )
        result = ask_json(prompt)
        ids_in_topic = {work["anchor"] for work in works}
        raw_introductions = result.get("work_introductions") if isinstance(result, dict) else None
        for item in raw_introductions if isinstance(raw_introductions, list) else []:
            if not isinstance(item, dict):
                continue
            work_id, description = item.get("work_id"), item.get("description")
            if (
                isinstance(work_id, str) and work_id in ids_in_topic
                and isinstance(description, str) and 0 < len(description.strip()) <= 200
            ):
                introductions.setdefault(work_id, description.strip())
        raw = result.get("findings") if isinstance(result, dict) else None
        used_purposes = set()
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            purpose, text, ids = item.get("purpose"), item.get("text"), item.get("evidence_ids")
            if (
                isinstance(purpose, str) and purpose in by_purpose and purpose not in used_purposes
                and isinstance(text, str) and text.strip() and isinstance(ids, list) and ids
                and all(isinstance(key, str) and key in lookup and lookup[key]["purpose"] == purpose for key in ids)
            ):
                findings.append({
                    "purpose": purpose, "text": text.strip(), "evidence_ids": list(dict.fromkeys(ids)),
                })
                used_purposes.add(purpose)
                if len(findings) == 3:
                    break
    if findings:
        return findings, "synthesized", introductions
    if not sample:
        return [], "no_evidence", introductions
    return [
        {"purpose": purpose, "text": f"《{by_purpose[purpose][0]['target_title']}》：{by_purpose[purpose][0]['summary']}",
         "evidence_ids": [by_purpose[purpose][0]["evidence_id"]]}
        for purpose in ranked[:3]
    ], "reviewed_examples", introductions


def _model_groups(works, ask_json):
    if ask_json is None:
        return []
    prompt = PromptLoader().render(
        "work_citation_topics",
        works_json=json.dumps([
            {"work_id": work["anchor"], "title": work["title"], "abstract": work["abstract"][:600]}
            for work in works
        ], ensure_ascii=False),
    )
    data = ask_json(prompt)
    entries = data.get("topics") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    valid_ids = {work["anchor"] for work in works}
    groups = {}
    labels = {}
    by_id = defaultdict(set)
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            continue
        title = " ".join(item["title"].split())
        ids = item.get("work_ids")
        if not title or len(title) > 60 or not isinstance(ids, list):
            continue
        key = title.casefold()
        labels.setdefault(key, title)
        groups.setdefault(key, set())
        for work_id in ids:
            if isinstance(work_id, str) and work_id in valid_ids:
                groups[key].add(work_id)
                by_id[work_id].add(key)

    unassigned = data.get("unassigned_work_ids")
    if isinstance(unassigned, list):
        for work_id in unassigned:
            if isinstance(work_id, str):
                by_id[work_id].add(None)
    if not groups and not isinstance(unassigned, list):
        return []
    result = []
    classified = set()
    for key, ids in groups.items():
        members = [work for work in works if work["anchor"] in ids and by_id[work["anchor"]] == {key}]
        if members:
            result.append((labels[key], members, "model"))
            classified.update(work["anchor"] for work in members)
    remaining = [work for work in works if work["anchor"] not in classified]
    if remaining:
        result.append(("主题未确定", remaining, "unassigned"))
    return result


def build_topic_analyses(works, ask_json=None):
    if not works:
        return []
    groups = _model_groups(works, ask_json)
    if not groups:
        by_topic = defaultdict(list)
        for work in works:
            by_topic[_fallback_topic(work)].append(work)
        groups = [
            (label, by_topic[key], "unassigned" if key == "other" else "title_rule")
            for key, (label, _) in _TITLE_RULES.items() if by_topic[key]
        ]
    topics = []
    for i, (label, group, source) in enumerate(groups, 1):
        anchor = f"topic-{i}"
        members = sorted(group, key=lambda w: (
            _indexed_count(w) is None, -(_indexed_count(w) or 0),
        ))
        for work in members:
            work["topic"] = label
            work["topic_id"] = anchor
            work["topic_source"] = source
        if source == "unassigned":
            findings, status, introductions = [], "unassigned", {}
        else:
            findings, status, introductions = _topic_summary(label, members, ask_json)
        known_counts = [_indexed_count(work) for work in members if _indexed_count(work) is not None]
        referenced = {key for finding in findings for key in finding["evidence_ids"]}
        representative_ids = {work["anchor"] for work in members[:2]} if source != "unassigned" else set()
        introductory_works = [
            {"work_id": work["anchor"], "description": introductions.get(work["anchor"], ""),
             "representative": work["anchor"] in representative_ids}
            for work in members
            if work["anchor"] in representative_ids
            or any(item["evidence_id"] in referenced for item in work["evidence"])
        ]
        topics.append({
            "anchor": anchor, "title": label, "topic_source": source,
            "work_ids": [work["anchor"] for work in members],
            "work_count": len(members),
            "indexed_citation_total": sum(known_counts) if known_counts else None,
            "indexed_citation_known_works": len(known_counts),
            **({"s2_citation_total": sum(known_counts) if known_counts else None,
                "s2_citation_known_works": len(known_counts)} if all(_index_label(w) == "S2" for w in members) else {}),
            "introductory_works": introductory_works,
            "works_with_evidence": sum(bool(work["evidence"]) for work in members),
            "reviewed_paragraph_count": sum(work["reviewed_paragraph_count"] for work in members),
            "findings": findings, "analysis_status": status,
        })
    return topics


def render_work_analyses(works, topics=()):
    if not works:
        return ""
    index_labels = {_index_label(work) for work in works}
    index_label = next(iter(index_labels)) if len(index_labels) == 1 else "各来源"
    parts = ['<section id="work-citation-analyses" class="work-citation-analyses" aria-label="逐作品引用分析">',
             '<h2>按主题查看目标作品的引用</h2>',
             f'<p class="work-coverage">主题被引数为各作品的 {index_label} 索引被引数之和，同一施引论文可能重复计入；'
             '下方用途只来自本轮核验过的施引正文。</p>']
    if topics:
        featured, supplemental = [], []
        for topic in topics:
            group = featured if topic["analysis_status"] == "synthesized" and topic["findings"] else supplemental
            group.append(topic)
        if featured:
            parts.append('<nav class="work-topic-index" aria-label="主题目录">')
            for topic in featured:
                parts.append(f'<a href="#{topic["anchor"]}">{escape(topic["title"])}（{topic["work_count"]}）</a>')
            parts.append("</nav>")
        else:
            parts.append("<p>本轮暂无通过检查的主题用途概括。</p>")
        by_id = {work["anchor"]: work for work in works}
        for index, topic in enumerate(featured + supplemental):
            is_featured = index < len(featured)
            if index == len(featured):
                parts.append(
                    f'<details class="supplemental-topics"><summary>其他主题与逐篇证据（{len(supplemental)} 个）</summary>'
                )
            members = [by_id[key] for key in topic["work_ids"]]
            by_evidence = {item["evidence_id"]: (work, item)
                           for work in members for item in work["evidence"]}
            parts.append(f'<section id="{topic["anchor"]}" class="work-topic"><h3>{escape(topic["title"])}</h3>')
            count = topic.get("indexed_citation_total", topic.get("s2_citation_total"))
            indexed = f"{index_label} 被引合计 {count} 次" if count is not None else f"{index_label} 被引数未知"
            known = topic.get("indexed_citation_known_works", topic.get("s2_citation_known_works", 0))
            if 0 < known < topic["work_count"]:
                indexed = f"{index_label} 已知被引合计 {count} 次（{known}/{topic['work_count']} 篇有计数）"
            parts.append(f'<p class="work-coverage">{topic["work_count"]} 篇目标作品 · {indexed} · '
                         f'本轮 {topic["works_with_evidence"]} 篇有已核验正文（{topic["reviewed_paragraph_count"]} 段）。</p>')
            if topic["introductory_works"]:
                parts.append('<h4>代表作品与下方案例涉及的作品</h4><ul class="work-findings">')
                for intro in topic["introductory_works"]:
                    work = by_id[intro["work_id"]]
                    year = escape(_text(work["year"]))
                    cited = _indexed_count(work)
                    work_index = _index_label(work)
                    metadata = " · ".join(part for part in (
                        year, f"{work_index} 被引 {cited} 次" if cited is not None else f"{work_index} 被引数未知",
                        "案例作品" if not intro["representative"] else "",
                    ) if part)
                    description = f'：{escape(intro["description"])}' if intro["description"] else ""
                    parts.append(f'<li><a href="#{work["anchor"]}">{escape(work["title"])}</a>'
                                 f'（{metadata}）{description}</li>')
                parts.append("</ul>")
            if is_featured:
                parts.append('<h4>本轮观察到的引用用途</h4><ul class="work-findings">')
                for finding in topic["findings"]:
                    links = " ".join(
                        f'<a href="#{key}" title="{escape(by_evidence[key][0]["title"])}">原文证据 {i}</a>'
                        for i, key in enumerate(finding["evidence_ids"], 1)
                    )
                    parts.append(f'<li><strong>{escape(finding["purpose"])}</strong>：'
                                 f'{escape(finding["text"])} {links}</li>')
                parts.append("</ul>")
            elif topic["analysis_status"] == "unassigned":
                parts.append("<p>这些作品尚未归入明确主题，逐篇证据见下方。</p>")
            elif topic["analysis_status"] == "no_evidence":
                parts.append("<p>本轮没有可核验的正文，不概括引用用途。</p>")
            parts.append(f'<details class="topic-works"><summary>查看这 {len(members)} 篇作品的逐篇分析</summary>')
            parts.extend(_render_work(work) for work in members)
            parts.append("</details></section>")
        if supplemental:
            parts.append("</details>")
    else:
        parts.extend(_render_work(work) for work in works)

    parts.append("""</section><script>
(() => {
  const report = document.getElementById("work-citation-analyses");
  function revealEvidence() {
    const item = document.getElementById(location.hash.slice(1));
    if (!item || !report.contains(item)) return;
    for (let parent = item.closest("details"); parent; parent = parent.parentElement.closest("details"))
      parent.open = true;
    item.scrollIntoView();
  }
  window.addEventListener("hashchange", revealEvidence);
  revealEvidence();
})();
</script>""")
    return "\n".join(parts)


def _render_work(work):
    state_labels = {
        "unavailable": "用途未知（未取得 PDF）", "pdf_no_context": "未定位到引用",
        "pdf_parse_failed": "PDF 解析失败", "llm_failed": "摘录或复核失败", "unknown": "正文状态未记录",
    }
    year = f'（{escape(_text(work["year"]))}）' if _text(work["year"]) else ""
    indexed = _indexed_count(work) if _indexed_count(work) is not None else "未知"
    parts = [f'<article id="{work["anchor"]}"><h4>{escape(work["title"])}{year}</h4>']
    parts.append(
        f'<p class="work-coverage">{_index_label(work)} 被引数：{indexed} · 本轮 {work["citing_paper_count"]} 篇施引论文 · '
        f'{work["relation_count"]} 条引用关系 · {work["pdf_relation_count"]} 条取得 PDF · '
        f'{work["reviewed_relation_count"]} 条关系有已核验的正文（{work["reviewed_paragraph_count"]} 段）</p>'
    )
    state = work["collection_state"]
    if state in ("failed", "partial", "empty"):
        message = {
            "failed": "施引查询未成功，不代表没有引用。",
            "partial": "施引查询部分完成。",
            "empty": "本次施引查询未返回记录。",
        }
        parts.append(f"<p>{message[state]}</p>")
    elif state == "unknown" and not work["relation_count"]:
        parts.append("<p>本轮没有施引记录，查询状态未记录。</p>")
    if work["selection_reason"]:
        parts.append(f'<p class="work-coverage">入选理由：{escape(work["selection_reason"])}</p>')
    unavailable = [f"{label} {work['relation_statuses'][key]} 条"
                   for key, label in state_labels.items() if work["relation_statuses"].get(key)]
    if unavailable:
        parts.append(f'<p class="work-coverage">{"；".join(unavailable)}</p>')
    if not work["evidence"]:
        parts.append("<p>本轮没有可用于分析的已复核正文证据，不归纳引用用途。</p></article>")
        return "\n".join(parts)

    evidence_labels = {item["evidence_id"]: f"证据 {i}" for i, item in enumerate(work["evidence"], 1)}
    parts.append('<ul class="work-findings">')
    for item in work["findings"]:
        count = sum(e["purpose"] == item["purpose"] and e.get("include_in_positive_findings", False) for e in work["evidence"])
        links = " ".join(f'<a href="#{key}">{evidence_labels[key]}</a>' for key in item["evidence_ids"])
        parts.append(f'<li><strong>{escape(item["purpose"])}（{count} 段）</strong>：'
                     f'{escape(item["text"])} {links}</li>')
    parts.append("</ul>")
    for item in work["evidence"]:
        key = item["evidence_id"]
        audit = (f"用途：{item.get('purpose')}；态度：{item.get('sentiment') or '未知'}；"
                 f"核验：{item.get('verification_status')}；纳入实质采用/正向发现：{item.get('include_in_positive_findings')}；"
                 f"排除原因：{item.get('exclusion_reason') or '无'}；页码：{item.get('page_number') or '未知'}；"
                 f"版本：{item.get('document_version') or '未知'}；文件 SHA256：{item.get('document_hash') or '未知'}")
        parts.append(f'<details id="{key}" class="work-evidence"><summary>{evidence_labels[key]} · '
                     f'{escape(item["citing_title"])} · {escape(item["section"])} '
                     f'{escape(item["paragraph_id"])}</summary><p>{escape(item["summary"])}</p>'
                     f'<p>{escape(audit)}</p><p>来源：{escape(item.get("source_url") or "未知")}</p>'
                     f'<blockquote>{escape(item.get("original_quote") or item["sentence"])}</blockquote></details>')
    parts.append("</article>")
    return "\n".join(parts)
