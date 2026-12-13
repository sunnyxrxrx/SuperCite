# Phase 1 · 施引检索与采集范围

[阶段总览](../GETTING_STARTED_ZH.md#阶段与代码) · [上一步：作品归属与候选清单](phase0.md) · [下一步：代表作与精读预算](phase1-5.md)

## 当前方案

**给每篇候选作建立施引论文池。** 这里回答“谁引用了它”，到 Phase 3 才有正文依据解释“怎么引用”。

[检索技能](../../citationclaw/skills/phase1_citation_fetch.py) 的 `_run_index()` 读取 Phase 0 清单。每个目标独立分页、独立去重，跳过无标题、无作品 ID 和当前目标下已出现的论文。旧清单缺字段时尝试补全，失败时继续用已有字段。

| 路线 | 查询与翻页 | 附加证据 |
|---|---|---|
| [OpenAlex](../../citationclaw/core/openalex_client.py) | 按 `cites` 查目标作品，按施引论文被引量降序，使用 cursor | `citation_contexts`、`citation_intents` 为空，`is_influential` 为空值 |
| [S2](../../citationclaw/core/s2_client.py) | 按论文 ID 取 citations，沿 offset 读取接口返回顺序 | 有则保存上下文、用途与影响标志，供回查 |

默认每个目标最多 100 篇（`--per-paper-max`），每次请求最多 100 条。30 个目标最多带来 3000 条候选关系。同一篇论文引用两个目标时，两份结果各留一条，后续只需安排一次精读。

### 核对采集范围

- `paperN_citing.jsonl` 按页写入。`target_metadata` 是目标作品，`paper_dict` 中每条的 `metadata` 是施引论文，包含索引标识、作者、被引量，以及能取得的摘要、来源和全文链接等。
- `paperN_citing.openalex.json` 或 `paperN_citing.s2.json` 保留原始页和摘要。`indexed_citation_count` 是索引总数，`collected` 是本轮采集数。达到上限时 `complete` 可以为假；检查 `error`、`cancelled` 和下一页位置，再判断是否异常。
- 接口报错或分页位置重复时，允许部分采集的调用会保留已有页并记录错误。启用规划后，[运行脚本](../../scripts/run_scholar_pipeline.py) 将原始摘要记入 `run_manifest.json` 的 `candidate_collections`，`source_collections` 则是筛选后交给 Phase 2 的范围。




## 原始实现

旧文的 S2 分页示例现在由两个索引共用的 `_run_index()` 处理。

<details>
<summary>展开旧版《初步系统》节选（历史流程，命令及字段以当前方案为准）</summary>

#### 第四步：搜索施引论文

学者命令行支持 Semantic Scholar 和 OpenAlex 两个引用索引。Semantic Scholar 用目标作品的 S2 ID 请求 `/paper/{id}/citations`；OpenAlex 用作品 ID 请求 `/works?filter=cites:W…`，按施引论文被引量降序取样。两条路线在 Phase 1 输出相同结构的关系记录，从 Phase 1.5 开始共用调查规划、元数据、自引、PDF 和正文核查流程。OpenAlex 记录的 S2 引用片段与用途标签留空。

- [skills/phase1_citation_fetch.py](../../citationclaw/skills/phase1_citation_fetch.py)，`_run_s2()`。

- [core/s2_client.py](../../citationclaw/core/s2_client.py)，`get_citations_page()`。

- [core/s2_client.py](../../citationclaw/core/s2_client.py)，`_request_json()`。

##### 具体搜索流程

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

##### 细节：施引论文如何“筛选”

- 当前命令行直接取 S2 返回顺序中的前若干条，达到上限停止。**没有先获取全量候选再按高引用、近期或用途精排。**

- 上限包含自引。

- 后续跳过某篇自引 PDF 或下载失败时，不会自动再找一篇补满上限。



##### 搜索失败

S2 客户端遇到 429 或若干服务端错误会重试，总共最多尝试 3 次，并参考 `Retry-After` 等待。

学者命令行使用 `allow_partial=True`：一篇目标作品的施引请求失败，可以保留已取数据并继续其他作品。最终运行清单会标记 `partial`，命令返回非零退出码。

</details>
