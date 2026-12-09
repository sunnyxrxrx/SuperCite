import asyncio
import json as _json
import os
import tempfile
from pathlib import Path
from typing import Optional, List, Tuple
from datetime import datetime
from citationclaw.core.author_cache import AuthorInfoCache
from citationclaw.core.citing_description_cache import CitingDescriptionCache
from citationclaw.app.log_manager import LogManager
from citationclaw.app.config_manager import AppConfig, ConfigManager, DATA_DIR
from citationclaw.app.cost_tracker import CostTracker
from citationclaw.skills.runtime import SkillsRuntime


def _mask_token(token: str) -> str:
    """Fully mask a token for safe logging."""
    if not token:
        return "''"
    return f"***({len(token)} chars)"


class TaskExecutor:
    def __init__(self, log_manager: LogManager, config_manager: ConfigManager):
        """
        任务执行器,负责协调整个工作流

        Args:
            log_manager: 日志管理器
            config_manager: 配置管理器（用于获取最新配置）
        """
        self.log_manager = log_manager
        self.config_manager = config_manager
        self.current_task: Optional[asyncio.Task] = None
        self.is_running = False
        self.should_cancel = False

        # 保存阶段1的结果，供阶段2使用
        self.stage1_result: Optional[dict] = None

        # 年份遍历用户确认状态
        self._year_traverse_event: Optional[asyncio.Event] = None
        self._year_traverse_choice: bool = False   # True = 用户同意开启
        self._year_traverse_prompted: bool = False  # 本次运行已提示过，不再重复
        self.skills_runtime = SkillsRuntime()

    def _task_finished_payload(self, status: str, message: str, **extra) -> dict:
        payload = {"status": status, "message": message, "success": status == "success"}
        payload.update(extra)
        return payload

    async def _broadcast_task_finished(self, status: str, message: str, **extra):
        await self.log_manager._broadcast({
            "type": "task_finished",
            "data": self._task_finished_payload(status, message, **extra),
        })

    def _broadcast_task_finished_sync(self, status: str, message: str, **extra):
        self.log_manager.broadcast_event(
            "task_finished",
            self._task_finished_payload(status, message, **extra),
        )

    def _data_result_path(self, path) -> Optional[str]:
        if not path:
            return None
        return Path(path).resolve().relative_to(DATA_DIR.resolve()).as_posix()

    async def _run_skill(self, skill_name: str, config: AppConfig, **kwargs):
        """Execute one pipeline skill with shared runtime context."""
        result = await self.skills_runtime.run(
            skill_name,
            config=config,
            log=self.log_manager.info,
            progress=self.log_manager.update_progress,
            cancel_check=lambda: self.should_cancel,
            **kwargs,
        )
        # Validate output files exist if returned in result
        for key in ("output_file", "excel_output", "json_output", "output_excel", "output_html"):
            if key in result:
                p = Path(result[key])
                if not p.exists():
                    self.log_manager.warning(f"Skill {skill_name} reported {key}={p} but file does not exist")
        return result

    async def _run_new_phase2_and_3(
        self,
        citing_files: List[Tuple[Path, str]],
        result_dir: Path,
        output_prefix: str,
        config: AppConfig,
        canonical_titles: List[str] = None,
        target_metadata_map: Optional[dict] = None,
        cache_dir: Optional[Path] = None,
    ) -> Optional[Tuple[Path, Path, Path, list]]:
        """Connect metadata preparation, PDF authors, assessment and export skills."""
        cache_args = {"cache_dir": cache_dir} if cache_dir is not None else {}
        metadata_result = await self._run_skill(
            "phase2_metadata", config,
            citing_files=citing_files, canonical_titles=canonical_titles,
            target_metadata_map=target_metadata_map, output_prefix=output_prefix,
            output_file=result_dir / "phase2_metadata.jsonl",
            **cache_args,
        )
        if self.should_cancel or metadata_result["cancelled"] or not metadata_result["total"]:
            return None
        pdf_result = await self._run_skill(
            "phase2_pdf_authors", config,
            input_file=metadata_result["output_file"],
            output_file=result_dir / "phase2_pdf_authors.jsonl",
            **cache_args,
        )
        if self.should_cancel or pdf_result["cancelled"]:
            return None
        merged_file = result_dir / "merged_authors.jsonl"
        assessed = await self._run_skill(
            "phase3_scholar_assess", config,
            input_file=pdf_result["output_file"], output_file=merged_file,
            **cache_args,
        )
        if self.should_cancel or assessed["cancelled"]:
            return None
        if metadata_result["relation_ids"] != pdf_result["relation_ids"] or (
            pdf_result["relation_ids"] != assessed["relation_ids"]
        ):
            raise ValueError("Phase 2/3 changed citation-relation order.")
        excel_file = result_dir / f"{output_prefix}_results.xlsx"
        json_file = result_dir / f"{output_prefix}_results.json"
        await self._run_skill(
            "phase3_export", config, input_file=merged_file,
            excel_output=excel_file, json_output=json_file,
        )
        pdf_paths = [Path(path) if path else None for path in pdf_result["pdf_paths"]]
        return merged_file, excel_file, json_file, pdf_paths

    async def execute_full_pipeline(
        self,
        url: str,
        config: AppConfig,
        output_prefix: str,
        resume_page: int = 0
    ):
        """
        执行完整流程:抓取 -> 搜索作者 -> 导出
        Supports all 5 phases with the same parameters as execute_for_titles.

        Args:
            url: Google Scholar引用列表URL
            config: 应用配置
            output_prefix: 输出文件前缀
            resume_page: 断点续爬起始页
        """
        # Note: is_running is set synchronously by the caller before creating the task.
        self.should_cancel = False

        # Initialize caches
        author_cache = AuthorInfoCache()
        desc_cache = CitingDescriptionCache()
        cost_tracker = CostTracker()
        self.quota_exceeded_event = asyncio.Event()

        try:
            # 生成带时间戳的文件名
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            _folder_prefix = getattr(config, "result_folder_prefix", "") or ""
            folder_name = f"{_folder_prefix}-result-{timestamp}" if _folder_prefix else f"result-{timestamp}"
            result_dir = DATA_DIR / folder_name
            result_dir.mkdir(parents=True, exist_ok=True)
            file_prefix = f"{output_prefix}-{timestamp}"

            self.log_manager.info(f"文件前缀: {file_prefix}")
            self.log_manager.info(f"结果目录: {result_dir}")

            # ==================== 阶段1: 抓取引用列表 ====================
            self.log_manager.info("=" * 50)
            self.log_manager.info("Phase 1 · 施引文献检索: 开始抓取引用列表")
            self.log_manager.info("=" * 50)

            citing_papers_file = result_dir / f"{file_prefix}_citing_papers.jsonl"
            await self._run_skill(
                "phase1_citation_fetch",
                config,
                url=url,
                output_file=citing_papers_file,
                start_page=resume_page,
                sleep_seconds=config.sleep_between_pages,
                enable_year_traverse=config.enable_year_traverse,
                cost_tracker=cost_tracker,
            )

            if self.should_cancel:
                message = "任务已取消"
                self.log_manager.warning(message)
                await self._broadcast_task_finished("cancelled", message)
                return

            self.log_manager.success("Phase 1 · 施引文献检索 完成")

            # ==================== 阶段2: 搜索作者信息 ====================
            self.log_manager.info("=" * 50)
            self.log_manager.info("Phase 2 · 作者信息采集: 开始搜索作者学术信息")
            self.log_manager.info("=" * 50)

            author_info_file = result_dir / f"{file_prefix}_author_information.jsonl"
            await self._run_skill(
                "phase2_author_intel",
                config,
                input_file=citing_papers_file,
                output_file=author_info_file,
                sleep_seconds=config.sleep_between_authors,
                parallel_workers=config.parallel_author_search,
                author_cache=author_cache,
                quota_event=self.quota_exceeded_event,
            )

            if self.should_cancel:
                message = "任务已取消"
                self.log_manager.warning(message)
                await self._broadcast_task_finished("cancelled", message)
                return
            if self.quota_exceeded_event.is_set():
                self._handle_quota_exceeded()
                return

            self.log_manager.success("Phase 2 · 作者信息采集 完成")

            # ==================== 阶段3: 导出结果 ====================
            self.log_manager.info("=" * 50)
            self.log_manager.info("Phase 3 · 导出结果")
            self.log_manager.info("=" * 50)

            excel_file = result_dir / f"{file_prefix}_author_information.xlsx"
            json_file = result_dir / f"{file_prefix}_author_information.json"

            await self._run_skill(
                "phase3_export",
                config,
                input_file=author_info_file,
                excel_output=excel_file,
                json_output=json_file,
            )

            self.log_manager.success("Phase 3 · 导出 完成")

            # ==================== 阶段4: 引文语境提取（可选）====================
            citing_desc_excel = excel_file
            if config.enable_citing_description:
                self.log_manager.info("=" * 50)
                self.log_manager.info("Phase 4 · 引文语境提取: PDF 解析 + 轻量 LLM")
                self.log_manager.info("=" * 50)

                import pandas as pd
                phase4_output_jsonl = result_dir / f"{file_prefix}_citing_desc.jsonl"
                await self._run_skill(
                    "phase4_citation_extract",
                    config,
                    input_file=author_info_file,
                    output_file=phase4_output_jsonl,
                    target_title=output_prefix,
                    target_authors=[],
                    citation_desc_cache=desc_cache,
                )

                # Merge descriptions back into Excel
                if phase4_output_jsonl.exists():
                    import json
                    from citationclaw.core.citation_identity import merge_descriptions
                    descriptions = []
                    with open(phase4_output_jsonl, encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                rec = json.loads(line)
                                if isinstance(rec, dict):
                                    inner = rec
                                    for v in rec.values():
                                        if isinstance(v, dict) and "Paper_Title" in v:
                                            inner = v
                                            break
                                    title = inner.get("Paper_Title", inner.get("paper_title", ""))
                                    desc = inner.get("Citing_Description", "")
                                    if title and desc:
                                        descriptions.append(inner)
                            except Exception:
                                continue

                    if descriptions:
                        df = pd.read_excel(excel_file)
                        df = merge_descriptions(
                            df, descriptions,
                            key=lambda row: str(row.get("Paper_Title") or row.get("paper_title", "")).strip(),
                        )
                        citing_desc_excel = result_dir / f"{file_prefix}_results_with_citing_desc.xlsx"
                        df.to_excel(citing_desc_excel, index=False)
                        n_with = (df["Citing_Description"].str.strip() != "").sum()
                        self.log_manager.success(
                            f"Phase 4 完成: {n_with}/{len(df)} 篇有引文语境描述"
                        )

            # ==================== 阶段5: HTML报告（可选）====================
            html_file = None
            if config.enable_dashboard:
                self.log_manager.info("=" * 50)
                self.log_manager.info("Phase 5 · 报告生成与导出: 生成 HTML 画像报告")
                self.log_manager.info("=" * 50)

                html_file = result_dir / f"{file_prefix}_dashboard.html"
                all_renowned = excel_file.with_stem(excel_file.stem + "_all_renowned_scholar")
                top_renowned = excel_file.with_stem(excel_file.stem + "_top-tier_scholar")

                def _fwd(p: Path) -> str:
                    return str(p).replace("\\", "/")

                await self._run_skill(
                    "phase5_report_generate",
                    config,
                    citing_desc_excel=citing_desc_excel,
                    renowned_all_xlsx=all_renowned,
                    renowned_top_xlsx=top_renowned,
                    output_html=html_file,
                    canonical_titles=[output_prefix],
                    download_filenames={
                        "excel": _fwd(citing_desc_excel),
                        "all_renowned": _fwd(all_renowned),
                        "top_renowned": _fwd(top_renowned),
                    },
                    skip_citing_analysis=config.dashboard_skip_citing_analysis,
                )

            self.log_manager.success("=" * 50)
            self.log_manager.success("全部任务完成!")
            self.log_manager.success(f"Excel文件: {excel_file}")
            self.log_manager.success(f"JSON文件: {json_file}")
            if html_file:
                self.log_manager.success(f"Dashboard: {html_file}")
            self.log_manager.success("=" * 50)

            await self.log_manager._broadcast({"type": "all_done", "data": {
                "excel": self._data_result_path(excel_file),
                "json": self._data_result_path(json_file),
                "dashboard": self._data_result_path(html_file),
                "cost_summary": cost_tracker.get_summary(),
            }})

        except Exception as e:
            self.log_manager.error(f"任务执行错误: {str(e)}")
            import traceback
            self.log_manager.error(traceback.format_exc())
            raise
        finally:
            self.is_running = False
            if author_cache is not None:
                try:
                    await author_cache.flush()
                except Exception:
                    pass
            if desc_cache is not None:
                try:
                    await desc_cache.flush()
                except Exception:
                    pass

    async def execute_stage1_scraping(
        self,
        url: str,
        config: AppConfig,
        output_prefix: str,
        resume_page: int = 0
    ):
        """
        执行阶段1: 抓取引用列表

        Args:
            url: Google Scholar引用列表URL
            config: 应用配置
            output_prefix: 输出文件前缀
            resume_page: 断点续爬起始页
        """
        # Note: is_running is set synchronously by the caller before creating the task.
        self.should_cancel = False

        try:
            # 生成带时间戳的文件名
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_prefix = f"{output_prefix}-{timestamp}"

            self.log_manager.info(f"文件前缀: {file_prefix}")

            # ==================== 阶段1: 抓取引用列表 ====================
            self.log_manager.info("=" * 50)
            self.log_manager.info("Phase 1 · 施引文献检索: 开始抓取引用列表")
            self.log_manager.info("=" * 50)

            citing_papers_file = DATA_DIR / "jsonl" / f"{file_prefix}_citing_papers.jsonl"
            await self._run_skill(
                "phase1_citation_fetch",
                config,
                url=url,
                output_file=citing_papers_file,
                start_page=resume_page,
                sleep_seconds=config.sleep_between_pages,
                enable_year_traverse=config.enable_year_traverse,
            )

            if self.should_cancel:
                message = "任务已取消"
                self.log_manager.warning(message)
                await self._broadcast_task_finished("cancelled", message)
                return

            self.log_manager.success("=" * 50)
            self.log_manager.success("Phase 1 · 施引文献检索 完成")
            self.log_manager.success(f"输出文件: {citing_papers_file}")
            self.log_manager.success("=" * 50)

            # 保存阶段1结果供阶段2使用
            self.stage1_result = {
                "file_prefix": file_prefix,
                "citing_papers_file": str(citing_papers_file),
            }

            # 发送阶段1完成通知
            await self.log_manager._broadcast({
                "type": "stage1_complete",
                "data": {
                    "file_prefix": file_prefix,
                    "citing_papers_file": str(citing_papers_file)
                }
            })

        except Exception as e:
            self.log_manager.error(f"阶段1执行错误: {str(e)}")
            import traceback
            self.log_manager.error(traceback.format_exc())
            raise
        finally:
            self.is_running = False

    async def import_history(self, file_path: Path, config: AppConfig) -> dict:
        """
        导入历史抓取记录

        Args:
            file_path: 导入的jsonl文件路径
            config: 应用配置

        Returns:
            导入结果信息
        """
        try:
            import json

            if not file_path.exists():
                return {"success": False, "message": "文件不存在"}

            # 读取文件并统计论文数
            paper_count = 0
            with open(file_path, 'r', encoding='utf-8') as f:
                for line in f:
                    data = json.loads(line)
                    for page_id, page_content in data.items():
                        paper_dict = page_content.get('paper_dict', {})
                        paper_count += len(paper_dict)

            # 复制文件到data/jsonl目录
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_prefix = f"imported-{timestamp}"
            target_path = DATA_DIR / "jsonl" / f"{file_prefix}_citing_papers.jsonl"
            target_path.parent.mkdir(parents=True, exist_ok=True)

            # 复制文件
            import shutil
            shutil.copy2(file_path, target_path)

            # 保存阶段1结果供阶段2使用 (no stale config reference)
            self.stage1_result = {
                "file_prefix": file_prefix,
                "citing_papers_file": str(target_path),
            }

            self.log_manager.success(f"成功导入历史记录: {file_path.name}")
            self.log_manager.info(f"论文数量: {paper_count}")
            self.log_manager.info(f"保存位置: {target_path}")

            return {
                "success": True,
                "file_name": file_path.name,
                "paper_count": paper_count,
                "file_prefix": file_prefix
            }

        except Exception as e:
            self.log_manager.error(f"导入失败: {str(e)}")
            return {"success": False, "message": str(e)}

    async def execute_stage2_and_3(self):
        """
        执行阶段2和3: 搜索作者信息 + 导出结果
        需要先执行阶段1，或者有保存的阶段1结果
        """
        if not self.stage1_result:
            self.log_manager.error("错误: 未找到阶段1的结果，请先执行阶段1或导入历史记录")
            return

        # Note: is_running is set synchronously by the caller before creating the task.
        self.should_cancel = False

        try:
            file_prefix = self.stage1_result["file_prefix"]
            citing_papers_file = Path(self.stage1_result["citing_papers_file"])
            # Re-read fresh config instead of using stale stored reference
            config = self.config_manager.get()

            # ==================== 阶段2: 搜索作者信息 ====================
            self.log_manager.info("=" * 50)
            self.log_manager.info("Phase 2 · 作者信息采集: 开始搜索作者学术信息")
            self.log_manager.info("=" * 50)

            author_info_file = DATA_DIR / "jsonl" / f"{file_prefix}_author_information.jsonl"
            await self._run_skill(
                "phase2_author_intel",
                config,
                input_file=citing_papers_file,
                output_file=author_info_file,
                sleep_seconds=config.sleep_between_authors,
                parallel_workers=config.parallel_author_search,
            )

            if self.should_cancel:
                message = "任务已取消"
                self.log_manager.warning(message)
                await self._broadcast_task_finished("cancelled", message)
                return

            self.log_manager.success("Phase 2 · 作者信息采集 完成")

            # ==================== 阶段3: 导出结果 ====================
            self.log_manager.info("=" * 50)
            self.log_manager.info("Phase 3 · 导出结果")
            self.log_manager.info("=" * 50)

            excel_file = DATA_DIR / "excel" / f"{file_prefix}_author_information.xlsx"
            json_file = DATA_DIR / "json" / f"{file_prefix}_author_information.json"

            await self._run_skill(
                "phase3_export",
                config,
                input_file=author_info_file,
                excel_output=excel_file,
                json_output=json_file,
            )

            self.log_manager.success("=" * 50)
            self.log_manager.success("全部任务完成!")
            self.log_manager.success(f"Excel文件: {excel_file}")
            self.log_manager.success(f"JSON文件: {json_file}")
            self.log_manager.success("=" * 50)

            # 清空阶段1结果
            self.stage1_result = None

        except Exception as e:
            self.log_manager.error(f"阶段2/3执行错误: {str(e)}")
            import traceback
            self.log_manager.error(traceback.format_exc())
            raise
        finally:
            self.is_running = False

    async def execute_for_titles(
        self,
        paper_groups: List[dict],
        config: AppConfig,
        output_prefix: str,
        result_dir: Optional[Path] = None,
        allow_partial: bool = False,
        fresh_cache: bool = False,
    ):
        """
        全自动多论文流水线：
          paper_groups: [{title: str, aliases: [str]}]
          对每篇论文（含曾用名）：Phase 1 + Phase 2
          合并时把曾用名归一化到正式标题 + 去重
          → Phase 3（导出 Excel/JSON）
        """
        import json as _json
        from citationclaw.core.url_finder import PaperURLFinder

        # Note: is_running is set synchronously by the caller before creating the task.
        self.should_cancel = False
        self._year_traverse_event = None
        self._year_traverse_choice = False
        self._year_traverse_prompted = False
        self.quota_exceeded_event = asyncio.Event()

        # 初始化费用追踪器
        cost_tracker = CostTracker()

        # 初始化持久化缓存（在 try 外，确保 finally 可访问）
        author_cache = None
        desc_cache = None

        try:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            _folder_prefix = getattr(config, "result_folder_prefix", "") or ""
            folder_name = f"{_folder_prefix}-result-{timestamp}" if _folder_prefix else f"result-{timestamp}"
            result_dir = Path(result_dir) if result_dir is not None else DATA_DIR / folder_name
            result_dir.mkdir(parents=True, exist_ok=True)
            self.log_manager.info(f"结果目录: {result_dir}")
            fresh_dir = result_dir / "cache" if fresh_cache else None

            # 运行前快照 LLM 额度 (token masked in logs)
            self.log_manager.info(
                f"[DEBUG] api_access_token={_mask_token(config.api_access_token)}, "
                f"api_user_id={repr(config.api_user_id)}"
            )
            if config.api_access_token and config.api_user_id:
                self.log_manager.info("正在查询 LLM API 额度（运行前）...")
                await cost_tracker.snapshot_before(
                    config.openai_base_url, config.api_access_token, config.api_user_id
                )
                if cost_tracker.llm_quota_before is not None:
                    remaining = cost_tracker.llm_quota_before / 500_000
                    self.log_manager.info(f"当前剩余额度: {remaining:.2f} 实际额度 (约 ¥{remaining * 2:.2f})")

            # 构建别名归一化映射：所有搜索标题 → 正式标题
            alias_to_canonical: dict[str, str] = {}
            canonical_titles: List[str] = []       # 仅正式标题（用于报告标题展示）
            all_search_titles: List[tuple[str, str]] = []  # [(search_title, canonical)]
            search_inputs = []

            for group in paper_groups:
                canonical = group["title"]
                canonical_titles.append(canonical)
                alias_to_canonical[canonical] = canonical
                all_search_titles.append((canonical, canonical))
                search_inputs.append(group)
                for alias in group.get("aliases", []):
                    alias_to_canonical[alias] = canonical
                    all_search_titles.append((alias, canonical))
                    search_inputs.append({**group, "paper_id": "", "target_metadata": None})

            author_info_files = []   # 收集每篇/每别名的 Phase 2 输出
            citing_files = []        # 收集每篇/每别名的 Phase 1 输出
            total = len(all_search_titles)

            # 目标论文作者缓存（每个 canonical 只查询一次 LLM，存完整文本）
            target_authors_cache: dict[str, str] = {}
            target_metadata_map = {}
            source_collections = []
            paper_ids = {
                group["title"]: group.get("paper_id", "")
                for group in paper_groups
            }
            citation_years = {
                group["title"]: group.get("citation_year")
                for group in paper_groups
            }

            # 作者信息持久化缓存（跨运行复用）
            author_cache = AuthorInfoCache(fresh_dir / "author_info.json") if fresh_dir else AuthorInfoCache()
            desc_cache = CitingDescriptionCache(fresh_dir / "citation_descriptions.json") if fresh_dir else CitingDescriptionCache()
            cache_stats = author_cache.stats()
            self.log_manager.info(
                f"作者信息缓存已加载：{cache_stats['total_entries']} 条历史记录"
                f"（路径: {author_cache.cache_file}）"
            )

            if config.test_mode:
                # ===== 测试模式：使用 test/mock_author_info.jsonl 伪造数据 =====
                self.log_manager.info("[测试模式] 跳过真实 API 调用，使用伪造数据")
                template_file = Path("test/mock_author_info.jsonl")
                if not template_file.exists():
                    self.log_manager.error("测试数据不存在: test/mock_author_info.jsonl")
                    return
                template_text = template_file.read_text(encoding="utf-8")

                for i, (title, canonical) in enumerate(all_search_titles):
                    if self.should_cancel:
                        break
                    alias_tag = f"（曾用名→{canonical}）" if title != canonical else ""
                    self.log_manager.info(f"[{i+1}/{total}] 注入伪造数据: {title}{alias_tag}")
                    paper_slug = f"paper{i+1}"
                    author_file = result_dir / f"{paper_slug}_authors.jsonl"
                    # 将模板中的占位符替换为当前正式标题
                    filled = template_text.replace("__CANONICAL__", canonical)
                    author_file.write_text(filled, encoding="utf-8")
                    author_info_files.append(author_file)
                    self.log_manager.info(f"  已写入 {len(template_text.splitlines())} 条伪造记录")

            else:
                # ===== 正常模式：URL 查找 → 爬取 → 作者搜索 =====
                url_finder = PaperURLFinder(
                    api_keys=config.scraper_api_keys,
                    log_callback=self.log_manager.info,
                    retry_max_attempts=config.retry_max_attempts,
                    retry_intervals=config.retry_intervals,
                    cost_tracker=cost_tracker,
                ) if config.citation_source == "google_scholar" else None

                for i, (title, canonical) in enumerate(all_search_titles):
                    if self.should_cancel:
                        break

                    alias_tag = f"（曾用名，归并至：{canonical}）" if title != canonical else ""
                    self.log_manager.info("=" * 50)
                    self.log_manager.info(f"搜索 {i+1}/{total}: {title}{alias_tag}")
                    self.log_manager.info("=" * 50)

                    paper_slug = f"paper{i+1}"
                    citing_file = result_dir / f"{paper_slug}_citing.jsonl"
                    if config.citation_source == "semantic_scholar":
                        self.log_manager.info("Phase 1 · 施引文献检索: Semantic Scholar")
                        phase1 = await self._run_skill(
                            "phase1_citation_fetch", config,
                            title=title, paper_id=search_inputs[i].get("paper_id", ""),
                            target_metadata=search_inputs[i].get("target_metadata"),
                            allow_partial=allow_partial,
                            output_file=citing_file,
                            publication_year=citation_years.get(title),
                        )
                        target = phase1["target_metadata"]
                        canonical = target["title"]
                        target_metadata_map[canonical] = target
                        target_metadata_map[target["s2_id"]] = target
                        source_collections.append(phase1)
                        citing_files.append((citing_file, canonical))
                        continue

                    url = await url_finder.find_citation_url(title)
                    if not url:
                        self.log_manager.warning(f"跳过（未找到引用链接）: {title}")
                        continue

                    # —— Phase 1：爬取引用列表 ——
                    self.log_manager.info("Phase 1 · 施引文献检索")

                    # —— 预检测引用数，超1000时询问是否开启年份遍历 ——
                    if not config.enable_year_traverse and not self._year_traverse_prompted:
                        probe_data = await self._run_skill(
                            "phase1_citation_fetch",
                            config,
                            url=url,
                            probe_only=True,
                            cost_tracker=cost_tracker,
                        )
                        citation_count = int(probe_data.get("citation_count", 0))
                        if citation_count > 1000:
                            self._year_traverse_prompted = True
                            self._year_traverse_event = asyncio.Event()
                            self.log_manager.broadcast_event("year_traverse_prompt", {
                                "title": title,
                                "citation_count": citation_count,
                            })
                            self.log_manager.warning(
                                f"论文「{title}」检测到 {citation_count} 篇引用（超过 Google Scholar 1000 条限制）"
                            )
                            self.log_manager.warning(
                                "已暂停，等待用户选择是否启用按年份遍历（最多等待 60 秒）..."
                            )
                            try:
                                await asyncio.wait_for(self._year_traverse_event.wait(), timeout=60.0)
                                if self._year_traverse_choice:
                                    config = config.model_copy(update={"enable_year_traverse": True})
                                    self.log_manager.info("已启用按年份遍历，将逐年抓取完整数据")
                                else:
                                    self.log_manager.info("已跳过，继续普通模式（可能只抓取前 1000 条）")
                            except asyncio.TimeoutError:
                                self.log_manager.warning("等待超时（60s），以普通模式继续")
                            finally:
                                self._year_traverse_event = None

                    await self._run_skill(
                        "phase1_citation_fetch",
                        config,
                        url=url,
                        output_file=citing_file,
                        start_page=0,
                        sleep_seconds=config.sleep_between_pages,
                        enable_year_traverse=config.enable_year_traverse,
                        cost_tracker=cost_tracker,
                    )
                    if self.should_cancel:
                        break
                    citing_files.append((citing_file, canonical))

            if config.citation_source == "semantic_scholar":
                canonical_titles = list(dict.fromkeys(canonical for _, canonical in citing_files))

            if self.should_cancel:
                message = "任务已取消"
                self.log_manager.warning(message)
                await self._broadcast_task_finished("cancelled", message)
                return

            # Guard: 检查 Phase 1 是否爬取到任何引用文献
            _total_citing = 0
            for _cf, _ in citing_files:
                if not _cf.exists():
                    continue
                for _line in _cf.read_text(encoding="utf-8").splitlines():
                    _line = _line.strip()
                    if not _line:
                        continue
                    try:
                        _data = _json.loads(_line)
                        for _page_data in _data.values():
                            _total_citing += len(_page_data.get("paper_dict", {}))
                    except Exception:
                        continue
            if _total_citing == 0:
                message = "Phase 1 未爬取到任何引用文献，任务结束"
                self.log_manager.warning(message)
                await self._broadcast_task_finished("no_results", message)
                return

            # ── New Pipeline: Phase 2 (API metadata) + Phase 3 (scholar assess + export) ──
            pipeline_result = await self._run_new_phase2_and_3(
                citing_files=citing_files,
                result_dir=result_dir,
                output_prefix=output_prefix,
                config=config,
                canonical_titles=canonical_titles,
                target_metadata_map=target_metadata_map,
                **({"cache_dir": fresh_dir} if fresh_dir else {}),
            )
            if self.should_cancel:
                message = "任务已取消"
                self.log_manager.warning(message)
                await self._broadcast_task_finished("cancelled", message)
                return
            if pipeline_result is None:
                message = "管线未产出有效结果，任务结束"
                self.log_manager.warning(message)
                await self._broadcast_task_finished("no_results", message)
                return
            merged_file, excel_file, json_file, phase2_pdf_paths = pipeline_result

            # —— Phase 4：引文语境提取（可选，PDF 下载 + 本地解析）——
            citing_desc_excel = excel_file
            if config.enable_citing_description:
                import pandas as pd

                self.log_manager.info("=" * 50)
                self.log_manager.info("Phase 4 · 引文语境提取: PDF 解析 + 轻量 LLM (复用 Phase 2 PDF)")
                self.log_manager.info("=" * 50)

                phase4_output_jsonl = result_dir / f"{output_prefix}_citing_desc.jsonl"
                target_title = canonical_titles[0] if canonical_titles else ""

                await self._run_skill(
                    "phase4_citation_extract",
                    config,
                    input_file=merged_file,
                    output_file=phase4_output_jsonl,
                    target_title=target_title,
                    target_authors=[],
                    target_metadata_map=target_metadata_map,
                    pdf_paths=phase2_pdf_paths,
                    citation_desc_cache=desc_cache,
                    **({"cache_dir": fresh_dir} if fresh_dir else {}),
                )
                if self.should_cancel:
                    message = "任务已取消"
                    self.log_manager.warning(message)
                    await self._broadcast_task_finished("cancelled", message)
                    return

                # Merge descriptions back into Excel
                if phase4_output_jsonl.exists():
                    descriptions = []
                    with open(phase4_output_jsonl, encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                rec = _json.loads(line)
                                # Extract from legacy wrapped format {idx: {fields}}
                                if isinstance(rec, dict):
                                    inner = rec
                                    for v in rec.values():
                                        if isinstance(v, dict) and "Paper_Title" in v:
                                            inner = v
                                            break
                                    descriptions.append(inner)
                            except Exception:
                                continue

                    if descriptions:
                        from citationclaw.core.citation_identity import merge_descriptions
                        df = pd.read_excel(excel_file)
                        df = merge_descriptions(df, descriptions)
                        json_file.write_text(
                            _json.dumps(descriptions, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                        citing_desc_excel = result_dir / f"{output_prefix}_results_with_citing_desc.xlsx"
                        df.to_excel(citing_desc_excel, index=False)
                        n_with = sum(
                            record.get("citing_desc_source") in ("pdf", "cache")
                            for record in descriptions
                        )
                        self.log_manager.success(
                            f"Phase 4 完成: {n_with}/{len(df)} 篇有引文语境描述"
                        )

            # —— Phase 5：生成 HTML 画像报告（可选）——
            html_file = None
            if config.enable_dashboard:
                self.log_manager.info("Phase 5 · 报告生成与导出")
                html_file = result_dir / f"{output_prefix}_dashboard.html"

                all_renowned = excel_file.with_stem(excel_file.stem + "_all_renowned_scholar")
                top_renowned = excel_file.with_stem(excel_file.stem + "_top-tier_scholar")

                def _fwd(p: Path) -> str:
                    return str(p).replace("\\", "/")

                await self._run_skill(
                    "phase5_report_generate",
                    config,
                    citing_desc_excel=citing_desc_excel,
                    renowned_all_xlsx=all_renowned,
                    renowned_top_xlsx=top_renowned,
                    output_html=html_file,
                    canonical_titles=canonical_titles,
                    target_works=[
                        target_metadata_map.get(group.get("paper_id")) or target_metadata_map.get(group["title"])
                        or group.get("target_metadata") or {"title": group["title"]}
                        for group in paper_groups
                    ],
                    source_collections=source_collections,
                    skip_predictions=allow_partial and config.citation_source == "semantic_scholar",
                    download_filenames={
                        "excel": _fwd(citing_desc_excel),
                        "all_renowned": _fwd(all_renowned),
                        "top_renowned": _fwd(top_renowned),
                    },
                    skip_citing_analysis=config.dashboard_skip_citing_analysis,
                )
                if self.should_cancel:
                    message = "任务已取消"
                    self.log_manager.warning(message)
                    await self._broadcast_task_finished("cancelled", message)
                    return

            # 运行后快照 LLM 额度
            if config.api_access_token and config.api_user_id:
                self.log_manager.info("正在查询 LLM API 额度（运行后）...")
                await cost_tracker.snapshot_after(
                    config.openai_base_url, config.api_access_token, config.api_user_id
                )

            # 生成费用摘要
            cost_summary = cost_tracker.get_summary()

            self.log_manager.success("=" * 50)
            self.log_manager.success("全部完成!")
            self.log_manager.success(f"Excel: {excel_file}")
            self.log_manager.success(f"JSON:  {json_file}")
            if html_file:
                self.log_manager.success(f"Dashboard: {html_file}")

            # 日志输出费用摘要
            self.log_manager.info("=" * 50)
            self.log_manager.info("费用摘要")
            self.log_manager.info(f"  ScraperAPI: {cost_summary['scraper_credits']} credits / {cost_summary['scraper_requests']} 次请求 (约 ${cost_summary['scraper_cost_usd']:.4f})")
            if cost_summary.get("llm_tracked"):
                self.log_manager.info(f"  LLM API: {cost_summary['llm_quota_consumed']:.4f} 实际额度 (约 ¥{cost_summary['llm_cost_rmb']:.2f})")
                self.log_manager.info(f"  LLM 剩余: {cost_summary['llm_remaining']:.2f} 实际额度 (约 ¥{cost_summary['llm_remaining_rmb']:.2f})")
                self.log_manager.info("  LLM 额度通过运行前后差值计算，可能包含同时段其他消耗")
            else:
                self.log_manager.info("  LLM API: 未配置系统令牌，无法追踪额度消耗")
            self.log_manager.info("=" * 50)

            self.log_manager.success("=" * 50)
            await self.log_manager._broadcast({"type": "all_done", "data": {
                "excel": self._data_result_path(excel_file),
                "json": self._data_result_path(json_file),
                "dashboard": self._data_result_path(html_file),
                "cost_summary": cost_summary,
            }})

        except Exception as e:
            self.log_manager.error(f"任务错误: {e}")
            import traceback; self.log_manager.error(traceback.format_exc())
            raise
        finally:
            self.is_running = False
            if author_cache is not None:
                try:
                    await author_cache.flush()
                except Exception:
                    pass
            if desc_cache is not None:
                try:
                    await desc_cache.flush()
                except Exception:
                    pass

    async def build_report_from_cache(self, paper_title: str, config, output_prefix: str = "cached") -> dict:
        """
        从缓存直接生成 Phase 5 HTML 报告，跳过 Phase 1–4。

        Args:
            paper_title: 被引论文标题（用于过滤 desc 缓存）
            config:      AppConfig 实例
            output_prefix: 输出文件前缀

        Returns:
            {"html": str, "excel": str}
        """
        import json as _json
        import pandas as pd
        from citationclaw.core.exporter import ResultExporter

        # Note: is_running is set synchronously by the caller before creating the task.
        self.should_cancel = False

        try:
            self.log_manager.info("=" * 50)
            self.log_manager.info(f"从缓存生成报告: {paper_title}")
            self.log_manager.info("=" * 50)

            # 加载 desc 缓存
            desc_cache_file = DATA_DIR / "cache" / "citing_description_cache.json"
            if not desc_cache_file.exists():
                message = f"引用描述缓存不存在: {desc_cache_file}"
                self.log_manager.error(message)
                await self._broadcast_task_finished("failed", message)
                return {"success": False, "message": message}
            desc_data: dict = _json.loads(desc_cache_file.read_text(encoding="utf-8"))

            # 过滤出目标论文的所有引用记录
            target_suffix = "||" + paper_title.strip().lower()
            matches = {k: v for k, v in desc_data.items() if k.lower().endswith(target_suffix)}
            if not matches:
                message = f"缓存中未找到论文「{paper_title}」的任何引用记录"
                self.log_manager.warning(message)
                await self._broadcast_task_finished("no_results", message)
                return {"success": False, "message": message}
            self.log_manager.info(f"找到 {len(matches)} 条引用记录")

            # 加载 author 缓存
            author_cache_file = DATA_DIR / "cache" / "author_info_cache.json"
            author_data: dict = {}
            if author_cache_file.exists():
                try:
                    author_data = _json.loads(author_cache_file.read_text(encoding="utf-8"))
                except Exception:
                    pass

            # 构建行数据
            rows = []
            for key, entry in matches.items():
                paper_link = key[:key.lower().rfind(target_suffix)]
                paper_title_citing = entry.get("paper_title", "")
                citing_desc = entry.get("Citing_Description", "")

                # 查找作者信息：先按 link，再 fallback 到标题
                author_entry = author_data.get(paper_link) or author_data.get(paper_title_citing.strip().lower(), {})

                row = {
                    "Paper_Title": paper_title_citing,
                    "Paper_Link": paper_link,
                    "Paper_Year": author_entry.get("Paper_Year", ""),
                    "Citations": author_entry.get("Citations", ""),
                    "Citing_Paper": paper_title,
                    "Is_Self_Citation": False,
                    "Citing_Description": citing_desc,
                    "Authors_Affiliation": author_entry.get("Authors_Affiliation", ""),
                    "First_Author_Institution": author_entry.get("First_Author_Institution", ""),
                    "First_Author_Country": author_entry.get("First_Author_Country", ""),
                    "Authors_Detail": author_entry.get("Authors_Detail", ""),
                    "Renowned Scholar": author_entry.get("Renowned Scholar", ""),
                    "Formated Renowned Scholar": author_entry.get("Formated Renowned Scholar", []),
                }
                rows.append(row)

            df = pd.DataFrame(rows)

            # 创建输出目录
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            _folder_prefix = getattr(config, "result_folder_prefix", "") or ""
            folder_name = f"{_folder_prefix}-result-{timestamp}" if _folder_prefix else f"result-{timestamp}"
            result_dir = DATA_DIR / folder_name
            result_dir.mkdir(parents=True, exist_ok=True)
            self.log_manager.info(f"结果目录: {result_dir}")

            # 保存主 Excel（Phase 5 输入）
            citing_desc_excel = result_dir / f"{output_prefix}_results_with_citing_desc.xlsx"
            df.to_excel(citing_desc_excel, index=False)
            self.log_manager.info(f"已保存引用描述 Excel: {citing_desc_excel}")

            # 重建知名学者文件
            all_renowned = citing_desc_excel.with_stem(citing_desc_excel.stem + "_all_renowned_scholar")
            top_renowned = citing_desc_excel.with_stem(citing_desc_excel.stem + "_top-tier_scholar")
            exporter = ResultExporter(log_callback=self.log_manager.info)
            flattened = df.to_dict("records")
            try:
                exporter.highligh_renowned_scholar(flattened, [all_renowned, top_renowned])
                self.log_manager.info("已重建知名学者文件")
            except Exception as exc:
                self.log_manager.warning(f"知名学者文件重建失败（将使用空表）: {exc}")
                empty = pd.DataFrame()
                empty.to_excel(all_renowned, index=False)
                empty.to_excel(top_renowned, index=False)

            # 运行 Phase 5
            self.log_manager.info("Phase 5 · 报告生成与导出")
            html_file = result_dir / f"{output_prefix}_dashboard.html"

            def _fwd(p: Path) -> str:
                return str(p).replace("\\", "/")

            await self._run_skill(
                "phase5_report_generate",
                config,
                citing_desc_excel=citing_desc_excel,
                renowned_all_xlsx=all_renowned,
                renowned_top_xlsx=top_renowned,
                output_html=html_file,
                canonical_titles=[paper_title],
                download_filenames={
                    "excel": _fwd(citing_desc_excel),
                    "all_renowned": _fwd(all_renowned),
                    "top_renowned": _fwd(top_renowned),
                },
                skip_citing_analysis=config.dashboard_skip_citing_analysis,
            )

            self.log_manager.success("=" * 50)
            self.log_manager.success("缓存报告生成完成!")
            self.log_manager.success(f"Dashboard: {html_file}")
            self.log_manager.success("=" * 50)

            await self.log_manager._broadcast({"type": "all_done", "data": {
                "excel": self._data_result_path(citing_desc_excel),
                "json": None,
                "dashboard": self._data_result_path(html_file),
                "cost_summary": None,
            }})

            return {"html": str(html_file), "excel": str(citing_desc_excel)}

        except Exception as e:
            self.log_manager.error(f"缓存报告生成错误: {e}")
            import traceback; self.log_manager.error(traceback.format_exc())
            raise
        finally:
            self.is_running = False

    def _handle_quota_exceeded(self):
        """Called when any phase signals that API quota is exhausted."""
        self.should_cancel = True
        message = "API 配额不足，搜索已自动停止。已处理的数据已保存至本地缓存。"
        detail = "API 配额不足，搜索已自动停止。已处理的数据已保存至本地缓存，充值后重新运行将自动续跑，无需重复花费 Token。"
        self.log_manager.error(message)
        self.log_manager.broadcast_event("quota_exceeded", {
            "message": detail
        })
        self._broadcast_task_finished_sync("quota_exceeded", detail)

    def _filter_by_scholars(self, excel_file: Path, scholar_names: list, result_dir: Path, output_prefix: str) -> Path:
        """从 Excel 中过滤出含指定学者的行"""
        import pandas as pd
        df = pd.read_excel(excel_file)
        mask = df.apply(lambda row: any(
            scholar.lower() in str(row.get('Authors_Affiliation', '') or '').lower() or
            scholar.lower() in str(row.get('GS_Authors', '') or '').lower() or
            scholar.lower() in str(row.get('Paper_Title', '') or '').lower()
            for scholar in scholar_names
        ), axis=1)
        filtered = df[mask]
        self.log_manager.info(f"  匹配到 {len(filtered)}/{len(df)} 篇论文")
        if filtered.empty:
            self.log_manager.warning("未匹配到任何论文，将搜索全部论文")
            return excel_file
        filtered_file = result_dir / f"{output_prefix}_filtered_for_scholars.xlsx"
        filtered.to_excel(filtered_file, index=False)
        return filtered_file

    def _match_scholars_in_citing(self, citing_files: list, scholar_names: list) -> tuple:
        """在 citing papers 的 authors 中匹配学者，返回 (matched, unmatched)"""
        import json as _json
        matched = {}   # scholar_name -> list of paper titles
        for scholar in scholar_names:
            found = []
            for cf, _canonical in citing_files:
                if not cf.exists():
                    continue
                for line in cf.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        data = _json.loads(line)
                        for page_data in data.values():
                            for paper in page_data.get("paper_dict", {}).values():
                                authors = paper.get("authors", {})
                                for author_name in authors.keys():
                                    if scholar.lower() in author_name.lower():
                                        found.append(paper.get("paper_title", ""))
                                        break
                    except Exception:
                        continue
            if found:
                matched[scholar] = found
        unmatched = [s for s in scholar_names if s not in matched]
        return matched, unmatched

    async def _fetch_target_authors(self, title: str, config: AppConfig) -> str:
        """通过LLM搜索获取目标论文的作者列表及单位信息（用于自引检测）。

        返回包含姓名和单位的完整文本，失败时返回空字符串（自引过滤将被跳过）。
        """
        try:
            from openai import AsyncOpenAI
            import httpx
            client = AsyncOpenAI(
                api_key=config.openai_api_key,
                base_url=config.openai_base_url,
                timeout=60.0,
                max_retries=2,
                http_client=httpx.AsyncClient(trust_env=False, timeout=60.0),
            )
            q = (f"请搜索论文《{title}》的所有作者，"
                 f"列出每位作者的姓名及其所在单位/机构。")
            comp = await client.chat.completions.create(
                model=config.openai_model,
                messages=[{"role": "user", "content": q}],
                extra_body={"web_search_options": {}}
            )
            response = comp.choices[0].message.content or ""
            self.log_manager.info(f"自引检测：目标论文作者信息已获取（{len(response)}字符）")
            return response
        except Exception as e:
            self.log_manager.warning(f"自引检测：无法获取目标论文《{title[:40]}》的作者，自引过滤将被跳过: {e}")
            return ""

    def cancel(self):
        """取消任务"""
        if self.is_running:
            self.should_cancel = True
            message = "已收到取消请求，正在安全停止任务..."
            self.log_manager.warning(message)
            self.log_manager.broadcast_event("cancel_requested", {"message": message})
            self.log_manager.set_task_log_suppressed(True)
            if self.current_task and not self.current_task.done():
                self.current_task.cancel()
        else:
            self._broadcast_task_finished_sync("cancelled", "当前没有正在运行的任务")

    def get_status(self) -> dict:
        """
        获取任务状态

        Returns:
            状态信息
        """
        return {
            "is_running": self.is_running,
            "should_cancel": self.should_cancel,
            "has_stage1_result": self.stage1_result is not None
        }
