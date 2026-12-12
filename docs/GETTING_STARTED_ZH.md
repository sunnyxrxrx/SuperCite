# 初步系统

目前主线是：

```Plain Text
获取已核对的作者作品，或经 S2AND 分组并人工确认作品归属（可选 Phase 0）
-> 从确认范围内按引用量选择代表作
-> 为每篇代表作查找施引论文（Phase 1）
-> 整理元数据、标注自引、下载解析 PDF、补充作者和机构（Phase 2）
-> 调查重要施引作者，导出初步结果（Phase 3）
-> 按引用关系定位正文，逐段摘录并复核用途和态度（Phase 4）
-> 逐篇分析目标作品，再按研究主题综合并生成报告（Phase 5）
```

这里有三个对象，后面始终使用相同名称：

|名称|是什么|例子|
|---|---|---|
|目标学者|要调查的人|David Jurgens|
|目标作品|目标学者的一篇被调查论文|Citation Frames 论文|
|施引论文|参考文献中引用了目标作品的论文|某篇使用 ACL-ARC 数据集的后续论文|

## 项目目录

### 代码结构

```Plain Text
CitationClaw/
  api                            私有凭据，不进入 Git
  config.json                    本地运行配置，不进入 Git
  pyproject.toml                 Python 依赖与包入口
  scripts/
    setup_deepseek.py             凭据检查、配置写入
    run_scholar.py                从作者 ID 开始调查，确认本轮分组后继续
    disambiguate_authors.py       S2AND 分组和人工确认
    run_scholar_pipeline.py       新增学者命令行入口
  citationclaw/
    __main__.py                  网页服务器启动入口
    app/
      main.py                    HTTP API 与页面入口
      config_manager.py          配置读取
      task_executor.py           流程编排，主流程核心
    skills/
      runtime.py                 按名称调用阶段模块
      registry.py                注册可调用阶段模块
      phase0_author_disambiguate.py  准备特征并运行作者分组
      phase1_citation_fetch.py   取得施引论文
      phase2_metadata.py         元数据、自引和基础作者指标
      phase2_pdf_authors.py      PDF 下载解析、作者抽取和机构补充
      phase3_scholar_assess.py   重要作者调查
      phase3_export.py           导出结构化结果
      phase4_citation_extract.py 正文定位、摘录和逐段复核
      phase5_report.py           报告生成入口
    core/
      scholar_selection.py      学者作品获取和 Top-N
      s2_client.py              S2 HTTP 接口与字段归一化
      citation_identity.py      论文和引用关系的标识
      pipeline_adapter.py       中间格式转换
      pdf_downloader.py         PDF 下载
      arxiv_client.py           预印本标题和第一作者匹配
      pdf_mineru_parser.py      PDF 转文本与解析缓存
      pdf_author_extractor.py   PDF 作者、机构抽取
      affiliation_validator.py  合并数据库和 PDF 作者信息
      self_citation.py          自引规则
      scholar_prefilter.py      重要作者候选筛选
      scholar_search_agent.py   重要作者调查
      pdf_parser.py             正文引用候选段落定位
      citing_description_cache.py 引用描述和证据缓存
      exporter.py               Excel / JSON 导出
      dashboard_generator.py   报告统计、模型分析与 HTML
      work_citation_report.py   逐作品分析、主题概括和证据链接
    config/
      prompts/                  抽取和复核提示词
      rules/                    作者筛选及机构名单等规则
  data/
    cache/                      跨运行复用的缓存
    scholar-result-*/           每次学者调查的输出
```

### 调用流程

```Plain Text
生成作品清单
  直接路线：collect_publications() -> select_publications()
  消歧路线：phase0_author_disambiguate -> 人工确认 -> select_publications()

run_scholar_pipeline.py::run()
  -> 读取配置和代表作清单
  -> TaskExecutor.execute_for_titles()
     -> phase1_citation_fetch                 # 逐篇查施引
     -> plan_phase1                          # Phase 1.5 联合选择目标作和施引论文
     -> _run_new_phase2_and_3()
        -> phase2_metadata
        -> phase2_pdf_authors
        -> phase3_scholar_assess
        -> phase3_export
     -> phase4_citation_extract
     -> 回填引用描述和证据
     -> phase5_report_generate
  -> 汇总 run_manifest.json，为 HTML 加入调查范围和选作依据
```

