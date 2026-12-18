# Phase 3 · 正文定位与引用判读

[阶段总览](../GETTING_STARTED_ZH.md#阶段与代码) · [上一步：自引、全文与作者资料](phase2.md) · [下一步：学者核验与统一导出](phase4.md)

## 当前方案

**先找到能回查的原句，再分别判断用途、研究依赖和态度。** 输入是 Phase 2 每条关系的 PDF 路径、目标书目信息和 Phase 1.5 贡献画像。相同 PDF 引用两篇作品时，分别查找两篇作品的书目和标记。

### 正文定位


1. [PDF 解析器](../../citationclaw/core/pdf_parser.py) 根据标识符、标题、作者和年份寻找参考文献，再按编号或作者年份回找正文标记。优先保留带页码的证据；未找到原句时可尝试同一 PDF 已缓存的解析文本。
3. 对明确位置直接保存 `sentence`、页码、章节、书目及 `evidence_id`。书目存在不代表正文已定位；合引或归属有歧义时要先核对目标。不能把数值数组当作编号引用。

### 引用判读（调用LLM）

[判读逻辑与提示词](../../citationclaw/core/citation_impact.py) 以证据编号关联结果。

首轮提供原句、默认前后各两句的局部窗口、目标贡献与窗口内实体匹配。

明确的位置按批联合判断，只有存疑位置再扩展一次到前后各三句，并补充可用的施引摘要。模型返回判断与简短解释，原句取自定位结果。

| 维度 | 判断依据 | 容易误读的情况 |
|---|---|---|
| 用途 `purpose` | 作者具体做了什么，如方法扩展、资源复用、实验比较或背景综述 | 只把目标方法当基线不等于基于它扩展 |
| 影响 `impact` | 核心依赖为强，实际参与实验、设计或论证为中，仅介绍或评价为弱，证据不足为未知 | 表扬某方法但未使用，仍可为弱 |
| 态度 `sentiment` | 针对目标的明确肯定或批评；客观陈述为中性，归属不清为未决 | 超过基线不自动算负面，实际采用也不自动算正面 |

多个位置汇总时，`Citation_Impact` 取最强可靠位置的影响与主要用途，单独保留正负证据 ID；两者都有时态度为混合。若只有未知证据，不推断为弱影响。自引有可用 PDF 时也能判读，学者核验另行排除。

### 独立复核（防幻觉）

[独立复核模块](../../citationclaw/core/citation_verification.py) 在判读之后再做一遍**不看模型推理过程**的复核：把每一条通过的证据连同 `quote`（原句）、`context`（前后文窗口）、`ref_entry`（参考文献条目）、`citation_key` 和生成的 `claim`（summary 与 purpose/impact/sentiment/contribution）交给独立的模型调用，逐项判断：

- `is_citation`：原句是否确实引用了目标作品（编号、合引、作者年份要指向目标；只出现在参考文献表或只是数字向量不算）。
- `faithful`：生成结论是否忠实于原句与前后文，是否把背景提及写成实际采用、把对别的方法的评价归给目标、补出原文没有的细节或把计划写成已实施。
- 标签是否与行为一致；`purpose`/`impact`/`sentiment`/`contribution` 只能取允许值。

判定分 `pass`（保留）、`revise`（按原文修正 summary/标签，并保留 `original` 供追溯）、`reject`（原句不是引用或严重歪曲，整条丢弃）。模型返回缺项/非法格式时重试一次，仍无效则标记 `unverified` 保留原判并提示待复核，不静默当作通过。

- 复核发生在主流程内：新提取走 `citation_impact.classify(..., verifier=...)`；命中旧缓存时用 `needs_verification()` 检查，就地复核并**回写缓存**，无需手动清缓存。默认开启，可用配置项 `enable_citation_verification=false` 关闭，`citation_verifier_model` 指定复核模型（留空复用 `dashboard_model`/`openai_model`）。
- 复核结果写入每条 `Citation_Descriptions` 的 `verification`（`version` / `status` / `verdict` / `issues` / `reason`，修正时含 `original`）；被驳回的上下文在 `Citation_Evidence` 中标记 `analysis_status=verification_rejected`，并由 `sync_contexts()` 回填。关系上没有留存证据且全部被驳回时，`citing_desc_source=verification_rejected`、`analysis_status=verification_rejected`。
- Phase 3 结束日志与 `stats.verification` 统计 `verified` / `revised` / `rejected` / `unverified` 数量；看板在每条证据上显示“已复核 / 复核修正 / 待复核”标签，全被驳回的关系提示“引用证据未通过独立复核”。

### 从结果追到原句

- `scholar_citing_desc.jsonl`：按 `Citation_Relation_ID` 找关系，`Citation_Descriptions` 是逐位置判断，每条带 `verification` 独立复核结果，`Citation_Impact.strongest_evidence_id` 指向代表位置。
- `scholar_citing_desc.evidence.jsonl`：先按 `relation_id` 找到同一条关系，再按证据 ID 对照 `contexts` 中的原句、窗口、扩展和尝试记录。`location_status` 区分缺 PDF、解析失败、未找到书目、书目歧义、未找到正文和已定位；`analysis_status` 区分未运行、上下文不足、判断失败和完成。
- 修改提示词时可用[离线重判脚本](../../scripts/replay_citation_impact.py) 复用已定位材料。重判不等于重新测量 PDF 定位召回率。



## 原始实现

旧称 Phase 4。下文的模型摘录与逐段复核不再是明确标记的默认路径。

<details>
<summary>展开旧版《初步系统》节选（历史流程，命令及字段以当前方案为准）</summary>

#### 第八步：定位施引正文中对目标作品的引用

phase4_citation_extract.py（旧路径 `../citationclaw/skills/phase4_citation_extract.py`） 按引用关系处理：

```Plain Text
目标作品标题、完整作者列表、年份
施引论文标题、PDF 路径或解析文本
```

目标作品信息优先取当前记录的 `Target_Metadata`。没有可用描述缓存时，`_get_contexts()`（旧路径 `../citationclaw/skills/phase4_citation_extract.py`） 复用 Phase 2 的 PDF 路径：

1. 该关系没有 Phase 2 PDF 路径时，直接标记不可用。

2. 优先在解析缓存的 `full_md` 上定位。

3. 缓存没有定位结果时，从已下载 PDF 提取文字再定位。

##### 具体定位步骤

[core/pdf_parser.py](../../citationclaw/core/pdf_parser.py)，`extract_from_text()`：

1. 找到 `References` 或 `Bibliography` 标题，把正文与参考文献分开。

2. 合并多行参考文献条目。

3. 用目标标题的关键词、第一作者姓氏等，查找目标参考文献的编号。

4. 有作者和年份时，尝试确认作者年份键，包括 `2022a` 之类后缀。

5. 把正文合并成段落，并标上章节。

6. 对每段尝试引用编号、作者年份、标题关键词匹配。

7. 对命中段落保留前后各一个段落。

8. 按段落去重，返回正文候选和参考文献条目。

##### 定位结果

```JSON
{
  "section": "Related Work",
  "text": "含有 Jurgens et al., 2018 的正文段落",
  "source": "pdf",
  "match_type": "direct"
}
```

`match_type` 的含义：

|值|含义|
|---|---|
|`direct`|被引用编号、作者年份或标题词规则命中的正文候选|
|`context`|命中段落前后的上下文|
|`matched_reference`|程序已确定的目标参考条目，附引用键，如 `[33]` 或 `Jurgens, 2018`|
|`ref_entry`|供模型判断的参考条目候选，不是引用正文|
|`llm_candidate`|未直接定位成功，但内容含相关线索的正文候选|

##### 规则没有命中正文时

[core/pdf_parser.py](../../citationclaw/core/pdf_parser.py)，`_build_llm_fallback()`：

1. 保留已匹配的参考条目，或提供可能相关的参考条目。

2. 收集正文中含作者姓氏、引用键或有辨识度标题词的段落。

3. 最多保留前 12 个正文候选。

4. 只有参考条目、没有正文候选时，返回空结果。



#### 第九步：模型摘录与逐段复核

摘录模型逐段阅读候选正文，每个命中段落保留一句代表性原文和一句摘要。一条引用关系可保留多个段落。

##### 摘录模型输入输出

输入包括目标作品和施引论文的标题、带编号的正文候选和参考文献：

```Plain Text
[P2 | 章节名] 正文候选
[P3 | 章节名]★ 规则直接命中的正文候选
[References] 已匹配条目或待确认条目
```

已确认条目和引用键时，使用 `citation_extract_matched.txt`，直接按该引用键摘录；否则用 `citation_extract.txt`，先从参考条目确认引用写法，再在正文候选中摘录。两种模式都只传候选正文，而非完整 PDF。

模型输出：

```JSON
{
  "ref_entry": "目标参考文献条目",
  "items": [
    {
      "paragraph_id": "P3",
      "citation_key": "Jurgens et al., 2018",
      "sentence": "来自施引正文的原句",
      "summary": "一句话说明该段如何引用目标作品"
    }
  ]
}
```

代码和提示词：

- skills/phase4_citation_extract.py（旧路径 `../citationclaw/skills/phase4_citation_extract.py`），`_llm_extract()`。

- [已匹配时的提示词](../../citationclaw/config/prompts/citation_extract_matched.txt)、[引用键待确认时的提示词](../../citationclaw/config/prompts/citation_extract.txt)。



##### 复核如何进行

`★` 只是规则命中的提示。程序先检查原句是否来自对应正文段落，并排除明确错配。例如目标是 `[33]`，原句只引用 `[1]`，就直接拒绝。

```Plain Text
摘录模型返回段落列表
-> 程序检查原句和引用键
-> 同一次模型请求复核通过程序检查的段落
-> 保存通过复核的段落，拒绝或明确漏摘的段落可重试
```

复核逐段判断条目和引用归属、摘要是否准确，并分别给出**引用用途**和**态度**。用途包括方法采用、方法扩展、资源复用、实验比较等；态度分正面、中性和负面。采用不等于正面，比较不等于负面。

只保存明确返回 `accept` 且字段有效的段落。最多进行三轮摘录，已通过的段落不重做。完整列表存入 `Citation_Descriptions`，表格中的 `Citing_Description` 是拼接后的展示文本。



提示词：[citation_review.txt](../../citationclaw/config/prompts/citation_review.txt)。



##### 摘录失败

保存状态

|`citing_desc_source`|表示什么|
|---|---|
|`pdf`|从 PDF 候选中产生了描述|
|`cache`|复用已有描述|
|`unavailable`|本轮没有可用 PDF 路径|
|`pdf_no_context`|没有找到或接受有效引用描述|
|`pdf_parse_failed`|引用定位阶段出现解析异常|
|`llm_failed`|摘录模型调用失败|

</details>
