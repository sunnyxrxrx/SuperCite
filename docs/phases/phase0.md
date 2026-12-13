# Phase 0 · 作品归属与候选清单

[阶段总览](../GETTING_STARTED_ZH.md#阶段与代码) · [下一步：施引检索与采集范围](phase1.md)

## 当前方案

**先确定哪些作品可能属于目标学者。** 这里的 `--top-n 30` 限制进入施引检索的候选数，最终代表作由 Phase 1.5 决定。

| 输入 | 如何确定作品归属 | 需要注意 |
|---|---|---|
| OpenAlex 姓名、机构、方向 | 跨作者档案检索作品，逐篇核对署名，再判断方向 | 同名、同校、同领域仍可能混入；跨校经历可能漏掉 |
| OpenAlex 作者 ID | 从指定档案按被引量取候选 | 不执行方向筛选，不会自动合并其他档案 |
| S2 作者 ID | 保存作者快照，取论文特征，S2AND 按作者签名分组；人工选组后 `s2 resume` | 先查特征覆盖率；未进入分组不等于已排除。见 [S2AND 说明](../AUTHOR_DISAMBIGUATION_ZH.md) |

### 按 OpenAlex 姓名、机构、方向 检索时如何判断

1. [byline_search.py](../../citationclaw/core/byline_search.py) 将机构解析为唯一 ID，检索英文姓名的正反顺序。姓名和机构必须落在同一个署名上。例如第一作者叫 Kai Yu、第二作者来自上海交大，不能据此把第一作者归给交大。
2. 按作品 ID 和 DOI 去重。保存原始署名和从 0 开始的 `target_author_index`，因此缺失作者 ID 时仍可计算位次。人工编辑清单时不要重排作者数组。
3. 把标题、摘要和我们要研究学者的研究主题交给LLM，判断该文章是否是该学者的。
    - 先把标题与主题交给模型，只有待确认且有摘要的作品再补看前 2200 字符。
    - `direction_first` / `direction_second` 记录两轮判断，`direction_label` 为最终结果。
    - 最终得到名单：排除 0（无关），将 1（待确认）和 2（相关）一起按被引量截取。`--auto` 会直接使用这份清单。

### 交给 Phase 1 的内容

`data/openalex-selection-*/openalex_candidates.json` 便于追查漏选；同目录 `selected_publications.json` 的 `selected_publications` 才是检索输入。每篇要能确定索引、作品 ID、标题及作者信息。若某篇没有入选，依次检查署名与机构、方向标签和被引排名。开始调查后，结果目录的 `candidate_publications.json` 保存规划前清单。




## 原始实现

旧版重点介绍 S2 分组，未覆盖按署名跨档案检索。

<details>
<summary>展开旧版《初步系统》节选（历史流程，命令及字段以当前方案为准）</summary>

#### 第一步：确认输入并读取配置

输入为 S2 作者 ID、S2 作者主页或已有作品清单。程序读取 `config.json`，生成本轮配置副本和结果目录。

##### 模型配置对应关系

|配置字段|用在哪|
|---|---|
|`openai_api_key`、`openai_base_url`、`openai_model`|重要施引作者调查的主模型|
|`light_api_key`、`light_base_url`|PDF 作者和引用摘录等轻量调用|
|`dashboard_model`|引用摘录优先使用的模型，以及报告模型|
|`s2_api_key`|S2 客户端|
|`wos_api_key`|存在相应补查路径时，可使用 WOS 作者信息|
|`cdp_debug_port`|可选浏览器 PDF 获取|



#### 第二步：获取目标学者的作品列表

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

代码：[phase0_author_disambiguate.py](../../citationclaw/skills/phase0_author_disambiguate.py)、[author_disambiguation.py](../../citationclaw/core/author_disambiguation.py)。详见 [S2AND 作者消歧](../AUTHOR_DISAMBIGUATION_ZH.md)。

##### 输出的作品字段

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

##### 失败情况

- 作者接口失败：停止本次自动选择。

- 返回 ID 与请求不一致：停止查询。ID 一致只说明返回了指定记录，作品归属由前述核对或消歧确认。

- 分页不前进或返回结构不对：停止，不基于半份作品列表生成 Top-N。



代码

- [core/scholar_selection.py](../../citationclaw/core/scholar_selection.py)，`parse_author_id()`。

- [core/scholar_selection.py](../../citationclaw/core/scholar_selection.py)，`collect_publications()`。

- [core/s2_client.py](../../citationclaw/core/s2_client.py)，作者资料与作品分页方法；字段转换见 `_parse_paper()`。



#### 第三步：选择代表作候选

直接路线输入作者作品列表，支持按年份和发表类型过滤；消歧路线只在已确认归属的作品中按引用量选 Top-N。

1. 按年份过滤，边界年份包含在内。

2. 按发表类型过滤。

3. 以 S2 作品 ID 去重。

4. 按引用量降序排序。

5. 引用量相同时按年份降序，再按作品 ID 升序。

6. 选择前 N 篇。

7. 保存排名和程序生成的选择理由。



输出：`selected_publications.json`，包含作者、筛选条件和所选作品。已有清单时按清单查施引，不重新选作。

- [core/scholar_selection.py](../../citationclaw/core/scholar_selection.py)，`select_publications()` 和 `validate_selection()`。

</details>
