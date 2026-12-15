# `fetch_citations`：在已有清单模式下采集施引

[工具索引](README.md)

**何时调用：** 已有作品清单模式，为指定作品采集或补采施引。自然语言逐篇模式不单独提供这个工具，由 [`start_work`](start_work.md) 调用同一采集能力。

**输入：** `target_ids` 为至少一个已知作品 ID；可选 `limit` 控制每篇新增采集量。

**怎么做：** 用当前索引采集施引元数据，计算候选特征和候选摘要，保留已知关系和采集限制。该工具不下载全文、不决定哪篇精读。

**输出：** `results`、`excluded_self`、`issues`、`summaries`、候选预览 `sample`。预览不是完整的施引列表。

**代码：** [`Runtime.fetch()`](../../citationclaw/agent/runtime.py)、[索引采集](../../citationclaw/app/investigation_tools.py)。

## 拿到哪些数据

| 索引 | 怎么查 | 索引本身带来的引用信息 |
|---|---|---|
| OpenAlex | `/works` 里的 `cites:<作品 ID>`，按游标翻页。 | 标题、摘要、年份、DOI、被引量、作者及机构、发表场所、公开全文位置和可能的内容标志。引用关系没有 `contexts` 或 `intents`，不能据此判读。 |
| Semantic Scholar | 查目标论文的 citations，用 offset 翻页。 | 除施引论文元数据，还保留关系自带的 `contexts`、`intents` 和 `isInfluential`。它们可用于选材，不替代本系统定位的原文。 |

程序每页最多请求 100 条，去掉缺标题、缺索引 ID 和重复的项；保留分页记录。补采继续使用上次的游标或 offset，按已收集 ID 去重，而不是重查第一页。达到用户条数、索引末尾、请求预算或超时，分别记录结束原因；已经拿到的页照常保留。

由共享的候选准备步骤过滤自引和施引年份、读取名录并计算标题/摘要特征。`sample` 只返回最多 12 条未读关系预览，多作品时交替取样；完整集合留在运行状态内。`paper*_citing.jsonl` 存可供下一步读取的记录，同名 `.openalex.json` / `.s2.json` 存索引请求的页与采集状态。共享特征里的贡献提取会用模型，但分页和去重无模型参与，见 [`start_work`](start_work.md)。

**代码：** [索引分页与落盘](../../citationclaw/skills/phase1_citation_fetch.py)、[OpenAlex 字段解析](../../citationclaw/core/openalex_client.py)。
