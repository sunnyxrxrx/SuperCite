# 完整指标实现与使用

## 范围

本次补全指标计算和数据接口，保留既有检索、全文、证据、影响分类及资源评测器。程序可以评测单份结果，也可以运行成对及多次重复汇总。人工真值、独立来源和遥测数据需要实际采集。缺失数据返回 `null` 和原因。

可执行指标目录由 `benchmark.evaluators.metric_suite.catalog()` 生成，仓库快照位于 `benchmark/configs/metric_catalog.json`。各指标的分子、分母、来源、适用性和缺失原因继续采用统一结构。

## 新增及修复

| 内容 | 实现位置 |
|---|---|
| 研究方向覆盖、方向与影响类型矩阵 | `extended_metrics.py` |
| 去重后的真实采用、扩展、正面评价关系数 | `extended_metrics.py` |
| 完整候选集合上的分类 Precision、Recall、F1 | `extended_metrics.py` |
| 正确保留未知率、任务完成度、预算遵守率 | `extended_metrics.py` |
| 可选 60% 客观分与 40% Judge 分 | `extended_metrics.py` |
| 多次运行均值、样本方差、标准差和缺失登记 | `run_statistics.py` |
| 跨案例 Alpha 和统一匿名身份后的胜率 | `judge_aggregation.py` |
| 单报告评测、多 Judge 汇总及家族敏感性 | `single_report.py` |
| 结构化错误诊断与人工校准连接 | `llm_judge.py`、`human_calibration.py` |
| 非有限资源数值拒绝、零分母及缓存一致性 | `cost_evaluator.py`、`metric_registry.py` |
| 指标目录、跨案例聚合和结果合并命令 | `metric_suite.py` |

客观评测版本更新为 `0.4.1-dev`。历史结果保持原版本，未重新标记。新增诊断 Prompt 使用独立的 `diagnostics-v1` 后缀，混合 Prompt 版本禁止聚合。

## 单份报告评测

在仓库根目录执行以下命令。路径中的文件需要使用实际材料。

```powershell
python -X utf8 -m benchmark.evaluators.single_report --report report.md --common D:\NLPP1\CitationClaw-evaluator\private\common.json --providers benchmark/configs/judge_providers.yaml --output D:\NLPP1\CitationClaw-evaluator\private\single_review_01
```

`common.json` 包含 `task`、`original_public_task`、`evidence`、`checks`、`reference_labels`。这些材料必须独立整理，并与报告采用相同任务。API 密钥沿用 Provider 配置指定的环境变量。

此入口仅运行 Pointwise，不要求另一份报告。输出包含冻结代码、输入、调用原文和 `pointwise_results.json`。初始化失败及重试失败仍占计划裁判分母。已知生成模型家族可通过 `--participant-family DeepSeek` 指定，可重复提供。

诊断默认开启。`assessment_labels` 保存错引、虚构、背景引用与实质影响三项模型判断，每项包含标签、理由和证据编号。旧版流程可使用 `--without-diagnostics`。这些标签可接入开发集人工校准，不能作为客观 Gold。

入口同时生成空白 `human_ratings.csv`。由真人按同一 Rubric 填写后，可通过下列命令计算单报告的开发集校准结果。程序核对输入包哈希，单报告无需填写成对胜负字段。

```powershell
python -X utf8 -m benchmark.evaluators.human_calibration --ratings human_ratings.csv --packet input.json --single-results pointwise_results.json --output calibration.json
```

## 客观评测补充输入

继续使用 `benchmark.evaluators.evaluate_run`，它要求独立审核文件位于私有评测域，并核验提交文件哈希。

公共任务可新增以下字段。

```json
{
  "research_directions": ["语音识别", "语音合成", "口语对话系统"],
  "completion_requirements": ["report_present", "all_candidates_accounted"],
  "limits": {
    "representatives": 3,
    "wall_seconds": 300,
    "tokens": 100000
  }
}
```

