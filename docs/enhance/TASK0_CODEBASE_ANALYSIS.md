# TASK 0　CitationClaw 代码库分析报告

> 目标人物：俞凯（Kai Yu），上海交通大学计算机学院特聘教授，X-LANCE Lab 负责人
> 分析范围：`D:\Area_Gurking\work_file\CitationClaw`（v2.0.0，CC-BY-NC-4.0）
> 分析方式：静态阅读 + 实际运行验证（TASK1/TASK2 的产物即由本报告所列复用路径产出）
> 结论口径：只说明"复用什么、在哪儿接、哪些不许动"，不重复描述已有功能的实现细节。

---

## 1. 现有架构：五阶段流水线

Baseline 把"一个学者 → 一份 HTML 画像报告"拆成五个阶段，阶段产物全部落在 `data/scholar-result-<时间戳>/` 下：

| 阶段 | 模块 | 产物 | 对本次任务的可用性 |
|---|---|---|---|
| phase0 作者消歧 | `core/author_disambiguation.py` + `scripts/s2and_worker.py` | 消歧后的作者簇 | **不可直接用**：s2and 面向"一批施引论文的署名"，输入是论文作者表；本任务输入是"单一目标学者的候选身份记录"，语义不同 |
| phase1 施引抓取 | `core/openalex_client.py`、`skills/phase1_citation_fetch.py` | 施引论文列表 | **可直接复用**：OpenAlex 作者作品、施引分页已在跑通 |
| phase2 元数据/PDF 作者 | `core/metadata_collector.py`、`core/pdf_author_extractor.py` | 论文元数据、PDF 作者 | 元数据可复用；PDF 作者抽取与本任务无关 |
| phase3 知名学者评估 | `skills/phase3_scholar_assess.py` | 施引方学者分级 | **可复用其分级思路**，但它是"评估施引者"，本任务是"评估目标学者本人"，两者输出结构不同 |
| phase4 引用意图提取 | `skills/phase4_citation_extract.py` | `scholar_citing_desc.jsonl`（段落级引用证据 + 用途分类） | **最高价值复用点**：这是"后续研究影响"维度的唯一可靠证据源 |
| phase5 报告 | `core/dashboard_generator.py` | `scholar_dashboard.html` | 不复用其模板，但其"每结论带来源"的呈现方式沿用 |

支撑层可复用的还有：`core/author_name_utils.py`（`names_match`、`name_keys`、`split_name_parts`，已能处理缩写、全大写、WoS 格式）、`core/http_utils.py`（重试与会话）、`core/metadata_cache.py` / `phase1_cache.py`（落盘缓存）、`core/s2_client.py`（S2 作者/论文批量接口）、`core/arxiv_client.py`。

## 2. 复用清单（实际调用的）

| 需求 | 复用对象 | 复用方式 |
|---|---|---|
| 作者与作品集 | `OpenAlexClient` 的 catalog 端点语义 | 在 `enhance/sources.py` 重写为同步版 `OpenAlexSource`（原客户端是 `async`，且与 playwright 会话耦合，直接在脚本里跑会拖入浏览器依赖） |
| 姓名匹配 | `core/author_name_utils.names_match` | **直接 import 调用**，不重写姓名归一化 |
| 施引证据 | Baseline 的 `scholar_citing_desc.jsonl` | 只读解析（`enhance/evidence.load_citing_evidence`），不重新抓取 |
| 缓存 | Baseline 的"按 key 落盘"做法 | 新建 `enhance/net.HttpCache`，键为 URL+params 的 sha256，只缓存成功响应——Baseline 的 `metadata_cache` 键结构绑定业务对象，不通用 |
| 报告风格 | `dashboard_generator` 的来源标注惯例 | 自写 `enhance/reports.py`，每条结论附 `sources` |

## 3. 已知问题（阅读中发现，未擅自修改）

| 编号 | 问题 | 影响 | 处理 |
|---|---|---|---|
| P1 | `scripts/setup_deepseek.py` 的 `read_credentials` 只认已知标签，`api` 文件里出现 `OPENALEX_API_KEY` 时抛 `ValueError: Unknown credential label` | 配置脚本直接失败，用户被迫手改 | **未改**（属 Baseline 脚本，改动需回归它对 deepseek 配置的既有行为）。绕行方案：`enhance/net.resolve_secret` 自行读 `api` 文件，进程环境变量优先，已验证生效 |
| P2 | `OPENALEX_API_KEY` 在 session/User/Machine 三级环境变量中均为空 | 匿名额度 1000 credits/天，大批量抓取会被 429 拦 | 已实现退避重试与"额度耗尽即降级"；**持久化需用户执行**，不由脚本代写环境变量 |
| P3 | OpenAlex 2025 起按额度计费，`per-page` 与 `cursor` 组合取数成本随页数线性增长 | 约 470 篇作品 ≈ 10 页，成本可接受；盲目 `--max-works 5000` 会烧额度 | 脚本设默认上限并打印实际消耗页数 |
| P4 | DBLP 全站启用 Anubis bot 挑战，返回 403/JS 挑战页 | 无法作为 venue 校验源 | 弃用，venue 层级改由 OpenAlex `primary_location.source.type` + DOI 前缀推断 |
| P5 | arXiv API 的 `ti:` 精确检索对 2010 年前论文长期 0 命中，且标题相近时会把别的论文当成本文 | 会把错误 PDF 当成本人全文，进而"抽取出"不存在的贡献句 | `ArxivSource.find_pdf` 要求标题 overlap ≥ 0.95 **且**作者姓氏有交集，否则返回空串（曾实测纠正一次误配：`2004.14693`） |
| P6 | Baseline phase0 的消歧结果以"施引论文署名"为单位，同一人在不同论文里可能被切成多个簇 | 直接拿来统计"人物数量"会虚高 | 本任务不在 phase0 上改，另建 `enhance/identity.py` 的实体合并层，二者互不影响 |
| P7 | `pyproject.toml` 的 `dependencies` 未声明 matplotlib / numpy | 新脚本依赖环境里已有的包 | **未改 dependencies**（避免触发 `pip install -e .` 重装与版本冲突），在 README 的运行说明中列为可选依赖 |

