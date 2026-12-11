# TASK 4　测试与质量检查报告

**测试代码**：`D:\Area_Gurking\work_file\CitationClaw分析\test\`（独立于仓库原有 `test/`，且不写入仓库）
**运行环境**：conda `citationclaw`（Python 3.11）· pytest 9.2.0
**运行命令**：

```bash
cd "D:/Area_Gurking/work_file/CitationClaw分析/test"
python -m pytest -q
```

**最终结果**：`38 passed in 4.80s`（0 失败、0 跳过；缺少产物的两项在产物存在时会真正执行，不会空跑）

---

## 一、九项测试与对应文件

| # | 要求 | 测试文件 :: 用例 | 断言要点 | 结果 |
|---|---|---|---|---|
| 1 | 中英文合并正确 | `test_01_identity_merge.py::test_english_and_chinese_records_merge_into_one_entity` | 英文 OpenAlex 记录 + 中文主页记录 + ORCID 记录合并为**一个**实体；`record_ids` 长度 3；别名表同时含 `Kai Yu` 与 `俞凯` | 通过 |
| 2 | 相似姓名不被误合并 | 同文件 `::test_same_name_different_field_is_not_merged`、`::test_same_name_without_evidence_goes_to_review_not_merge`、`::test_name_similarity_alone_cannot_reach_merge_threshold` | 同名+异机构+异方向 → `distinct` 且记录 ID 冲突；仅同名无其他证据 → `review` 而非 `merge`；`NAME_WEIGHT < MERGE_THRESHOLD` | 通过 |
| 3 | 当前/历史职位区分 | `test_02_positions.py::test_current_and_former_positions_are_not_mixed`、`::test_education_and_service_are_separate_categories` | `is a Distinguished Professor` → `current`；`served as a Senior Research Associate` → `former` 且机构为 Cambridge；编委任职带 2017–2019 年份区间且状态 `former` | 通过 |
| 4 | 荣誉不被误归为职位 | 同文件 `::test_honors_are_not_recorded_as_positions`、`::test_negated_honor_is_suppressed_with_counter` | `Fellow of ISCA/IEEE` → `category=honor`，机构落 IEEE/ISCA；`院士：无（未检索到院士）` 不产出荣誉且 `negated_suppressed≥1` | 通过 |
| 5 | 论文版本去重 | `test_03_papers.py::test_same_paper_different_versions_merge_once`、`::test_identical_doi_merges_even_with_different_openalex_ids`、`::test_same_title_different_authors_are_kept_apart` | arXiv 预印本 + 会议版合成 1 条且留 `version_cluster` 原因；同 DOI 异 OpenAlex ID 合并；同名异作者保留 2 条并记 `title_collision` | 通过 |
| 6 | 评分可追溯 | 同文件 `::test_score_is_recomputable_from_published_components`、`::test_missing_evidence_lowers_score_instead_of_being_ignored`、`::test_citation_volume_is_not_weighted_twice` | 由 `dimensions × WEIGHTS` 复算 `quality`、`coverage`、`total` 完全吻合；每维必有 `basis`、非 N/A 必有 `sources`；六维权重之和 = 100 且无"引用量"独立维度 | 通过 |
| 7 | 代表作领域覆盖合理 | 同文件 `::test_real_selection_covers_enough_areas`、`::test_real_selection_entries_are_self_explanatory`（读取真实产物） | 7–8 篇；方向数 ≥4；单方向 ≤3；某方向入选数 ≤ 池内篇数；每篇五问（为什么入选/贡献/影响/后续使用/对比）齐全；标 `verified` 的维度必须有证据 | 通过 |
| 8 | API 失败降级 | `test_04_resilience.py`（9 例） | 500 重试到上限后抛 `FetchError`；403/404 不重试且 `degraded=True`；`allow_404` 返回结果；网络错误 `degraded`；失败响应**不写缓存**；成功响应第二次 `from_cache=True`；主页抓取失败返回带 `error` 的快照而不抛异常；arXiv 失败返回空串；密钥"环境变量 > api 文件" | 通过 |
| 9 | 原 CitationClaw 功能仍正常 | `test_05_baseline.py`（6 例） | 六个 phase 模块可导入；`names_match` 行为被钉住；`parse_openalex_author_id` 正常；`scripts/run_scholar.py --help` 返回 0；`git status` 证明 core/skills/app/pyproject 一行未改；Baseline 未反向依赖 `enhance` | 通过 |

## 二、测试过程中发现并修复的真实缺陷

测试不是走形式——下面三处都是写测试时**跑出来**的问题，已修代码并复跑验证。

### 缺陷 1：主页锚点因尾斜杠不匹配而失效

- **现象**：目标主页 `https://x-lance.sjtu.edu.cn/~kaiyu/` 与观测记录同一 URL 被判为"不同主页"，该条中文主页记录因此只拿到姓名+机构 0.42 分，降级为 `review`，**本应合并的记录没合上**。
- **原因**：只对观测侧做了 `rstrip("/")`，目标侧没做。
- **修复**：`citationclaw/enhance/identity.py::evaluate_pair` 两侧统一归一（`rstrip("/").lower()`）。
- **影响**：中英文身份合并的锚点判定恢复，`anchor_merges` 统计正确。

### 缺陷 2：主页头衔块与正文重复抽取

