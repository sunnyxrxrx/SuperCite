# Phase 2 · 自引、全文与作者资料

[阶段总览](../GETTING_STARTED_ZH.md#阶段与代码) · [上一步：代表作与精读预算](phase1-5.md) · [下一步：正文定位与引用判读](phase3.md)

## 当前方案

**每条关系独立判断自引，同一篇施引论文共享全文和作者资料。** 默认读 `phase1_5/collections.json` 所列的筛选结果；跳过规划时直接读 Phase 1 原始结果。

### 从关系到文档，再回到关系

1. [元数据技能](../../citationclaw/skills/phase2_metadata.py) 通过 [PipelineAdapter](../../citationclaw/core/pipeline_adapter.py) 展开记录。优先复用采集时的论文资料，缺失时再查缓存或补查。保留目标信息、施引信息和 `relation_id`，写入 `phase2_metadata.jsonl`。
2. [自引检测](../../citationclaw/core/self_citation.py) 比较双方全部作者。先规范化全名和词序，再按姓、名、缩写及中文姓名规则匹配。任意一对匹配即标注自引。复查 `self_citation.method`、`matched_pair` 可以辨别同名误判。作者缺失时没有检出重叠，也不能据此证明完全独立。
3. [PDF 与作者技能](../../citationclaw/skills/phase2_pdf_authors.py) 按[文档键](../../citationclaw/core/citation_identity.py) 分组。只要组内有非自引关系，就选一个代表下载并复用解析结果；全部自引的组跳过下载。已有链接、缓存和备用来源的处理见 [PDFDownloader](../../citationclaw/core/pdf_downloader.py)。
4. 提取 PDF 署名和机构，与索引作者[比对合并](../../citationclaw/core/affiliation_validator.py)，按需补查缺失资料，再按原关系回填。`phase2_pdf_authors.jsonl` 保存 `pdf_path`、`metadata`、`api_authors_snapshot` 和 `pdf_authors_snapshot` 等字段，下一步按关系查正文。

### 为什么规划后还有自引

例如 A 和 B 都是俞凯的作品，施引论文 C 没有俞凯，但与 A 共享另一位作者。Phase 1.5 只排除目标学者 ID 明确出现的关系，所以 C 可以入选。这里会把 C → A 标为自引，C → B 仍可为非自引。两条关系共享 C 的 PDF，Phase 4 只从非自引关系调查学者。

排错时先比较两份 JSONL 的关系 ID 与顺序，再按文档统计 `pdf_path`。一份 PDF 缺失可能同时影响多条关系，不能把缺失关系数当作下载失败篇数。



## 原始实现


<details>
<summary>展开旧版《初步系统》节选（历史流程，命令及字段以当前方案为准）</summary>

#### 第五步：整理元数据与标注自引（phase2）

这一步由 [phase2_metadata.py](../../citationclaw/skills/phase2_metadata.py) 执行。[TaskExecutor](../../citationclaw/app/task_executor.py) 负责串联 Phase 2/3。

- [core/pipeline_adapter.py](../../citationclaw/core/pipeline_adapter.py)，`flatten_phase1_line()`、`flatten_phase1_file()` 将分页结果展开

- 施引元数据先用 Phase 1 随记录提供的字段，再读本地缓存。两者都没有时，才走结构化作者接口或由 [MetadataCollector.collect()](../../citationclaw/core/metadata_collector.py) 补查。S2 主线通常直接复用 Phase 1 的结果。

- [SelfCitationDetector.check()](../../citationclaw/core/self_citation.py) 比较目标作品和施引论文的作者列表，任意一对作者匹配就标为自引。主要匹配方法：

    1. 规范化后的完整姓名匹配。

    2. 姓氏和名字/首字母匹配。

    3. 中文姓名与部分中英文混合名字的规则。

    **缩写、同名或中文名字规则仍可能产生误判。**



#### 第六步：下载并解析施引 PDF（phase2）

##### 准备下载内容

同一篇施引论文可以同时引用目标学者的两篇代表作：

```Plain Text
目标作品 A <- 施引论文 C
目标作品 B <- 施引论文 C
```

这是 1 篇施引论文、2 条引用关系。程序按施引论文分组，共享下载、解析和 PDF 作者抽取；正文引用则按 A、B 分别定位。[citation_identity.py](../../citationclaw/core/citation_identity.py) 提供分组键，[phase2_pdf_authors.py](../../citationclaw/skills/phase2_pdf_authors.py) 负责分组下载。

如果同一施引论文的全部关系都是自引，主流程默认跳过下载。如果其中至少有一条非自引关系需要阅读，可以下载一份 PDF，再映射回相关记录。

##### PDF 下载

[PDFDownloader.download()](../../citationclaw/core/pdf_downloader.py) 依次尝试：

1. 本地 PDF 缓存。

2. 当前 S2 路线优先尝试公开 ACL / arXiv 地址。

3. 已有开放 PDF 地址、CVF 等公开来源。

4. S2 补查开放 PDF。

5. 已有链接未成功且没有有效 arXiv ID 时，用**施引论文标题**查询 arXiv。标题和第一作者匹配、候选唯一时下载，成功后标记 `arxiv_title`。[匹配实现](../../citationclaw/core/arxiv_client.py)

6. 再尝试 DBLP、已知 arXiv ID、论文链接、DOI 和 Unpaywall 等来源。配置了 CDP 时可尝试浏览器下载。

标题补查发生在下载阶段，和前面的元数据补查独立。下载成功后检查 PDF 文件头和大小，再写入缓存。学者调查路线不使用 ScraperAPI。



##### 下载失败

S2 主线首次下载每篇最多 120 秒。有临时失败记录时可补试一轮。结构化失败原因导出为 `PDF_Failure_Reasons`，其中 `arxiv_title_search` 记录查找失败，`arxiv_title` 记录匹配后的下载失败。整篇下载超时目前只写日志，不会单独触发补试。



##### PDF 转文字

- [core/pdf_mineru_parser.py](../../citationclaw/core/pdf_mineru_parser.py)，`parse_pymupdf()`。

- [core/pdf_mineru_parser.py](../../citationclaw/core/pdf_mineru_parser.py)，`_parse_pymupdf()`。

选择显式 PyMuPDF 路线：

```Plain Text
PDF
-> PyMuPDF 逐页 get_text()
-> 拼接全文
-> 保存 full.md
-> 提取用于作者抽取的首页文本块
```

它可以复用已有解析缓存。

注意：显式 PyMuPDF 分支对大于 100 MB 或超过 200 页的文件有跳过条件；扫描件、双栏乱序、公式、表格和换行都可能影响提取文字。