## 4. 新功能接入位置

新增代码**全部**放在两个独立位置，不修改 Baseline 任何文件：

```
citationclaw/enhance/          新增包（不改动同级的 core/ skills/ app/）
├── __init__.py                SCHEMA_VERSION = "1.0"
├── net.py                     HTTP 访问层：缓存、退避、额度降级、密钥解析
├── sources.py                 数据源适配器：OpenAlex / ORCID / 主页 / arXiv / S2
├── identity.py                TASK1：身份消歧、职位与荣誉抽取、S/A/B/C 分级
├── papers.py                  TASK2：版本去重、六路候选池、100 分评分、MMR 选样
├── evidence.py                全文与施引证据（只读 Baseline 产物）
└── reports.py                 身份核验报告、选样报告渲染

scripts/
├── run_identity_resolution.py TASK1 CLI → identity 四个交付文件
├── run_paper_evaluation.py    TASK2 CLI → papers 五个交付文件 + figure_data.json
├── make_figures.py            TASK3 六张图 + 图册
└── make_report.py             TASK3 图表解读报告（HTML + Markdown）
```

接入点选在 `citationclaw/enhance/` 而非改造 `skills/` 的理由：Baseline 的 `skills/` 由 `registry.py` 统一注册、按阶段顺序执行、共享 `runtime.py` 的上下文对象。把新能力塞进 phase 序列会改变既有流水线的执行路径与产物结构，破坏 Baseline 的可复现性；独立包则可以用一条命令单独跑，且 Baseline 的 `python scripts/run_scholar.py` 完全不受影响（TASK4 的回归测试即验证这一点）。

## 5. 不应修改的文件

| 文件 | 原因 |
|---|---|
| `citationclaw/skills/phase0..phase5*.py` | 五阶段契约，改一处会连带影响 `registry.py`、`runtime.py`、`pipeline_records.py` 与既有测试 |
| `citationclaw/core/author_disambiguation.py`、`scripts/s2and_worker.py` | s2and 依赖预训练模型与特征文件，改动会破坏 `setup_s2and_assets.py` 的资产校验 |
| `citationclaw/core/openalex_client.py` | 额度计费逻辑与错误分类（429/403）已被多个 phase 依赖，异步语义不宜混入同步脚本 |
| `citationclaw/app/**`、`static/`、`templates/` | Web 层与本次两个模块无关 |
| `pyproject.toml` 的 `dependencies` | 见 P7 |
| `LICENSE`、版权头 | 交付要求保留 |

允许的最小改动只有两处，都是新增而非修改：`.gitignore` 补新产物目录、`README.md` 追加使用说明。

## 6. 与任务要求的对应关系

| 任务要求 | 落点 |
|---|---|
| TASK1.1 身份消歧（禁止仅凭姓名相似） | `identity.evaluate_pair`：锚点（ORCID/OpenAlex ID/主页）即合并；无锚点时 score≥0.62 且≥2 项非姓名信号；姓名单项权重上限 0.10；硬冲突直接判为不同人 |
| TASK1.2 职位/荣誉核验 | `identity.extract_positions` + `detect_position_conflicts`，每条记录含 `title/institution/category/status/start_year/end_year/source_url/verification_time/confidence` |
| TASK1.3 S/A/B/C 分级 | `identity.classify_tier`，规则表驱动，**不使用引用量**，每条依据带来源 |
| TASK2.2 多路候选集 | `papers.build_candidate_pool` 六条路径取并集（总引/年均/归一化/近四年/venue/持续被引），非"Top30 截断" |
| TASK2.3 100 分多维评分 | `papers.score_paper`，六维权重 25/20/20/15/10/10，每维含 `score/basis/evidence/sources/status`；引用量三兄弟合成为单一复合指标 |
| TASK2.4 聚类 + MMR | `papers.select_representative_papers`，λ=0.7，同方向上限 2，触发上限则逐步放宽并记录 |
| TASK3 六张图 + 报告 | `scripts/make_figures.py`、`scripts/make_report.py` |
| TASK4 九项测试 | `D:\Area_Gurking\work_file\CitationClaw分析\test\`（pytest，独立于 Baseline 的 `test/`） |
| TASK5 分支交付 | `gedit` 分支，新代码在独立目录，凭据文件永不入库 |

## 7. 数据口径与可复现性

- 一次完整 TASK2 运行会消耗 OpenAlex 额度约 12–15 次请求（作者 1 + 作品 10 + 候选检索若干），PDF 下载走各自站点的开放链接，不走 OpenAlex。
- `enhance/net.HttpCache` 默认落在 `<--out>/cache`（实际运行即 `CitationClaw分析/output/papers/cache`），重复运行不重复请求；清空该目录即可强制重抓。
- 引用数值随 OpenAlex 快照漂移，任何"分数"都不应在跨时间点之间做绝对比较；报告中的分数仅在同一批次内有意义。