直接路线的作品清单由入口脚本生成；消歧路线的清单由人工确认后生成。`TaskExecutor` 编排各阶段，Skill 再调用 `core/` 中的客户端、解析器和规则。


## 第一步：确认输入并读取配置

输入为 S2 作者 ID、S2 作者主页或已有作品清单。程序读取 `config.json`，生成本轮配置副本和结果目录。

### 模型配置对应关系

|配置字段|用在哪|
|---|---|
|`openai_api_key`、`openai_base_url`、`openai_model`|重要施引作者调查的主模型|
|`light_api_key`、`light_base_url`|PDF 作者和引用摘录等轻量调用|
|`dashboard_model`|引用摘录优先使用的模型，以及报告模型|
|`s2_api_key`|S2 客户端|
|`wos_api_key`|存在相应补查路径时，可使用 WOS 作者信息|
|`cdp_debug_port`|可选浏览器 PDF 获取|



## 第二步：获取目标学者的作品列表

**直接路线：**输入已核对的 S2 作者 ID 或作者主页。

1. `parse_author_id()` 接受数字 ID，或从 S2 作者主页路径提取 ID。

2. `get_author_profile()` 获取作者名字、主页和作品数量。

3. 检查返回的作者 ID 与请求一致。

4. `get_author_papers_page()` 分页取得作品，默认每页请求 100 条。

5. 以作品 `paperId` 去重。

6. 将每篇作品转成统一内部字段。

7. 持续读取 `next`，直到没有下一页。

8. 返回作者资料和作品列表。

**消歧路线（Phase 0）：**同一个 S2 作者记录可能混入同名作者的论文。系统从作者 ID 或本地候选文件取得论文，结合作者署名、合作者、单位和论文特征用 S2AND 分组。`cluster` 不提供目标身份线索；`guided` 可用已知作品和同人/异人约束指导分组，单位和方向用于查看组摘要。人工确认归属后，只在确认的作品里选 Top-N，生成 `selected_publications.json`。

