# 从学者姓名到引用调查报告



## 自然语言调查

```powershell
python scripts/run_scholar.py investigate "调查上海交通大学（I183067930）俞凯 Kai Yu，只看2024年的语音合成工作，重点关注方法采用和扩展。"
```

[主 Agent 设计、调用方式和恢复命令](plans/supervisor.md)。作品发现时先按用户指定的年份和方向筛选。重点关注的领域优先展示，明确无关的备选需主动查询。主 Agent 自主选择哪些作品获取施引，随后建立精读队列。

### 查看调查过程

打开结果目录下的 `investigation.html`，或点击 `scholar_dashboard.html` 中的「查看完整调查过程」。每轮结束后刷新即可查看最新进展。按轮次展开主模型的提示词、上下文、工具定义、模型输出和纠错记录，再对照实际执行参数、日志、进展和工具返回值。看板包含用户输入和论文材料，分享前请核对内容。

自然语言调查中，`--budget 2 --attempt-limit 4` 表示最多完成 2 篇有效精读，最多尝试 4 篇不同施引论文。默认尝试上限为有效精读上限的两倍。已定位并完成分析的非自引证据计入有效精读，背景引用也算。下载或定位失败只占尝试次数，主 Agent 可从剩余候选中补选。两篇论文存在共同署名作者时按自引过滤，优先核对同一索引的作者 ID，缺少可比 ID 时以完整姓名匹配。

## 分步运行

从项目根目录启动。选择以下三条路线之一，同一轮选作和施引检索使用同一个索引。

**按论文署名检索 OpenAlex**

```powershell
python scripts/run_scholar.py openalex --name "Kai Yu" --institution I183067930 --direction "语音识别、语音合成、口语对话系统、语音语言建模" --top-n 30
python scripts/run_scholar.py openalex --name "Lu Chen" --institution I183067930 --direction "自然语言处理、对话系统、大语言模型、多模态语言模型" --top-n 30
```

两条命令分别调查两人，任选一条。使用论文上的英文署名，机构可用 OpenAlex ID 或可唯一匹配的全名。程序搜索正反两种姓名顺序，在同一条作者署名上核对机构，按作品 ID 和 DOI 去重。作者 ID 缺失时仍能通过署名入选，`target_author_index` 从 0 开始记录作者位置。

方向筛选先看标题和主题，仅对不确定且有摘要的候选补看摘要前 2200 字符。`data/openalex-selection-*/openalex_candidates.json` 保存方向标签（2 相关、1 待确认、0 无关）。相关与待确认作品一起按被引量取前 N 篇。同名同校同方向可能混入其他人的作品，机构变动或缺失也会导致漏检。检查同目录的 `selected_publications.json`，必要时删除误选条目。

**按 OpenAlex 作者 ID**

```powershell
python scripts/run_scholar.py openalex A5043098653 --top-n 30
```

仅按对应档案取作品，不跨作者 ID 搜索。两种 OpenAlex 命令都可追加 `--auto` 直接按默认预算跑完。

**按 Semantic Scholar 作者 ID 分组**

先在根目录的 `api` 文件中按需增加 `S2_API_KEY=你的密钥`，再运行 `python scripts/setup_deepseek.py --configure`。匿名请求可能限流。首次使用 S2AND 需要另行下载姓名计数和语言识别文件。

```powershell
python scripts/setup_s2and_assets.py
python scripts/run_scholar.py s2 47841301
python scripts/run_scholar.py s2 resume "data/disambiguation-实际目录" "实际组ID"
```

查看终端给出的分组清单再替换最后一行的占位符。可同时传多个组 ID，确认后自动进入调查。分组只能覆盖已有有效特征的候选签名，限流时注意报告中的覆盖范围。详见 [S2AND 消歧](AUTHOR_DISAMBIGUATION_ZH.md)。

### 从清单控制预算

将路径替换为选作步骤打印的文件路径。S2 已确认的清单也可用。

```powershell
python scripts/run_scholar_pipeline.py --selection-file "data/openalex-selection-实际目录/selected_publications.json" --per-paper-max 100 --target-count 10 --budget 50
```

| 参数 | 默认值 | 影响 |
|---|---:|---|
| `--top-n` | 30 | 生成作品清单时限定候选数量。已有清单决定本轮输入范围 |
| `--per-paper-max` | 100 | Phase 1 每篇候选作采集施引记录的上限 |
| `--target-count` | 10 | Phase 1.5 最多选多少篇代表作 |
| `--max-rounds` | 30 | 从任务理解完成后开始计算决策轮数 |
| `--budget` | 50 | 有效精读的独立施引论文上限。候选或尝试次数不足时可能无法达到 |
| `--downstream-top-k` | 10 | 计算一篇目标作的下游影响力时累加前 K 条关系 |
| `--direct-top-n` | 2 | 总被引、年均被引、一作被引三类各自直通名额，0 关闭 |
| `--max-per-target` | 10 | 每篇目标作主动分配的施引名额上限。已选论文与其他作品的关系一并保留 |

