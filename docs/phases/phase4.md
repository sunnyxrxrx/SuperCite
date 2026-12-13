# Phase 4 · 学者核验与统一导出

[阶段总览](../GETTING_STARTED_ZH.md#阶段与代码) · [上一步：正文定位与引用判读](phase3.md) · [下一步：报告与证据回查](phase5.md)

## 当前方案

**核验参与施引论文的作者是谁、拥有什么荣誉。** 正文态度属于整篇论文，不能从共同署名推断某位学者亲自表达了评价。

### 决定调查谁

[候选选择与回填](../../citationclaw/core/scholar_investigation.py) 按关系 ID 对齐 Phase 2 作者和 Phase 3 判断。默认开启引用判读时，按以下顺序处理：

| 关系信号 | 哪些作者可以触发调查 |
|---|---|
| 自引 | 跳过 |
| 强影响 | 名录直接匹配或 h-index ≥ 40，优先调查 |
| 中影响、存在可靠正负评价，或影响已知的局限讨论 | 名录直接匹配或 h-index ≥ 40 |
| 其余弱影响 | 只查名录直接匹配者 |
| 无足够正文证据 | 不单独触发调查 |

阈值见[学者规则](../../citationclaw/config/rules/scholar_tiers.yaml)。直接匹配包括姓名和标识符；仅姓名命中不能证明身份。例如“弱影响、明确正面”按评价进入第二档，不受普通弱影响限制。

同一作者优先按索引 ID 或 ORCID 配合姓名分组，缺标识时参考姓名与机构；缺乏区分依据则按关系和署名位置隔离。冲突署名拆开处理。按组中最高优先级选代表论文，一次核验可回填其他兼容的非自引署名，所以没有正文的关系也可能显示已核验作者。

### 决定谁能计入报告（调用LLM）

名录中已经核实、荣誉在允许范围内且有来源链接的匹配可以直接采用。（这里不需要LLM）

其余候选交给[在线核验](../../citationclaw/core/scholar_verification.py)，结合姓名、机构、论文和标识符区分同名者，分别检查身份与荣誉依据。允许可追溯的官方搜索摘要；仅有模型陈述或很高的 h-index 不够。

- `verified`：身份和至少一项荣誉均有证据，计入正式统计。荣誉年份可能晚于论文发表。
- `pending`：尚待确认，单列在 `Pending_Scholars`。`rejected`、`not_found`、`search_failed` 分别表示排除候选、未找到依据和请求失败，均不计入。

### 排错与导出

先读 `phase4/verification_review.md` 和 `stats.json`；某人未出现时，依次查 `candidates.jsonl` 的触发条件、`scholar_profiles.jsonl` 的结论、`search_evidence.jsonl` 的联网依据。缓存或名录直接确认无需产生新搜索。

[导出技能](../../citationclaw/skills/phase4_export.py) 和 [ResultExporter](../../citationclaw/core/exporter.py) 将 `merged_authors.jsonl` 转为 `scholar_results.json` 和 `scholar_results_with_citing_desc.xlsx`。结构化已核验名单沿用字段 `Formated Renowned Scholar`。Excel 方便筛选，完整 `Citation_Evidence` 请查 JSON。


## 原始实现

旧称 Phase 3。下文先查作者、初步导出再回填的顺序已停用。

<details>
<summary>展开旧版《初步系统》节选（历史流程，命令及字段以当前方案为准）</summary>

#### 第七步（续）：调查重要身份

##### 筛选重要作者

从这里进入 Phase 3 重要作者调查（旧路径 `../citationclaw/skills/phase3_scholar_assess.py`）。

代码与规则：

- [core/scholar_prefilter.py](../../citationclaw/core/scholar_prefilter.py)，`is_candidate()`。

- [config/rules/scholar_tiers.yaml](../../citationclaw/config/rules/scholar_tiers.yaml)。

- [config/rules/institutions.yaml](../../citationclaw/config/rules/institutions.yaml)。

规则满足任意一项即可成为候选：

```Plain Text
h-index >= 20
或总引用量 >= 3000
或机构名称匹配预设重要大学/企业名单
```

##### 重要作者模型具体做什么

- [core/scholar_search_agent.py](../../citationclaw/core/scholar_search_agent.py)，`search_paper_authors()`。

- [core/http_utils.py](../../citationclaw/core/http_utils.py)，`deepseek_request_options()`。

- [core/scholar_search_cache.py](../../citationclaw/core/scholar_search_cache.py)，作者调查结果缓存。

含候选作者的非自引论文进入 `ScholarSearchAgent.search_paper_authors()`。模型输入包括施引标题、作者名字、机构、国家、h-index、总引用量等。提示词要求结合网络搜索判断院士、Fellow、重大奖项、国家级人才、企业领导等身份。

当前 DeepSeek 传输代码只在匹配官方地址及相应模型时加入原生搜索工具选项。




#### 第十步：导出和生成报告

##### 初步导出

作者和 PDF 阶段结束后，先产生初步 JSON/Excel。

```Plain Text
初步作者资料
-> scholar_results.xlsx / scholar_results.json
-> Phase 4 引用描述
-> scholar_results_with_citing_desc.xlsx
-> 更新后的 scholar_results.json
```

代码：

- [exporter.py](../../citationclaw/core/exporter.py)，`ResultExporter.export()`。

- [task_executor.py](../../citationclaw/app/task_executor.py)，按引用关系回填描述。

</details>
