"""Existing affiliation and country postprocessing for export records."""
from __future__ import annotations

import asyncio
import json as _json
import os
from pathlib import Path
import tempfile


class AuthorRecordPostprocessor:
    def __init__(self, log):
        self.log = log

    async def enrich_unknown_affiliations(self, merged_file: Path, config,
                                             paper_scholar_map: dict = None):
        """Use Search LLM to fill 未知机构 — only for identified top-tier scholars."""
        if not config.openai_api_key:
            return

        # Collect scholar names from paper_scholar_map (Phase 3 results)
        scholar_names = set()
        if paper_scholar_map:
            for scholars in paper_scholar_map.values():
                for s in scholars:
                    name = s.get("name", "")
                    if name:
                        scholar_names.add(name.strip().lower())

        if not scholar_names:
            return

        lines = []
        with open(merged_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    lines.append(_json.loads(line))

        # Only search scholars with missing affiliations
        author_paper_map = {}  # author_name_lower → (display_name, paper_title)
        papers_with_unknown = []  # (line_idx, rec_key) for write-back

        for i, record_wrapper in enumerate(lines):
            for rec_key, rec in record_wrapper.items():
                affil = str(rec.get("Authors_Affiliation", "") or "")
                if "未知机构" not in affil and "未知" not in affil:
                    continue
                title = rec.get("Paper_Title", "")
                affil_lines = [l.strip() for l in affil.split('\n') if l.strip()]
                for j in range(0, len(affil_lines) - 1, 2):
                    name = affil_lines[j]
                    inst = affil_lines[j + 1] if j + 1 < len(affil_lines) else ""
                    if "未知" in inst or not inst.strip():
                        nl = name.strip().lower()
                        if nl in scholar_names and nl not in author_paper_map:
                            author_paper_map[nl] = (name, title)
                        if (i, rec_key) not in papers_with_unknown:
                            papers_with_unknown.append((i, rec_key))

        if not author_paper_map:
            self.log("[机构补全] 知名学者机构均已知，跳过")
            return

        self.log(
            f"[机构补全] {len(author_paper_map)} 位知名学者机构未知，"
            f"使用 Search LLM 查询..."
        )

        client = None
        try:
            from openai import AsyncOpenAI
            from citationclaw.core.http_utils import make_async_client
            client = AsyncOpenAI(
                api_key=config.openai_api_key,
                base_url=(config.openai_base_url or "").rstrip("/") + "/",
                http_client=make_async_client(timeout=120.0),
            )

            affil_results = {}  # author_name_lower → institution
            sem = asyncio.Semaphore(3)

            async def _search_one(name_lower, display_name, paper_title):
                prompt = (
                    f"请搜索学者 {display_name} 的当前任职机构。"
                    f"该学者是论文《{paper_title[:50]}》的作者之一。\n"
                    f"只需回答机构全称（如 Tsinghua University），无法确定则回答「未知」。"
                )
                try:
                    async with sem:
                        resp = await asyncio.wait_for(
                            client.chat.completions.create(
                                model=config.openai_model,
                                messages=[{"role": "user", "content": prompt}],
                                temperature=0.0,
                                extra_body={"web_search_options": {}},
                            ),
                            timeout=120,
                        )
                    answer = (resp.choices[0].message.content or "").strip()
                    # Clean up: remove quotes, markdown, etc.
                    answer = answer.strip('"\'`').strip()
                    if answer and "未知" not in answer and len(answer) < 100:
                        affil_results[name_lower] = answer
                        self.log(f"    ✓ {display_name} → {answer}")
                    else:
                        self.log(f"    - {display_name} → 未知")
                except Exception:
                    pass

            tasks = [
                _search_one(nl, info[0], info[1])
                for nl, info in author_paper_map.items()
            ]
            await asyncio.gather(*tasks)

            # Apply results to records
            fixed_total = 0
            for line_idx, rec_key in papers_with_unknown:
                rec = lines[line_idx][rec_key]
                affil_text = str(rec.get("Authors_Affiliation", ""))
                affil_lines = affil_text.split('\n')
                changed = False
                for j in range(0, len(affil_lines) - 1, 2):
                    name = affil_lines[j].strip()
                    inst = affil_lines[j + 1].strip() if j + 1 < len(affil_lines) else ""
                    if "未知" in inst or not inst:
                        new_inst = affil_results.get(name.strip().lower())
                        if new_inst:
                            affil_lines[j + 1] = new_inst
                            changed = True
                            fixed_total += 1
                if changed:
                    rec["Authors_Affiliation"] = '\n'.join(affil_lines)
                    if not rec.get("First_Author_Institution") and len(affil_lines) >= 2:
                        first_inst = affil_lines[1].strip()
                        if first_inst and "未知" not in first_inst:
                            rec["First_Author_Institution"] = first_inst

            # Write back (atomic: tempfile + os.replace to prevent data loss)
            if fixed_total > 0:
                merged_path = Path(merged_file)
                tmp_fd, tmp_path = tempfile.mkstemp(
                    dir=str(merged_path.parent), suffix=".tmp"
                )
                try:
                    with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                        for record in lines:
                            f.write(_json.dumps(record, ensure_ascii=False) + "\n")
                    os.replace(tmp_path, str(merged_path))
                except BaseException:
                    if os.path.exists(tmp_path):
                        os.unlink(tmp_path)
                    raise
                self.log(f"  → 补全了 {fixed_total} 位作者的机构信息")
            else:
                self.log("  → 未能补全更多机构信息")

        except Exception as e:
            self.log(f"  ⚠ 机构补全失败: {str(e)[:50]}")
        finally:
            if client is not None:
                await client.close()


    async def validate_and_fix_records(self, merged_file: Path, config) -> int:
        """Post-pass: validate and fix country labels and other field issues.

        Reads merged JSONL, fixes in-place, returns number of fixed records.
        """
        from citationclaw.core.scholar_search_agent import ScholarSearchAgent

        lines = []
        with open(merged_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    lines.append(_json.loads(line))

        fixed = 0
        # Collect records that need LLM-based country inference
        llm_fix_needed = []  # (line_idx, record_key, field_name, bad_value, affiliation)

        for i, record_wrapper in enumerate(lines):
            for rec_key, rec in record_wrapper.items():
                changed = False

                # Fix First_Author_Country
                country = str(rec.get("First_Author_Country", "") or "").strip()
                if country:
                    normalized = ScholarSearchAgent._normalize_country(country)
                    if normalized != country:
                        rec["First_Author_Country"] = normalized
                        changed = True

                    if not ScholarSearchAgent._is_valid_country(rec["First_Author_Country"]):
                        # Non-country content detected — try to infer from affiliation
                        affil = str(rec.get("First_Author_Institution", "") or "").strip()
                        from citationclaw.core.affiliation_validator import AffiliationValidator
                        inferred = AffiliationValidator._infer_country(affil)
                        if inferred:
                            rec["First_Author_Country"] = ScholarSearchAgent._normalize_country(inferred)
                            changed = True
                        else:
                            # Can't infer from rules — queue for LLM
                            llm_fix_needed.append((i, rec_key, "First_Author_Country",
                                                    rec["First_Author_Country"], affil))
                            rec["First_Author_Country"] = ""  # Clear invalid value for now
                            changed = True

                # Also validate country in Authors_Affiliation text isn't corrupted
                if not rec.get("First_Author_Country") and rec.get("First_Author_Institution"):
                    from citationclaw.core.affiliation_validator import AffiliationValidator
                    inferred = AffiliationValidator._infer_country(rec["First_Author_Institution"])
                    if inferred:
                        rec["First_Author_Country"] = ScholarSearchAgent._normalize_country(inferred)
                        changed = True

                # Fix scholar metadata — validate country in Formated Renowned Scholar
                scholars = rec.get("Formated Renowned Scholar", [])
                if isinstance(scholars, list):
                    for s in scholars:
                        if not isinstance(s, dict):
                            continue
                        # Check 国家 field for non-country content
                        s_country_key = '国家' if '国家' in s else 'country'
                        s_country = str(s.get(s_country_key, '') or '').strip()
                        if s_country:
                            norm = ScholarSearchAgent._normalize_country(s_country)
                            if norm != s_country:
                                s[s_country_key] = norm
                                changed = True
                            if not ScholarSearchAgent._is_valid_country(s.get(s_country_key, '')):
                                # Non-country content in scholar record — infer from institution
                                s_inst = str(s.get('机构', s.get('institution', '')) or '')
                                from citationclaw.core.affiliation_validator import AffiliationValidator
                                inferred = AffiliationValidator._infer_country(s_inst)
                                if inferred:
                                    s[s_country_key] = ScholarSearchAgent._normalize_country(inferred)
                                    changed = True
                                else:
                                    # Queue for LLM
                                    llm_fix_needed.append((
                                        i, rec_key,
                                        f"scholar:{s.get('姓名', s.get('name', ''))}:country",
                                        s.get(s_country_key, ''), s_inst
                                    ))
                                    s[s_country_key] = ''
                                    changed = True

                if changed:
                    fixed += 1

        # LLM-based fix for unresolvable cases (batch)
        light_api_key = config.effective_light_api_key()
        light_base_url = config.effective_light_base_url()
        if llm_fix_needed and light_api_key:
            llm_model = getattr(config, 'dashboard_model', '') or config.openai_model
            client = None
            try:
                from openai import AsyncOpenAI
                from citationclaw.core.http_utils import make_async_client
                client = AsyncOpenAI(
                    api_key=light_api_key,
                    base_url=(light_base_url or "").rstrip("/") + "/",
                    http_client=make_async_client(timeout=30.0),
                )
                # Batch all into one LLM call
                items = []
                for _, _, _, bad_val, affil in llm_fix_needed[:20]:
                    items.append(f"- 原始值: \"{bad_val}\", 机构: \"{affil}\"")
                prompt = (
                    "以下记录的'国家'字段内容异常（可能是职务、头衔等非国家内容）。"
                    "请根据机构信息推断每条记录应属于哪个国家，输出中文国家名。"
                    "如无法判断输出\"未知\"。每行一个国家，顺序对应。\n\n"
                    + "\n".join(items)
                )
                resp = await client.chat.completions.create(
                    model=llm_model,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.0,
                )
                answers = resp.choices[0].message.content.strip().split('\n')
                for j, (line_idx, rec_key, field, _, _) in enumerate(llm_fix_needed[:20]):
                    if j < len(answers):
                        country_fix = answers[j].strip().strip('-').strip()
                        if country_fix and country_fix != "未知":
                            if field.startswith("scholar:"):
                                # Fix scholar's country: field = "scholar:Name:country"
                                parts = field.split(":")
                                s_name = parts[1] if len(parts) > 1 else ""
                                scholars = lines[line_idx][rec_key].get("Formated Renowned Scholar", [])
                                for s in scholars:
                                    if isinstance(s, dict):
                                        sn = s.get('姓名', s.get('name', ''))
                                        if sn == s_name:
                                            s_key = '国家' if '国家' in s else 'country'
                                            s[s_key] = country_fix
                                            break
                                self.log(f"  [LLM修正] 学者 {s_name} 国家: → {country_fix}")
                            else:
                                lines[line_idx][rec_key][field] = country_fix
                                self.log(f"  [LLM修正] {field}: → {country_fix}")
            except Exception as e:
                self.log(f"  ⚠ LLM国家修正失败: {str(e)[:50]}")
            finally:
                if client is not None:
                    await client.close()

        # Write back (atomic: tempfile + os.replace to prevent data loss)
        if fixed > 0:
            merged_path = Path(merged_file)
            tmp_fd, tmp_path = tempfile.mkstemp(
                dir=str(merged_path.parent), suffix=".tmp"
            )
            try:
                with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                    for record in lines:
                        f.write(_json.dumps(record, ensure_ascii=False) + "\n")
                os.replace(tmp_path, str(merged_path))
            except BaseException:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
                raise

        return fixed