- **现象**：一段含 5 句话的个人简介，`Distinguished Professor` 与 `Head of the X-LANCE Lab` 各出现 **2 条**记录（一条 `unverified`、一条 `current`）。
- **原因**：`_header_block` 把"开头 12 个不超过 160 字符的句子"全部当作头衔块；简介句子普遍短于 160 字符，于是整段正文被当成头衔块又抽一遍。
- **修复**：拆出 `_header_lines`，只吃**不以句号收尾且不超过 80 字符**的连续短行，并让 `extract_positions` 跳过已被头衔块消费的行。
- **影响**：职位表不再出现同一头衔的重复条目；头衔块仍标 `unverified`（无年份、无上下文，不冒充"现任"）。

### 缺陷 3：同名不同作者的论文被误合并

- **现象**：两篇标题完全相同、作者完全不重叠、同年发表的不同论文被判为同一篇（并入一条）。
- **原因**：去重规则 `作者重合 ≥0.5 或 年份差 ≤1` 中，年份条件在两侧都有完整作者信息时仍然生效。
- **修复**：`papers.py::deduplicate` 改为"作者重合 ≥0.5；或年份接近**且至少一侧拿不到作者**"才合并，否则记 `title_collision`。
- **影响（前后对比，同一份 OpenAlex 快照）**：

| 指标 | 修复前 | 修复后 |
|---|---|---|
| 原始作品记录 | 487 | 487 |
| 去重后论文 | 468 | **470** |
| 合并记录数 | 19 | **17** |
| 新增 `title_collision` 记录 | 0 | **2** |
| 最终入选 | 8 篇 / 5 方向 | 8 篇 / 5 方向（名单与分数完全一致） |

被拆开的两对是 `Alignment for Efficient Tool Calling of Large Language Models`（DOI `10.18653/v1/2025.emnlp-main.898` 与 `.522`）与 `When Long Helps Short: …`（DOI `10.48448/a58v-bd75` 与 `10.48448/6wqn-9f53`）。两两 DOI 不同、作者仅 1 人重合，按"不能简单合并相似标题"的要求应保留为不同作品。**修正方向是"更保守"，不是"更激进"**，因此对代表作名单无影响（可复算验证：8 篇名单与各维分数逐位相同）。

## 三、Baseline 原始结果的保护

- 仓库原有产物目录 `data/scholar-result-20261210_214932_091843/` 全程只读，未写入未删除；`run_paper_evaluation.py` 仅通过 `load_citing_evidence()` 读取其中的 `scholar_citing_desc.jsonl`。
- `git status --porcelain` 在测试断言中被程序化检查：`citationclaw/core/`、`citationclaw/skills/`、`citationclaw/app/`、`pyproject.toml`、`requirements.txt`、`config.json` 均无修改记录（只有新增未跟踪文件）。
- 原有 CLI `scripts/run_scholar.py --help` 在测试中实际执行并校验返回码。

## 四、人工修正记录（差异与原因）

| 修正 | 位置 | 修正前 | 修正后 | 原因 |
|---|---|---|---|---|
| 主页锚点归一 | `identity.py: evaluate_pair` | 仅观测侧 `rstrip("/")` | 两侧都归一 | 尾斜杠差异导致本应合并的记录降级为 review |
| 头衔块边界 | `identity.py: _header_lines/_header_block/extract_positions` | 取开头 12 个 ≤160 字符的行 | 取连续短行（≤80 字符且不以句号收尾），并从正文循环中剔除 | 长简介被整体当成头衔块，产生重复职位 |
| 去重年份条件 | `papers.py: deduplicate` | `overlap≥0.5 or year_gap≤1` | `overlap≥0.5 or (year_gap≤1 and 至少一侧无作者)` | 同名异作者、同年发表的论文被误并 |
| 图表标签截断 | `make_figures.py: _shorten` | 按字符硬切（出现 `for Text-to-SQL with Automatical` 这类断口） | 按词边界截断，回溯过度时退回硬切 | 学术报告图表的可读性 |
| 图 4 覆盖范围 | `make_figures.py: fig_ranking` | 只画前 15 名 | 画全部 25 篇 | 第 8 篇代表作（早期经典约束补入）分数排在第 16 位，截断会使"图上 7 个红柱 ≠ 名单 8 篇" |

## 五、未覆盖与已知风险

1. **真实网络下的 429 处理**只在单元层用异常替身验证了重试与降级路径，未做"额度真的耗尽"的端到端演练（会消耗真实额度，且当天额度已被前序任务用掉）。脚本在额度不足时的行为是：打印 `FetchError` 并停止该数据源的采集，其余来源继续，产物中对应字段留空并标注来源缺失。
2. **arXiv 兜底检索**的成功率受 arXiv API 索引质量影响，2010 年前论文常常 0 命中；已有"标题 overlap ≥0.95 且姓氏有交集"的双重校验防止误配，代价是部分论文拿不到全文（本期 25 篇中 14 篇取得全文）。
3. **同名候选**只靠 OpenAlex 同名检索 + 共同作者补证，若目标学者姓名极常见（如 "Wei Wang"），`review` 队列可能很长；本期 84 个同名候选中全部被判为 `distinct`，未进入人工队列（均有 ID 冲突或机构/方向不符）。
4. 领域标签由规则映射，未做语义聚类；OpenAlex 主题名不规范时（如 `Topic Modeling`）会原样保留，报告已注明。