这是输入结构示例，预算和要求应在实际评测前冻结。独立审核文件可以增加以下数组。

| 字段 | 每条记录需要的内容 |
|---|---|
| `direction_labels` | `target`、`citing`、`directions` |
| `impact_labels` | `target`、`citing`、`labels`、`method`、`reviewer` |
| `abstentions` | `id`、`should_abstain`、`did_abstain`、`method`、`reviewer` |
| `completion_checks` | `id`、`passed`、`method`、`reviewer` |

后三类语义或完成判定使用独立真人审核，`method` 为 `human_verified`。完成检查的 `id` 必须来自冻结的 `completion_requirements`。审核文件仍必须满足原有整体来源和输入哈希校验。程序无法证明填写者的现实身份，私有存储与人工审核流程仍有必要。

`impact_labels` 的标签取值沿用 `metric_registry.TYPES`。`relation_*` 分类指标要求范围内每条候选关系都有独立标签，未提交关系保留在召回率分母。原有不带此前缀的分类指标继续评价已提交证据单元，两种口径分别输出。

方向矩阵展开为 `impact_matrix.<研究方向>.<影响类型>`，每格统计独立核实且去重的引用关系。相同关系的多条原文不会重复增加该格。

任务成功与提交成功分开输出。`submission_success_rate` 仅表示提交状态正常且报告非空。`task_success_rate` 还要求冻结的最低完成条件全部通过独立审核，缺少审核时保持未知。超时、失败及范围违规保持失败，部分有效证据仍可计量。

预算支持 `wall_seconds`、`tokens`、`cost_usd`、`network_requests`、`tool_calls`，分别读取 `seconds`、`tokens`、`actual_cost_usd`、`http_requests`、`tool_calls`。任何已知超限得到不遵守，全部配置上限均有观测且未超限才得到遵守。观测遵守不能证明已经实施硬性隔离或强制终止。

## 重复运行与跨案例汇总

```powershell
python -X utf8 -m benchmark.evaluators.run_statistics repeated_runs.json repeated_summary.json
python -X utf8 -m benchmark.evaluators.metric_suite aggregate-pairs private_pair_packet.json pair_summary.json
```

重复运行文件包含 `planned_run_ids` 和 `runs`。每个运行具有 `run_id`、`status`、`metrics`、`group`。分组要求 `task_id`、`mode`、`system`、`cache`、`protocol_version`、`metric_version`，取值均为非空字符串。协议应唯一绑定模型、Prompt、数据和预算配置。缺失运行单独列出，失败运行保留，未知值不补零。方差使用样本方差，样本少于两条时为空。

跨案例文件包含 `votes`、`participant_families`、`identities`。`identities` 将每个案例的随机 X/Y 映射到同一对全局匿名编号，避免随机化造成错误汇总。映射与输入包应保存在私有评测域。每个案例先独立聚合，Alpha 仅使用至少两个具有多裁判有效结果的案例。全员恒定标签导致期望分歧为零时，Alpha 保持为空。

## 可选综合分

```powershell
python -X utf8 -m benchmark.evaluators.metric_suite combine objective_metrics.json pointwise_results.json combined_results.json --enable-experimental-composite
```

程序核对原始报告哈希和公共任务哈希。旧产物缺少绑定字段时拒绝合并，需要使用新版入口重新生成相应产物。客观分沿用 `metric_registry.WEIGHTS`，总分按 60% 客观分与 40% Judge 分计算，任何组成指标缺失都不重新分配权重。未显式启用时只保留独立结果。

## 验证边界

新增测试使用合成样例和模拟 Provider，仅验证计算、结构和失败路径，不生成真实实验评分。完整回归日志见 `docs/benchmark/metric_completion_tests.txt`。本次未新增联网 Judge 调用，未填写人工评分，未改写封存实验结果。实际 API 费用和网络流量依赖外部可审计遥测，无法从报告文字可靠恢复。人工校准仍须由真人完成。
