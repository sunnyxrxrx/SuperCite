# `inspect_candidates`：查看已有候选

[工具索引](README.md)

**何时调用：** 看完概览还需要比较候选。逐篇模式只能在未开篇时查看目标作品；清单模式还可查看施引候选。此工具不联网。

**输入：** `kind` (`target` 或 `citing`)；可选 `target_ids`、`keywords`、`filters`、`include_reserve`、`offset`、`limit`。`sort_by` 指定排序字段，`weights` 按已有数值的百分位加权。只有查询施引时 `include_abstract` 才有用。

**怎么做：** 在已有池里过滤和分页，不新增论文、不改变队列。反复查询同一页不提供新信息。

**输出：** `total` 和 `items`。目标作品条目可见标题、年份、被引、作者位次、方向等；施引条目可带关系 ID、排序信号及摘要片段。

**代码：** [`candidates.query()`](../../citationclaw/agent/candidates.py)、[查询防重复与模式限制](../../citationclaw/agent/supervisor.py)。

## 本地查询怎么执行

1. `kind=target` 读作品卡片，默认只查优先候选。`include_reserve=true` 同时纳入偏好方向未明确匹配或偏好年份以外的候补。因学者归属不确定或硬性限制被排除的作品无法通过此参数找回。见[逐篇筛选规则](discover_scholar.md)。
2. `kind=citing` 读已采集但未处理的引用关系；开启 `include_abstract` 时排除已尝试的施引，并从池中读取已有摘要。关键词按任一匹配筛选；`filters` 做字段等值匹配；有摘要检索时返回片段而非整篇文本。
3. 默认按被引量降序；传 `sort_by` 时按给定字段排序。传 `weights` 时，把相应数值各自转成百分位，计算加权分。分页默认 15、最多 30 条；施引带摘要时当前返回最多 10 条。`total` 是分页前的匹配数，不是新下载数。

没有内部 LLM 或索引请求。主 Agent 只是借此看得更仔细。Supervisor 会识别重复结果页；不能通过只改页大小反复拿相同候选消耗轮次。