例如，一篇施引论文同时引用 F5-TTS 和 UniCATS，预算只扣一篇，后续按两条关系分别判读。正文多次引用同一篇作品时还会有多个证据位置。

## 阶段与代码

一次调查从目标学者的姓名、机构和研究方向，或已有的作者 ID 开始，最终回答三个问题：**哪些作品有代表性？后续论文如何引用这些作品？哪些知名学者参与了这些后续论文？**

### 总体流程

目标学者参与发表的作品称为**目标论文**，引用它的后续论文称为**施引论文**。

学者调查默认由 [Supervisor](plans/supervisor.md) 调度。下图展示业务阶段和信息来源。首批精读后，系统会反复检查缺口，决定下一步。

1. 任务解析与候选探索。根据身份线索、时间和方向筛选作品，主模型自主选择哪些作品查施引。
2. 调查与补查。每轮只调用一个工具，可批量处理多个对象。工具执行完立即返回观察，按需重排队列或补查。
3. 结束与归纳。主模型逐项说明完成情况，程序校验证据后统一导出。如达到硬上限，保留实际覆盖和未知情况。

下图保留原阶段的业务依赖，实际决策顺序见每次调查目录中的 `agent/events.jsonl`。

![学者引用调查流程与各阶段信息来源](diagrams/workflow.svg)



### 各阶段文档

| 阶段 | 方案与变更记录 |
|---|---|
| **0 · 确认作品归属** | [作品归属与候选清单](phases/phase0.md) |
| **1 · 检索施引论文** | [施引检索与采集范围](phases/phase1.md) |
| **1.5 · 联合选取** |  [代表作与精读预算](phases/phase1-5.md) |
| **2 · 准备全文** | [自引、全文与作者资料](phases/phase2.md) |
| **3 · 判读引用** |  [正文定位与引用判读](phases/phase3.md) |
| **4 · 核验学者** |  [学者核验与统一导出](phases/phase4.md) |
| **5 · 生成报告** | [报告与证据回查](phases/phase5.md) |

### 代码入口

[命令入口](../scripts/run_scholar.py) 调用 [主循环](../citationclaw/agent/supervisor.py)，由 [模型](../citationclaw/agent/decision.py) 决定下一步，[运行时](../citationclaw/agent/runtime.py) 装载依赖和执行工具。

## 调试与复跑

每次调查新建 `data/scholar-result-*/`。优先查看 `run_manifest.json` 的 `status`、`error`、`scholar_verification` 与 `run.log`。流程完成不保证每篇论文有 PDF，也不保证每位候选人通过核验。

| 想核对什么 | 在结果目录查看 |
|---|---|
| 调度依据、消耗与停止原因 | `agent/contexts/N.json`、`agent/events.jsonl`、`agent/state.json` |
| 选了什么、为什么入选 | `candidate_publications.json`、`selected_publications.json`、`phase1_5/investigation_plan.json` |
| 目标作品的贡献 | `phase1_5/profiles.json` |
| 作者、自引和 PDF | `phase2_metadata.jsonl`、`phase2_pdf_authors.jsonl` |
| 每条关系及原文位置 | `scholar_citing_desc.jsonl`、`scholar_citing_desc.evidence.jsonl` |
| 逐位作者的核验依据 | `phase4/verification_review.md`、`phase4/scholar_profiles.jsonl`、`phase4/search_evidence.jsonl`、`phase4/stats.json` |
| 汇总和机器可读数据 | `scholar_dashboard.html`、`scholar_dashboard.analysis.json`、`scholar_results.json`、`scholar_results_with_citing_desc.xlsx` |
| 模型调用量 | `token_usage.json`。计量来自供应商返回的 usage，缓存命中不会产生新调用，网页可用 `--no-token-panel` 隐藏用量 |

1. **先看计划**。给清单命令加 `--plan-only`，预览按全部预算静态选取的清单，在 PDF 阶段前停止。正式运行时，补查决策会改变最终清单。去掉它重新运行会重新采集施引，索引更新可能改变计划。保留初始清单以复现候选范围。
2. **模型缺失**。确保 `model/specter2_base/` 包含编码器及分词器，`model/specter2/` 包含 `adapter_config.json` 和适配器权重。运行时读取本地文件，有 CUDA 时使用 GPU，否则使用 CPU。
3. **索引限流**。核对根目录的 `api` 后重新配置。查看候选采集记录与错误。S2 特征查询可以复用已保存的作者快照和特征缓存。
4. **缓存与成本**。默认复用 `data/cache/` 下的方向判定、贡献、PDF、引用分析和已核验学者档案。`--fresh-cache` 改用运行目录内的下游缓存，会增加请求和模型用量，不会重新执行已完成的作者选作。
5. **开发测试**。在同一个环境中运行 `python -m pip install -e ".[test]"` 安装测试依赖，运行 `python -X utf8 -m pytest -q test`。测试之外，实跑后应比较计划、两份 Phase 2 记录、引用和导出的关系 ID，并检查 HTML 的原句、筛选和来源链接。工作目录含本机路径、论文和搜索记录，分享前请检查内容。
