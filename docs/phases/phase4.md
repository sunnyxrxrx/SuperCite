# Phase 4 · 学者核验与统一导出

[阶段总览](../GETTING_STARTED_ZH.md#阶段与代码) · [上一步：正文定位与引用判读](phase3.md) · [下一步：报告与证据回查](phase5.md)

## 当前方案

**核验参与施引论文的作者是谁、拥有什么荣誉。** 正文态度属于整篇论文，不能从共同署名推断某位学者亲自表达了评价。

### 决定调查谁

[候选选择与回填](../../citationclaw/core/scholar_investigation.py) 按关系 ID 对齐 Phase 2 作者和 Phase 3 判断。默认开启引用判读时，按以下顺序处理：


| 关系信号                                       | 哪些作者可以触发调查                   |
| ---------------------------------------------- | -------------------------------------- |
| 自引                                           | 跳过                                   |
| 强影响                                         | 名录直接匹配或 h-index ≥ 40，优先调查 |
| 中影响、存在可靠正负评价，或影响已知的局限讨论 | 名录直接匹配或 h-index ≥ 40           |
| 其余弱影响                                     | 只查名录直接匹配者                     |
| 无足够正文证据                                 | 不单独触发调查                         |

阈值见[学者规则](../../citationclaw/config/rules/scholar_tiers.yaml)。直接匹配包括姓名和标识符；仅姓名命中不能证明身份。例如“弱影响、明确正面”按评价进入第二档，不受普通弱影响限制。

同一作者优先按索引 ID 或 ORCID 配合姓名分组，缺标识时参考姓名与机构；缺乏区分依据则按关系和署名位置隔离。冲突署名拆开处理。按组中最高优先级选代表论文，一次核验可回填其他兼容的非自引署名，所以没有正文的关系也可能显示已核验作者。

### 决定谁能计入报告（调用LLM）

名录中已经核实、荣誉在允许范围内且有来源链接的匹配可以直接采用。（这里不需要LLM）

其余候选交给[在线核验](../../citationclaw/core/scholar_verification.py)，结合姓名、机构、论文和标识符区分同名者，分别检查身份与荣誉依据。允许可追溯的官方搜索摘要；仅有模型陈述或很高的 h-index 不够。

证据对齐全走检索工具真实返回的来源，不采信模型自写的 URL 路径或网页原文：

- 模型给出的 `sources[].url` 只当作“指向哪个官方站点”的线索：须属官方域名，且与真实工具来源同站
  （`is.nju.edu.cn` 与 `www.nju.edu.cn` 同属 `nju.edu.cn`，`www.acm.org` 与 `awards.acm.org` 同属 `acm.org`）。
  路径被改写或臆造不影响，但换到无关站点即丢弃。
- 姓名支持连字符/空格差异（`Xiang-Yang Li` = `Xiangyang Li`）与姓序颠倒；
  中文页面可用模型提供、且在官方来源中与署名单位同时出现的别名（如 `李向阳`）桥接。
- 署名单位支持同一作者在施引论文里出现过的多个单位、中英文名与常见缩写
  （[institutions.yaml](../../citationclaw/config/rules/institutions.yaml) 的 `institution_aliases`）；
  候选 ORCID 与来源 ORCID 一致且姓名吻合时，可直接作为身份锚点。
- `verified`：身份和至少一项荣誉均有证据，计入正式统计。荣誉年份可能晚于论文发表。
- `pending`：尚待确认，单列在 `Pending_Scholars`。`rejected`、`not_found`、`search_failed` 分别表示排除候选、未找到依据和请求失败，均不计入。

### 声望层级与口径

[scholar_tiers.py](../../citationclaw/core/scholar_tiers.py) 与[学者规则](../../citationclaw/config/rules/scholar_tiers.yaml)
的 `verification.honor_catalog` 是唯一真源：规范荣誉名 → 声望层级（从高到低）。


| 层级         | 典型规范荣誉                                                                              | 计入顶尖 |
| ------------ | ----------------------------------------------------------------------------------------- | -------- |
| 两院院士     | 中国科学院院士、中国工程院院士                                                            | 是       |
| 其他院士     | NAE / NAS Member、Fellow of the Royal Society、欧洲科学院院士、英国皇家工程院院士等       | 是       |
| 重大奖项     | Turing Award、Nobel Prize、Fields Medal、Wolf Prize、国家最高科学技术奖、国家三大奖       | 是       |
| Fellow       | IEEE / ACM / ACL / AAAI / ISCA / IAPR / AAAS / APS / IET / IFAC / ASME / RSC / ACS Fellow | 是       |
| 国家级人才   | 国家杰出青年科学基金、优秀青年科学基金、长江学者特聘教授、万人计划                        | 否       |
| 知名机构核心 | 顶级机构的 Chief Scientist、Lab Director、VP of Research、Distinguished Scientist         | 否       |
| 大学领导层   | 顶尖大学的 University President、Dean                                                     | 否       |
| 未达判定标准 | 其余（教授、Senior Member、普通行政/企业头衔等）                                          | 否       |

- 荣誉名先经 `honor_aliases` + 固定的 `Fellow of the …` 组织映射归一到规范名（如 `Fellow of the IEEE` → `IEEE Fellow`），
  不在白名单内的一律丢弃，不做模糊匹配；层级只由已核验的荣誉决定，取最高层级展示。
  证据文本里查荣誉名时会同时查规范名与白名单别名（如 `杰青`、`杰出青年基金`、`美国国家工程院院士` → `NAE Member`），但只认实际来源摘要原文。
  跨语种证据（如中文官网写“微软”“黄学东”）通过 `institutions.yaml` 的中英文机构别名把中文名与署名单位对齐后再参与核验。
- 同名模型写出的名称、机构、论文、ORCID 与公开履历冲突时不确认；证据仍须落在官方域名且摘要支持荣誉词与年份。
  名称相近但不等同的说法（如“国家级人才计划青年项目（海外）” vs `优秀青年科学基金`）不算命中。
- 职务类层级只在证据出现 `institutions.yaml` 中的顶级机构时成立，普通公司/行政头衔不计数。
- 核验后还有一道回扫审计：任一条已核验荣誉缺证据或层级不可判定，即降级 `pending`（`stats.json` 的 `audit`）。
- 缓存带有 `scholar_tiers.yaml` 与 `institutions.yaml` 规则指纹（`rules_fingerprint`）；荣誉白名单 / 别名 / 层级 / 机构别名规则更新后旧缓存自动失效并重新联网核验，避免旧结论（如旧口径下被降级的院士荣誉）继续复用。
- 中文官方主页大量只写中文名与中文校名，`institutions.yaml` 的 `institution_aliases` 覆盖主要中英文高校 / 科研院所 / 科技公司别名（如 `浙江工业大学` ↔ `Zhejiang University of Technology`），否则中文名校证据无法与英文署名单位对齐而被错误降级。

### 结构多样性

只查询 h-index 最高的一批人容易得到清一色的 Fellow。为保证层级不被单一类型垄断，采用以下策略，但**不靠放宽标准凑数**：

1. **候选覆盖**：首轮仍按名录直接匹配 / h-index ≥ 40 选人；另保留扩展候选池
   （非弱影响、h-index ≥ 20、来自中国机构或顶级机构/高校的作者）。
2. **核验提示词按层级逐层排查**：院士 → 重大奖项 → Fellow → 国家级人才 → 机构/大学职务；
   找到 Fellow 后仍要确认是否还有更高层级；中国机构作者必须核查院士 / 杰青 / 优青 / 长江 / 万人计划 / 国家三大奖。
3. **自适应补查**：首轮核验后统计层级结构，若 `single_tier`（仅一个层级）、`dominated`
   （最高层占比 ≥ 0.75）或 `insufficient`（仅 1 位已核验），从扩展候选池取作者做第二轮定向核验（默认至多 12 位），
   高校 / 科研院所候选优先于企业研究机构（院士、国家级人才、大学领导层主要出现在学术机构）；
   候选池除了已精读引用关系的作者，还会合并**已抓取施引作品的第一/末位作者**（`select_citing_works_expansion`：
   读取 `paper*_citing.jsonl`，用 OpenAlex 批量补 h-index 与最新单位，排除首轮候选与代表作作者本人）。
   精读关系往往只有几篇，候选池会被榨干；施引作品全体作者池大得多，是发现非 Fellow 层级（尤其是中国学者）的关键。
   `focus` 点名缺失层级；结果合并重算，补不出则如实记录。
   主 Agent 流程在 `InvestigationTools.verify_scholars()` 中调用同一逻辑：当前候选池全部核验完后自动触发补查
   （`generate_report()` 前再兜底检查一次），补查得到的候选与画像写回 `candidates/profiles/audit`，随报告一起导出，不在看板生成后二次修改。
   扩展作者没有精读引用关系（`relations=[]`）：看板学者卡片标注“结构补查”，`all_renowned_scholar` / `top-tier_scholar`
   表格同样纳入（`PaperTitle=（结构补查扩展作者）`、`CitingPaper=代表施引作品`），与看板学者板块保持一致。

结果写入 `phase4/stats.json`：`tiers`（各层人数，按最高层级计）、`honor_tiers`（已核验荣誉按层级计数，含同一人多头衔）、
`diversity`（`verdict` / `dominant` / `dominant_share` / `distinct`）、
`diversity_expansion`（`triggered` / `added_candidates` / `added_verified` / `tiers_added`）。
看板在"学者层级分布"图与每位学者卡片上展示层级。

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

```Plain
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

```Plain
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
