# LLM Judge 与指标评测模块

本目录公开学术报告质量评测代码，支持单报告评分和匿名成对比较。交付范围包括确定性匿名化、六维百分制评分、位置交换、多模型 Provider、聚合、客观指标和开发集人工校准接口。

这是开发版。人工校准尚未完成，模型评分不能作为人工真值，也不能单凭本模块宣告正式 Benchmark 胜负。

## 安装与离线测试

从仓库根目录运行，Python 版本为 3.11。

```powershell
python -m pip install -r benchmark/requirements-judge.txt
python -X utf8 -m unittest discover -v -s benchmark/tests -p "test*.py"
```

离线测试不调用收费模型。使用临时合成数据的测试与本地私有归档复验分开，未分发的私有归档测试会跳过。公开包不含参赛 Agent 运行器、私有证据、Gold 标签、匿名身份映射、模型密钥或原始调用日志。

## 单报告评分

```powershell
python -X utf8 -m benchmark.evaluators.single_report --help
python -X utf8 -m benchmark.evaluators.single_report --report report.md --common ../CitationClaw-evaluator/private/common.json --providers benchmark/configs/judge_providers.yaml --output ../CitationClaw-evaluator/private/review_01
```

API 密钥通过 Provider 配置中的 `api_key_env` 指定的环境变量提供。配置中的模型名称需要在运行时确认是否仍可调用。代码不会自动安装本地模型，远程 Provider 不要求安装 Torch 或 Transformers。

`common.json` 由独立评测者整理，包含 `task`、`original_public_task`、`evidence`、`checks`、`reference_labels`。`task.mode` 使用已有编码，A 表示自主调查，B 表示固定候选模式。报告和证据均视为待评数据。

独立材料和输出目录必须位于仓库相邻的 `CitationClaw-evaluator/private` 下。该路径检查仅用于避免混用目录，真正的数据隔离仍需文件权限和运行环境保障。

输出包含输入与代码快照、原始调用记录、结构化评分及空白人评表。新调用会消耗 API 额度。超出上下文预算时返回不完整，不截断报告后评分。

## 成对评审

`benchmark.evaluators.llm_judge.assess()` 接收两个匿名报告，分别执行 Pointwise 和两轮独立位置交换。`judge_pair` 提供对已规范化运行目录的准备和运行入口。两份输入须具有匹配任务、模式、重复编号和运行配置。

```powershell
python -X utf8 -m benchmark.evaluators.judge_pair --help
python -X utf8 -m benchmark.evaluators.metric_suite aggregate-pairs --help
```

位置不一致和证据不足结果保留，不强行选胜者。跨案例汇总要求评测器提供统一匿名身份映射。映射不提供给 Judge。

## 指标与校准

- `configs/metric_catalog.json` 列出全部已实现指标字段。
- `configs/judge_rubric.yaml` 固定六维权重及评分锚点。
- `evaluators/objective_metrics.py` 计算独立证据和遥测支持的客观指标。
- `evaluators/human_calibration.py` 计算 MAE、Spearman、胜负一致率和错误识别指标。
- `evaluators/run_statistics.py` 汇总重复运行，保留失败及缺失。
- [完整接口说明](../docs/benchmark/METRIC_SUITE.md) 提供数据结构及命令。

缺失独立证据、真实费用、完整遥测或人工标签时，相关指标保持 `null` 并记录原因。综合分默认关闭，启用时需要全部客观组成指标，不能补零或重新分配缺失权重。

历史实验辅助模块 `score_smoke`、`judge_runs`、`judge_delivery`、`judge_validation`、`body_audit.audit` 依赖未公开归档。常规评分请使用 `single_report`、`judge_pair` 和 `metric_suite`，公开包不附带历史实验结果。

## ?? v2 ????

????? v2 ?????? [llmjudge_v2](llmjudge_v2/README.md)??? `python -m benchmark.llmjudge_v2.llmjudge_v2 --help` ??????????????????????????????????????????????

## [LLMJudge v3.1](llmjudge_v3_1/README.md)

Run `python benchmark/llmjudge_v3_1/judge31.py --help` for the standalone 30-item course evaluator.
