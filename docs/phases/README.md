# Agent 工具文档

这个目录按工具组织，不按 Phase 编号组织。每个工具有自己的输入、实现、输出和代码位置。要看工具之间怎么衔接，先读 [系统主线](../GETTING_STARTED_ZH.md)。

| 工具 | 作用 |
|---|---|
| [`discover_scholar`](discover_scholar.md) | 找学者的候选作品 |
| [`inspect_candidates`](inspect_candidates.md) | 查看和比较已有候选 |
| [`plan_investigation`](plan_investigation.md) | 选择代表作并预留首轮预算 |
| [`start_work`](start_work.md) | 开始或回访一篇代表作，采集并排序施引 |
| [`investigate_papers`](investigate_papers.md) | 按队列精读，或尝试同一施引的公开版本 |
| [`inspect_evidence`](inspect_evidence.md) | 回查已有原文或作者档案 |
| [`review_evidence`](review_evidence.md) | 重新判读一处引用 |
| [`verify_scholars`](verify_scholars.md) | 核验施引论文的署名作者 |
| [`close_work`](close_work.md) | 关闭当前代表作 |
| [`finish_investigation`](finish_investigation.md) | 提交停止原因和未决目标 |
| [`fetch_citations`](fetch_citations.md) | 已有清单模式：采集指定作品的施引 |
| [`update_queue`](update_queue.md) | 已有清单模式：替换待精读队列 |

## 共用接口

每次动作是 `tool` 和 `arguments`。所有工具必填 `reason`，按场景可用 `goal_ids`、`expected_gain` 等共享字段。完整定义见 [`state.py`](../../citationclaw/agent/state.py)，每轮提供给模型的字段见 [`Model.tool_schemas()`](../../citationclaw/agent/decision.py) 与运行看板 `investigation.html`。

| ID | 含义 | 示例 |
|---|---|---|
| 作品 ID | 候选池里的目标作品 | `W4392904491` |
| 引用关系 ID | 一篇施引论文引用某篇目标作品 | `openalex:W4392904491::openalex:W4409348103` |
| 原文证据 ID | 某个精读批次里的一处正文引用 | `openalex:W4392904491::openalex:W4409348103@batch-006:E001` |
| 作者候选键 | 需核验的署名作者 | `eligible_authors` 或 `work_scope.scholar_verification` 中的 `key` |

工具的实际执行参数、返回和进展保存在 `agent/events.jsonl`。

## 哪些工具内部还会用模型

主 Agent 只有一套决策循环，由 `Supervisor` 管理任务、证据和预算。工具内部可以有自己的模型请求、重试和并发，但**不会另起一个同样能选代表作、调工具和决定停机的子 Agent**。具体区别如下：

| 内部任务 | 模型收到什么 | 模型做什么、程序做什么 |
|---|---|---|
| 作品方向筛选 | 方向、标题、索引主题；不确定时再给摘要 | LLM 打相关性标签。署名、机构、年份和 ID 匹配由程序执行。 |
| 目标作品贡献提取 | 目标作品的标题和摘要 | LLM 提取短摘要和最多三个贡献；程序检查名字有原文依据。SPECTER2 在本地编码标题和摘要，程序计算相似度及排序。 |
| PDF 作者资料和引用判读 | PDF 首页面块；或程序已经定位的引句与相邻原文 | 两种独立调用。前者提取署名和机构，后者判断句子用途、影响和态度；都不负责选下一篇。 |
| 署名核验 | 作者、所在施引论文、机构、ORCID 和本地名录线索 | 搜索模型可使用服务端联网搜索；程序读取实际返回的搜索来源、复核归属，再决定可否入报告。 |
| 停止后报告综合 | 逐篇已确认的引句、上下文、来源 ID | LLM 写归纳，程序校验引用 ID 并生成报告；这不是一个继续调查的子 Agent。 |

仅回查证据、查询已有候选、替换队列、关闭作品，不需要工具内部再调用模型。外层选择这些动作时仍可能调用主模型。