代码：[phase0_author_disambiguate.py](../citationclaw/skills/phase0_author_disambiguate.py#L86)、[author_disambiguation.py](../citationclaw/core/author_disambiguation.py#L325)。详见 [S2AND 作者消歧](AUTHOR_DISAMBIGUATION_ZH.md)。

### 输出的作品字段

```JSON
{
  "s2_id": "16be95fd3f9b635e9ede5812cc223deebf0142bc",
  "title": "Measuring the Evolution of a Scientific Field through Citation Frames",
  "year": 2018,
  "cited_by_count": 382,
  "publication_types": ["JournalArticle"],
  "authors": [{"name": "David Jurgens", "s2_id": "3046220", "affiliation": ""}],
  "doi": "10.1162/tacl_a_00028",
  "pdf_url": "来自数据库的PDF地址"
}
```

### 失败情况

- 作者接口失败：停止本次自动选择。

- 返回 ID 与请求不一致：停止查询。ID 一致只说明返回了指定记录，作品归属由前述核对或消歧确认。

- 分页不前进或返回结构不对：停止，不基于半份作品列表生成 Top-N。

    

代码

- [core/scholar_selection.py](../citationclaw/core/scholar_selection.py#L10)，`parse_author_id()`。

- [core/scholar_selection.py](../citationclaw/core/scholar_selection.py#L25)，`collect_publications()`。

- [core/s2_client.py](../citationclaw/core/s2_client.py#L111)，作者资料与作品分页方法；字段转换见 `_parse_paper()`。

    

## 第三步：选择代表作候选

直接路线输入作者作品列表，支持按年份和发表类型过滤；消歧路线只在已确认归属的作品中按引用量选 Top-N。

1. 按年份过滤，边界年份包含在内。

2. 按发表类型过滤。

3. 以 S2 作品 ID 去重。

4. 按引用量降序排序。

5. 引用量相同时按年份降序，再按作品 ID 升序。

6. 选择前 N 篇。

7. 保存排名和程序生成的选择理由。

    

输出：`selected_publications.json`，包含作者、筛选条件和所选作品。已有清单时按清单查施引，不重新选作。

- [core/scholar_selection.py](../citationclaw/core/scholar_selection.py#L48)，`select_publications()` 和 `validate_selection()`。

    

## 第四步：搜索施引论文

学者命令行支持 Semantic Scholar 和 OpenAlex 两个引用索引。Semantic Scholar 用目标作品的 S2 ID 请求 `/paper/{id}/citations`；OpenAlex 用作品 ID 请求 `/works?filter=cites:W…`，按施引论文被引量降序取样。两条路线在 Phase 1 输出相同结构的关系记录，从 Phase 1.5 开始共用调查规划、元数据、自引、PDF 和正文核查流程。OpenAlex 记录的 S2 引用片段与用途标签留空。

- [skills/phase1_citation_fetch.py](../citationclaw/skills/phase1_citation_fetch.py#L104)，`_run_s2()`。

- [core/s2_client.py](../citationclaw/core/s2_client.py#L139)，`get_citations_page()`。

- [core/s2_client.py](../citationclaw/core/s2_client.py#L38)，`_request_json()`。

### 具体搜索流程

输入刚刚找到的代表作的 S2 ID 和元数据，以及每篇的施引上限，`execute_for_titles()` 依次处理目标作品。

对于每篇代表作（目标作品）`phase1_citation_fetch`执行 `_run_s2()`：

1. 查询目标作品的 `citations` 接口。

2. 每页取得 `citingPaper` 及关系字段：`contexts`（S2 摘录）、`intents`（S2 用途信号）、`isInfluential`（S2 影响力标记）。

3. 在该目标作品内部按施引论文 ID 去重。

4. 达到上限、没有下一页或遇到错误时结束。

5. 保存分页结果和查询范围。S2 摘录与 Phase 4 从 PDF 得到的证据分开保存。

最终结果：

```Plain Text
paper1_citing.jsonl
paper1_citing.s2.json
paper2_citing.jsonl
paper2_citing.s2.json
...
```

### 细节：施引论文如何“筛选”

- 当前命令行直接取 S2 返回顺序中的前若干条，达到上限停止。**没有先获取全量候选再按高引用、近期或用途精排。**

- 上限包含自引。

- 后续跳过某篇自引 PDF 或下载失败时，不会自动再找一篇补满上限。



### 搜索失败

S2 客户端遇到 429 或若干服务端错误会重试，总共最多尝试 3 次，并参考 `Retry-After` 等待。

学者命令行使用 `allow_partial=True`：一篇目标作品的施引请求失败，可以保留已取数据并继续其他作品。最终运行清单会标记 `partial`，命令返回非零退出码。



## 第四步补充 · Phase 1.5 联合调查规划

学者命令行 `run_scholar_pipeline.py` 默认对 OpenAlex 和 S2 启用[联合规划](plans/2026-12-12-phase1-5-investigation-design.md)。普通按标题查询、Google Scholar 和仅选作模式不经过该步骤。

### 运行

沿用 citationclaw 环境和现有模型 API 配置。若环境缺少 SPECTER2 依赖，在项目根目录运行 `python -m pip install -e ".[planning]"`。编码器使用本地 `model/specter2_base/` 和 `model/specter2/`，不在线下载权重。目标论文有摘要且未命中缓存时，会调用配置的主模型提取贡献。缓存位于 `data/cache/phase1_5/profiles/`，`--fresh-cache` 改用本次运行目录内的缓存。

```powershell
# 先生成候选清单，核对作品归属
python scripts/run_scholar.py openalex A5043098653 --top-n 30

# 将路径换成上一步打印的清单，S2 确认后的清单也可用
python scripts/run_scholar_pipeline.py --selection-file "data/具体目录/selected_publications.json" --per-paper-max 100 --target-count 10 --budget 50
```

- `--select-only` 仅准备候选，不查施引。已有清单决定候选范围。
- `--plan-only` 运行到调查计划生成后停止，不下载 PDF。去掉该参数按原候选清单重新运行会重新采集施引，结果可能随索引更新。
- `--skip-planning` 直接向 Phase 2 传递原始 Phase 1 结果。
- 每篇采集上限 `--per-paper-max` 默认 100，涵盖自引。精读预算 `--budget` 默认 50 篇独立施引论文。同一篇引用多个目标作时只计一次预算，保留全部关系。
- 默认三组各直通 2 篇，取下游价值最高的 10 条关系求和，每篇目标作最多主动选 10 篇。分别用 `--direct-top-n`、`--downstream-top-k`、`--max-per-target` 调整。

### 字段和输出

| 特征 | OpenAlex | Semantic Scholar |
|---|---|---|
| 标题、年份、累计被引、作者 ID | 使用作品和署名字段 | 使用论文和作者列表 |
| 摘要 | 从倒排索引还原 | 使用 abstract |
| 作者角色 | 作者位次和通讯标记 | 根据署名顺序取首末位，通讯身份未知 |
| 发表来源与学者线索 | 来源 ID、ISSN、名称、机构和 ORCID | 主要依赖期刊会议名、学者姓名和 S2 ID，机构不足时不推定身份 |
| 引用上下文 | 留空 | 原样传递 contexts、intents、isInfluential |

旧清单缺少摘要字段时先按原索引 ID 尝试补全目标元数据。无摘要时用标题计算语义向量，目标作缺少摘要时跳过贡献提取。仅排除作者 ID 明确匹配的自引，其他身份问题继续由 Phase 2 复核。

结果目录的 `candidate_publications.json` 和根目录 `paperN_citing.jsonl` 保留候选，`selected_publications.json` 保存最终目标作。先看 `phase1_5/investigation_review.md` 和 `phase1_5/investigation_plan.json`。Phase 2 仅读取 `phase1_5/paperN_citing.jsonl`，编号沿用原候选序号，可能不连续。报告按原清单顺序展示入选作品。原始采集数量与入选数量分开记录在 `run_manifest.json`。

## 第五步：整理元数据与标注自引（phase2）

这一步由 [phase2_metadata.py](../citationclaw/skills/phase2_metadata.py#L41) 执行。[TaskExecutor](../citationclaw/app/task_executor.py#L87) 负责串联 Phase 2/3。

- [core/pipeline_adapter.py](../citationclaw/core/pipeline_adapter.py#L28)，`flatten_phase1_line()`、`flatten_phase1_file()` 将分页结果展开

- 施引元数据先用 Phase 1 随记录提供的字段，再读本地缓存。两者都没有时，才走结构化作者接口或由 [MetadataCollector.collect()](../citationclaw/core/metadata_collector.py#L25) 补查。S2 主线通常直接复用 Phase 1 的结果。

- [SelfCitationDetector.check()](../citationclaw/core/self_citation.py#L101) 比较目标作品和施引论文的作者列表，任意一对作者匹配就标为自引。主要匹配方法：

    1. 规范化后的完整姓名匹配。

    2. 姓氏和名字/首字母匹配。

    3. 中文姓名与部分中英文混合名字的规则。

    **缩写、同名或中文名字规则仍可能产生误判。**



## 第六步：下载并解析施引 PDF（phase2）

### 准备下载内容

同一篇施引论文可以同时引用目标学者的两篇代表作：

```Plain Text
目标作品 A <- 施引论文 C
目标作品 B <- 施引论文 C
```

这是 1 篇施引论文、2 条引用关系。程序按施引论文分组，共享下载、解析和 PDF 作者抽取；正文引用则按 A、B 分别定位。[citation_identity.py](../citationclaw/core/citation_identity.py#L23) 提供分组键，[phase2_pdf_authors.py](../citationclaw/skills/phase2_pdf_authors.py#L119) 负责分组下载。

如果同一施引论文的全部关系都是自引，主流程默认跳过下载。如果其中至少有一条非自引关系需要阅读，可以下载一份 PDF，再映射回相关记录。

### PDF 下载

[PDFDownloader.download()](../citationclaw/core/pdf_downloader.py#L1314) 依次尝试：

1. 本地 PDF 缓存。

2. 当前 S2 路线优先尝试公开 ACL / arXiv 地址。

3. 已有开放 PDF 地址、CVF 等公开来源。

4. S2 补查开放 PDF。

5. 已有链接未成功且没有有效 arXiv ID 时，用**施引论文标题**查询 arXiv。标题和第一作者匹配、候选唯一时下载，成功后标记 `arxiv_title`。[匹配实现](../citationclaw/core/arxiv_client.py#L42)

6. 再尝试 DBLP、已知 arXiv ID、论文链接、DOI 和 Unpaywall 等来源。配置了 CDP 时可尝试浏览器下载。

标题补查发生在下载阶段，和前面的元数据补查独立。下载成功后检查 PDF 文件头和大小，再写入缓存。学者调查路线不使用 ScraperAPI。



### 下载失败

S2 主线首次下载每篇最多 120 秒。有临时失败记录时可补试一轮。结构化失败原因导出为 `PDF_Failure_Reasons`，其中 `arxiv_title_search` 记录查找失败，`arxiv_title` 记录匹配后的下载失败。整篇下载超时目前只写日志，不会单独触发补试。



### PDF 转文字

- [core/pdf_mineru_parser.py](../citationclaw/core/pdf_mineru_parser.py#L118)，`parse_pymupdf()`。

- [core/pdf_mineru_parser.py](../citationclaw/core/pdf_mineru_parser.py#L639)，`_parse_pymupdf()`。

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



## 第七步：补充施引作者资料并调查重要身份（Phase 2/3）

Phase 2 补齐作者基本资料和论文署名单位；Phase 3 按这些资料筛选候选作者，再调查其重要学术身份。

### 施引论文作者抽取

- [core/pdf_author_extractor.py](../citationclaw/core/pdf_author_extractor.py#L18)，`extract()`。

- [core/pdf_author_extract.txt](../citationclaw/config/prompts/pdf_author_extract.txt)。

输入是解析器提供的 `first_page_blocks`。轻量模型从首页文字提取作者、论文发表时的署名单位和邮箱：

```JSON
[
  {"name": "作者名", "affiliation": "论文署名单位原文", "email": ""}
]
```

抽取失败返回空作者列表，主流程继续使用已有数据库作者资料。



### PDF 和数据库作者资料合并

代码：[affiliation_validator.py](../citationclaw/core/affiliation_validator.py#L10)。

1. 用姓名变体寻找数据库作者与 PDF 作者的对应关系。

2. 对应上且 PDF 有单位时，优先使用论文署名单位。

3. PDF 没有该作者或没有单位时，保留数据库信息。

4. PDF 中发现数据库没有的作者时，追加到列表。

5. 标注 `affiliation_source=pdf/api/pdf_only`。

6. 必要时用机构文字规则推断国家。



### 作者信息补查

- 有 OpenAlex 作者 ID 时，可查询 h-index、机构、总引用量。

- PDF 合并后，只对仍缺机构且有 S2 作者 ID 的记录补查 S2。按 ID 去重、每批最多 100 个，回填机构及缺失的 h-index。[实现](../citationclaw/skills/phase2_pdf_authors.py#L376)

- 仅在 PDF 中发现的作者，可能按姓名搜索 OpenAlex 补充指标。

    

### 筛选重要作者

从这里进入 [Phase 3 重要作者调查](../citationclaw/skills/phase3_scholar_assess.py#L20)。

代码与规则：

- [core/scholar_prefilter.py](../citationclaw/core/scholar_prefilter.py#L23)，`is_candidate()`。

- [config/rules/scholar_tiers.yaml](../citationclaw/config/rules/scholar_tiers.yaml#L73)。

- [config/rules/institutions.yaml](../citationclaw/config/rules/institutions.yaml)。

规则满足任意一项即可成为候选：

```Plain Text
h-index >= 20
或总引用量 >= 3000
或机构名称匹配预设重要大学/企业名单
```

### 重要作者模型具体做什么

- [core/scholar_search_agent.py](../citationclaw/core/scholar_search_agent.py#L87)，`search_paper_authors()`。

- [core/http_utils.py](../citationclaw/core/http_utils.py#L13)，`deepseek_request_options()`。

- [core/scholar_search_cache.py](../citationclaw/core/scholar_search_cache.py#L54)，作者调查结果缓存。

含候选作者的非自引论文进入 `ScholarSearchAgent.search_paper_authors()`。模型输入包括施引标题、作者名字、机构、国家、h-index、总引用量等。提示词要求结合网络搜索判断院士、Fellow、重大奖项、国家级人才、企业领导等身份。

当前 DeepSeek 传输代码只在匹配官方地址及相应模型时加入原生搜索工具选项。



## 第八步：定位施引正文中对目标作品的引用

[phase4_citation_extract.py](../citationclaw/skills/phase4_citation_extract.py#L33) 按引用关系处理：

```Plain Text
目标作品标题、完整作者列表、年份
施引论文标题、PDF 路径或解析文本
```

目标作品信息优先取当前记录的 `Target_Metadata`。没有可用描述缓存时，[`_get_contexts()`](../citationclaw/skills/phase4_citation_extract.py#L257) 复用 Phase 2 的 PDF 路径：

1. 该关系没有 Phase 2 PDF 路径时，直接标记不可用。

2. 优先在解析缓存的 `full_md` 上定位。

3. 缓存没有定位结果时，从已下载 PDF 提取文字再定位。

### 具体定位步骤

[core/pdf_parser.py](../citationclaw/core/pdf_parser.py#L114)，`extract_from_text()`：

1. 找到 `References` 或 `Bibliography` 标题，把正文与参考文献分开。

2. 合并多行参考文献条目。

3. 用目标标题的关键词、第一作者姓氏等，查找目标参考文献的编号。

4. 有作者和年份时，尝试确认作者年份键，包括 `2022a` 之类后缀。

5. 把正文合并成段落，并标上章节。

6. 对每段尝试引用编号、作者年份、标题关键词匹配。

7. 对命中段落保留前后各一个段落。

8. 按段落去重，返回正文候选和参考文献条目。

### 定位结果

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

### 规则没有命中正文时

[core/pdf_parser.py](../citationclaw/core/pdf_parser.py#L621)，`_build_llm_fallback()`：

1. 保留已匹配的参考条目，或提供可能相关的参考条目。

2. 收集正文中含作者姓氏、引用键或有辨识度标题词的段落。

3. 最多保留前 12 个正文候选。

4. 只有参考条目、没有正文候选时，返回空结果。



## 第九步：模型摘录与逐段复核

摘录模型逐段阅读候选正文，每个命中段落保留一句代表性原文和一句摘要。一条引用关系可保留多个段落。

### 摘录模型输入输出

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

- [skills/phase4_citation_extract.py](../citationclaw/skills/phase4_citation_extract.py#L399)，`_llm_extract()`。

- [已匹配时的提示词](../citationclaw/config/prompts/citation_extract_matched.txt)、[引用键待确认时的提示词](../citationclaw/config/prompts/citation_extract.txt)。

    

### 复核如何进行

`★` 只是规则命中的提示。程序先检查原句是否来自对应正文段落，并排除明确错配。例如目标是 `[33]`，原句只引用 `[1]`，就直接拒绝。

```Plain Text
摘录模型返回段落列表
-> 程序检查原句和引用键
-> 同一次模型请求复核通过程序检查的段落
-> 保存通过复核的段落，拒绝或明确漏摘的段落可重试
```

复核逐段判断条目和引用归属、摘要是否准确，并分别给出**引用用途**和**态度**。用途包括方法采用、方法扩展、资源复用、实验比较等；态度分正面、中性和负面。采用不等于正面，比较不等于负面。

只保存明确返回 `accept` 且字段有效的段落。最多进行三轮摘录，已通过的段落不重做。完整列表存入 `Citation_Descriptions`，表格中的 `Citing_Description` 是拼接后的展示文本。



提示词：[citation_review.txt](../citationclaw/config/prompts/citation_review.txt)。



### 摘录失败

保存状态

|`citing_desc_source`|表示什么|
|---|---|
|`pdf`|从 PDF 候选中产生了描述|
|`cache`|复用已有描述|
|`unavailable`|本轮没有可用 PDF 路径|
|`pdf_no_context`|没有找到或接受有效引用描述|
|`pdf_parse_failed`|引用定位阶段出现解析异常|
|`llm_failed`|摘录模型调用失败|



## 第十步：导出和生成报告

### 初步导出

作者和 PDF 阶段结束后，先产生初步 JSON/Excel。

```Plain Text
初步作者资料
-> scholar_results.xlsx / scholar_results.json
-> Phase 4 引用描述
-> scholar_results_with_citing_desc.xlsx
-> 更新后的 scholar_results.json
```

代码：

- [exporter.py](../citationclaw/core/exporter.py#L120)，`ResultExporter.export()`。

- [task_executor.py](../citationclaw/app/task_executor.py#L667)，按引用关系回填描述。

    

### 报告生成

`ReportGenerateSkill` 调用 `DashboardGenerator.generate()`，读取最终表格和本轮所选作品。报告主线分三步：

1. **逐篇分析。** 按目标作品分组，分别统计施引关系、PDF 覆盖和已复核段落。逐篇调用模型，用该作品的正文证据归纳引用用途。
2. **统一分主题。** 把全部目标作品一次交给模型，由它按主要研究任务分组和命名。每篇归入一个主题；个别归属不清的作品单列，整次分组无结果时使用标题规则。
3. **逐主题概括。** 给模型组内各作品及其 S2 被引数、本轮样本量和可用正文证据。概括目标作品被用来做什么，例如「作为某类方法的比较基线」，不逐条复述施引论文。

主题先展示作品数、S2 被引合计、代表作及案例涉及作品，再展示用途概括和逐篇分析。没有合格主题概括的放在末尾折叠，保留逐篇证据。S2 被引合计是各作品被引数相加，本轮用途统计按已复核段落计数。

重要作者、年份、机构、地理分布和旧版跨作品总览作为补充。报告同时标注调查范围、选作依据和本轮关系数。

代码：

- [phase5_report.py](../citationclaw/skills/phase5_report.py#L10)，`ReportGenerateSkill`。

- [dashboard_generator.py](../citationclaw/core/dashboard_generator.py#L3092)，`generate()`。

- [work_citation_report.py](../citationclaw/core/work_citation_report.py#L113)，逐作品分析、主题分析和证据链接。

- [run_scholar_pipeline.py](../scripts/run_scholar_pipeline.py#L25)，`add_scope_to_report()`。

    

### 报告证据

```Plain Text
逐作品或主题的用途结论
-> 点击证据编号
-> 查看施引论文、章节、摘要和原句
-> 通过证据 JSONL 回查正文候选和 PDF 路径
```

程序核对证据编号属于当前作品或主题，并检查用途标签一致。单篇没有合格概括时，直接展示已复核段落。重要作者荣誉另行展示，目前不保存逐项官方证明。



## 运行结果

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

## 缓存和复跑

|缓存|主要内容|代码|
|---|---|---|
|PDF 文件缓存|下载的 PDF 和来源标记|`PDFDownloader._cache_path()`|
|PDF 解析缓存|全文、解析元数据、PDF 作者结果|`PDFParseCache`、`MinerUParser._load_cached()`|
|元数据缓存|论文数据库资料|`MetadataCache`|
|作者调查缓存|某施引论文的重要作者结果|`ScholarSearchCache`|
|引用描述缓存|某目标作品与某施引论文的描述及可选候选证据|`CitingDescriptionCache`|

引用描述按「目标作品 ID + 施引论文 ID」隔离，同一施引论文引用不同作品时各存一份描述。复跑默认复用共享缓存，也可以把下游缓存隔离到本轮目录；施引查询从头执行。

## 接下来改哪部分，去哪里改



|想做的改动|主要代码入口|
|---|---|
|改作者分组和归属确认|`phase0_author_disambiguate.py`、`author_disambiguation.py`|
|更合理的代表作选择|`scholar_selection.py::select_publications()`|
|全量施引后高引/近期筛选|Phase 1 查询结果与进入 PDF 阶段之间|
|增加 S2 字段或调整分页|`s2_client.py`、`phase1_citation_fetch.py`|
|提高公开 PDF 获取成功率|`pdf_downloader.py::download()`；按标题匹配见 `arxiv_client.py::search_verified_paper()`|
|改解析后端|`pdf_mineru_parser.py`，同时检查主流程调用分支|
|改作者机构抽取|`pdf_author_extractor.py` 和 `pdf_author_extract.txt`|
|改重要作者候选规则|`scholar_prefilter.py` 和 `config/rules/`|
|保存作者荣誉官方证明|`scholar_search_agent.py` 的输入输出结构及后续导出|
|改引用编号、作者年份匹配|`pdf_parser.py`|
|保存逐位置页码与坐标|解析和定位阶段，不是在最后 HTML 中补猜|
|调整引用用途标签|`phase4_citation_extract.py` 的用途集合、`citation_review.txt` 和报告计数|
|改摘录与复核提示词|`citation_extract_matched.txt`、`citation_extract.txt`、`citation_review.txt`|
|改逐篇分析、主题概括或证据链接|`work_citation_report.py`、`work_citation_summary.txt`、`work_citation_topics.txt`、`topic_citation_summary.txt`|
|将作者入口接网页|`app/main.py`、模板与前端，再复用现有选择和任务模块|

