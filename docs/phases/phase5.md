# Phase 5 · 报告与证据回查

[阶段总览](../GETTING_STARTED_ZH.md#阶段与代码) · [上一步：学者核验与统一导出](phase4.md)

## 当前方案

**先展示可核对的发现，再允许读者追到具体论文、原句和荣誉来源。** 打开结果目录的 `scholar_dashboard.html` 即可离线查看；访问外部证据需要联网。

| 页面 | 回答的问题 | 核对方法 |
|---|---|---|
| 调查概览 | 哪些发现值得先看？ | 从研究依赖、学者参与、跨作品引用等案例跳到原句或学者档案。案例是选例，不是全部结果 |
| 代表作品 | 为什么选这篇？ | 展开查看贡献概括、入选理由、非自引影响分布和用途；再进入全部关系 |
| 知名学者 | 哪些署名作者通过核验？ | 看身份依据、荣誉年份和来源；按作者去重，待确认者不计入 |
| 引用证据 | 施引论文具体如何使用目标作？ | 筛选目标和关系，展开逐处判断，核对原句、上下文和页码 |
| 统计与图谱 | 样本分布和关联如何？ | 论文分布按独立施引论文统计，含自引；机构和地域取第一作者。图中连线表示署名参与 |

### 从导出到页面

[报告技能](../../citationclaw/skills/phase5_report.py) 调用 [dashboard_generator.py](../../citationclaw/core/dashboard_generator.py)。新格式结合导出表及同目录 `scholar_results.json`，由 [scholar_dashboard.py](../../citationclaw/core/scholar_dashboard.py) 聚合已有判断并填充 [HTML 模板](../../citationclaw/templates/investigation/report.html)，不再为生成这些案例重新调用模型。旧表可能进入兼容模板，复查时保留同目录的 JSON。

[命令行脚本](../../scripts/run_scholar_pipeline.py) 补充调查范围并按配置注入用量。`--no-token-panel` 隐藏面板，仍可查 `token_usage.json`。模型计量来自实际返回的 usage，缓存命中不新增调用。报告配套分析文件为 `scholar_dashboard.analysis.json`。

### 为什么数字对不上

一篇施引论文引用两篇代表作，分别有三处和一处引用，即 **1 篇论文、2 条关系、4 个位置**。同一位已核验作者出现在两条关系里，也只算 1 人。作品页的非自引统计和包含自引的全样本统计不能直接相加。排查时用 `Citation_Relation_ID` 对齐 JSON，再用 `evidence_id` 查 Phase 3 的原句。

## 变更记录

- `a3636db`：概览优先呈现案例，作品、学者和原句可以互相回查，结构化结果直接驱动报告。
- `190eeef`：接入用量计量，运行成本与学术证据分开查看。
- `22a723c`：补充学者层级和统计展示。下方旧版说明保留早期导表和分析方式。


## 原始实现

下文包含旧版结果目录和缓存说明，主要用于解读历史运行。

<details>
<summary>展开旧版《初步系统》节选（历史流程，命令及字段以当前方案为准）</summary>

#### 第十步：导出和生成报告

##### 报告生成

`ReportGenerateSkill` 调用 `DashboardGenerator.generate()`，读取最终表格和本轮所选作品。报告主线分三步：

1. **逐篇分析。** 按目标作品分组，分别统计施引关系、PDF 覆盖和已复核段落。逐篇调用模型，用该作品的正文证据归纳引用用途。
2. **统一分主题。** 把全部目标作品一次交给模型，由它按主要研究任务分组和命名。每篇归入一个主题；个别归属不清的作品单列，整次分组无结果时使用标题规则。
3. **逐主题概括。** 给模型组内各作品及其 S2 被引数、本轮样本量和可用正文证据。概括目标作品被用来做什么，例如「作为某类方法的比较基线」，不逐条复述施引论文。

主题先展示作品数、S2 被引合计、代表作及案例涉及作品，再展示用途概括和逐篇分析。没有合格主题概括的放在末尾折叠，保留逐篇证据。S2 被引合计是各作品被引数相加，本轮用途统计按已复核段落计数。

重要作者、年份、机构、地理分布和旧版跨作品总览作为补充。报告同时标注调查范围、选作依据和本轮关系数。

代码：

- [phase5_report.py](../../citationclaw/skills/phase5_report.py)，`ReportGenerateSkill`。

- [dashboard_generator.py](../../citationclaw/core/dashboard_generator.py)，`generate()`。

- [work_citation_report.py](../../citationclaw/core/work_citation_report.py)，逐作品分析、主题分析和证据链接。

- [run_scholar_pipeline.py](../../scripts/run_scholar_pipeline.py)，`add_scope_to_report()`。



##### 报告证据

```Plain Text
逐作品或主题的用途结论
-> 点击证据编号
-> 查看施引论文、章节、摘要和原句
-> 通过证据 JSONL 回查正文候选和 PDF 路径
```

程序核对证据编号属于当前作品或主题，并检查用途标签一致。单篇没有合格概括时，直接展示已复核段落。重要作者荣誉另行展示，目前不保存逐项官方证明。



#### 运行结果

|文件|用来回答什么问题|
|---|---|
|`publications.json`|取得了哪些目标作者作品|
|`selected_publications.json`|本轮调查哪些作品，为什么选择|
|`paperN_citing.jsonl`|第 N 篇目标作品取得了哪些施引论文|
|`paperN_citing.s2.json`|查询范围、分页状态及原始 S2 响应|
|`phase2_metadata.jsonl`|整理后的施引关系、元数据和自引标记|
|`phase2_pdf_authors.jsonl`|PDF 路径、PDF 作者和合并后的作者资料|
|`merged_authors.jsonl`|重要作者调查后待导出的记录|
|`scholar_author_debug.json`|作者资料整理阶段的调试快照|
|`scholar_results.xlsx`|引用描述回填前的初步结果|
|`scholar_results_with_citing_desc.xlsx`|最终可审阅关系表|
|`scholar_results.json`|最终机器可读关系记录|
|`scholar_citing_desc.jsonl`|Phase 4 逐条处理结果|
|`scholar_citing_desc.evidence.jsonl`|正文候选 `contexts`、复核段落 `paragraphs`、S2 摘录 `s2_contexts`|
|`scholar_dashboard.html`|展示报告|
|`scholar_dashboard.analysis.json`|逐作品分析 `work_analyses` 和主题分析 `topic_analyses`|
|`run_manifest.json`|运行范围、数量、成功率和错误|
|`run.log`|实际执行过程和接口错误|

#### 缓存和复跑

|缓存|主要内容|代码|
|---|---|---|
|PDF 文件缓存|下载的 PDF 和来源标记|`PDFDownloader._cache_path()`|
|PDF 解析缓存|全文、解析元数据、PDF 作者结果|`PDFParseCache`、`MinerUParser._load_cached()`|
|元数据缓存|论文数据库资料|`MetadataCache`|
|作者调查缓存|某施引论文的重要作者结果|`ScholarSearchCache`|
|引用描述缓存|某目标作品与某施引论文的描述及可选候选证据|`CitingDescriptionCache`|

引用描述按「目标作品 ID + 施引论文 ID」隔离，同一施引论文引用不同作品时各存一份描述。复跑默认复用共享缓存，也可以把下游缓存隔离到本轮目录；施引查询从头执行。

</details>
