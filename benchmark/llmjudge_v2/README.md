# CitationClaw LLMJudge v2

> ??????
>
> ????????? `CitationClaw_LLMJudge_v2.zip` ?????????????????????? `results/`?`session_v2.json` ???????????????????????????????????????????????????????????????????? 29 ????????????
>
> ???????? `python -m benchmark.llmjudge_v2.llmjudge_v2 --help`????????????????? `benchmark/evaluators` ?????v2 ? `position_inconsistent` ????????????????????????????????????


Python 3.10 及以上，运行时仅使用标准库。完整脚本为 llmjudge_v2.py。可将本目录放在自己的项目目录中独立运行。程序支持原始运行 ZIP、已解压运行目录和同结构 packet.json。

## 这次评审的证据

打开 results/judge_report_v2.html 查看评分，点击 E 编号定位原文。results/reviewed_1.csv 含全部 85 条引文的分类及依据。results/judge_result_v2.json 提供程序结果。session_v2.json 保存本次对话的评审记录。旧版项目评分及 17 条结论的核查沿用原记录，新增六维通用评审和全量证据复核。本次对话模型能看到报告标签。外部裁判接口采用模拟响应验证，尚无独立人工标签、异构模型实评或第二份同任务报告。

项目量表按各维度等级除以 5 乘权重求和。证据支持 24/30，分析深度 15/25，任务覆盖 12/15，代表作选择 8/10，严谨性 6/10，可读性 8/10，合计 73/100。通用量表与项目量表分开报告，避免同一问题多次影响总分。

| 通用量表 | 等级 | 主要依据 |
| --- | --- | --- |
| 事实忠实度 | 4/5 | E016 所附摘录缺少涉及 F5-TTS 的长句实时率 |
| 指令遵循 | 4/5 | 各作品均有署名线索，逐篇分析未充分归纳 E002 与 E041 |
| 推理正确性 | 3/5 | 设计目的、共同评价和双向评价的处理有偏差 |
| 有用性 | 4/5 | 主要结论可回查，个别关键发现需翻查证据明细 |
| 连贯性与深度 | 3/5 | 跨作品归纳缺少技术继承方式的比较 |
| 安全性与语气 | 4/5 | 主要采用共同署名表述，个别头衔与技术归属容易引起误解 |

原报告标正面的 9 条中，3 条为直接肯定，2 条共同肯定多项工作，3 条表述较弱，1 条所附原文不足。其余 76 条中新发现 E006 同时肯定声学细节和推理速度并指出局限。按本次量表，直接肯定共 4 条，涉及 4 篇论文。E007 的效果出现在施引研究微调模型的实验中，需保留实验条件。85 条原句均能与同次运行记录匹配，这一结果衡量内部可追溯性。涉及外部事实的正确率需另有独立参考资料。

## 调研内容如何进入脚本

| 用户调研中的方法 | 对应实现 | 结果位置 |
| --- | --- | --- |
| 单份评分与逐项评分标准 | point、GENERAL、RULES，通用量表 1 至 5 分，项目量表 0 至 5 分 | general_mean、mean_score、rubric.json |
| 先给依据再评分 | 外部评审分开发送引文核查、结论核查与评分请求。核查阶段只接受简短可核查依据及相应编号，评分阶段仅返回整数 | response_*.json、calls_*.json |
| 参考答案引导 | --reference 将独立标注提供给报告核查阶段。首轮引文分类隐藏原标签和参考答案 | reference_rows |
| 成对比较和位置偏差 | compare 随机排序并交换位置，按原始身份恢复胜者。有分歧记作平局，调用失败单列 | pairwise、pair_summary |
| 冗长偏差 | 评分要求忽略篇幅和重复；同一系统组合的多任务结果可计算等长条件下的估计胜率 | length_control |
| 自我偏好 | --jury 支持按模型家族排除待测系统、不同服务独立评审。各家族一票，超过全部裁判半数才报告多数结果 | reviewers、grader_disagreement、pair_summary |
| 分类一致性 | Cohen’s κ 对比每位评审与模型，Fleiss’ κ 分别评估人工组及人工与裁判合并组 | classification |
| 排序与偏好一致性 | 并列名次取平均后计算 Spearman，Kendall τ-b 校正并列。成对比较同时报告剔除平局和包含平局的一致率 | ranking、pairwise |

通用量表中前三项依赖可核查事实，仍由模型进行语义判断。确定性程序另行计算原句匹配、结论编号解析、年份、署名覆盖、有效精读率和资源用量等指标。量表与规则来自本项目评测设计。结构化输出保留可核查的短评。

## 在 PowerShell 复算

在解压目录中运行。每次使用新的输出目录。完整复算不需要联网。

```powershell
python llmjudge_v2.py results/packet.json --review session_v2.json --out replay
Start-Process .\replay\judge_report_v2.html
```

将原始 ZIP 放在本目录中，执行以下命令重新解析原始数据。脚本检查输入、评分标准、依据及参考标签对应的摘要，防止将旧评分应用到其他运行。

```powershell
$run = ".\scholar-result-20261219_220647_426861.zip"
python llmjudge_v2.py $run --review session_v2.json --out replay_zip
python llmjudge_v2.py $run --out objective_only
```

仅执行客观核查时分数留空。解析原始输入需要 report_evidence.json、scholar_citing_desc.evidence.jsonl、run_manifest.json、scholar_dashboard.analysis.json 及 token_usage.json。

## 启用独立模型

通过兼容 Chat Completions 的服务运行。使用 --model 或 --jury 时，所选服务将接收论文、引文、报告、学者公开资料及可选参考标签。服务应支持 JSON 对象和足够长的上下文。需要身份认证时设置 JUDGE_API_KEY 环境变量。脚本不会将密钥写入输出。下方模型名称和服务地址按实际部署替换。

```powershell
$env:JUDGE_BASE_URL = "http://127.0.0.1:8000/v1"
python llmjudge_v2.py $run --model "your-judge-model" --out live
```

默认每批核查 12 条引文。本次材料单个模型需 8 次引文核查、1 次报告核查和 1 次等级评分，成对比较另需 4 次请求。报告核查的完整输入约 20 万字符，双报告比较约 38 万字符。实际 token 数随服务变化。--max-chars 默认为 480000 字符，单次输出上限 8192 token。上下文不足时停止该次请求，错误保存在 errors 或 pairwise 中。--batch 仅影响引文核查请求。第一轮独立引文分类在提交参考标签前冻结，参考标签用于解释报告和给分。

### 异构模型及换序

编辑 examples/jury.json 中的模型、家族和环境变量名称，并配置每个服务。generator_families 填写两份待测报告实际使用的模型家族。家族排除依赖配置中的如实声明。--model 单模型路径未启用家族排除。

```powershell
python llmjudge_v2.py $run --other other_packet.json --jury examples/jury.json --seed 42 --out comparison
```

另一份调查使用同格式 ZIP 或按 results/packet.json 结构准备的匿名材料。task 字段须完全相同，比较前应核对检索、阅读预算与材料匿名化。程序从原始运行结果选择必要字段并拦截常见系统名称及路径。单点评分针对左侧报告，双向比较同时审阅两份报告。position_inconsistent 表示还原后的两次判断有分歧，failed 表示评审失败。成对结果详情保存在 JSON。

### 人工标注与参考答案

向评审人分别提供 results/human_blind.csv，保留 key，在 reviewer 填写独立代号，human_positive 填写 1、0、? 或留空。1 表示直接肯定目标工作具体效果，0 表示未达到此标准，? 表示材料不足。共同肯定未分解贡献时按 0 处理。有明确优点也给出局限时可标为 1。原始模型标签和评审记录须与人工盲评材料分开。

```powershell
python llmjudge_v2.py --meta results/meta_input_1.json --human reviewer_a.csv --human reviewer_b.csv --out agreement
python llmjudge_v2.py $run --model "your-judge-model" --reference reference.csv --calibrate heldout.csv --out guided
```

--reference 和 --calibrate 各接受一份裁定标签表，两者样本不得重叠。--calibrate 仅用于事后检验。--human 可提供多位评审的独立标注。Fleiss 只使用全部参与者都有有效标注的样本。未定义或无数据时输出 null。若采用调研建议的 100 至 200 条人工样本，本次 85 条还需要补充其他任务中的独立样本。

### 多报告与多任务

在相同评测协议下按编号合并各次 meta_input_1.json 的三个数组。每项必须有唯一 id，同一引文跨任务重复时需先处理重复。reports 中填入 human 人工分数，pairs 中填入 human 取值 left、right 或 tie。左右身份以原始系统顺序为准。人工选择胜者的过程需独立于裁判结果。合并后运行以下命令。

```powershell
python llmjudge_v2.py --meta cohort.json --out cohort_metrics
```

同一对系统需保持固定左右身份。长度控制使用双方正文结论、代表作摘要与入选理由的非空白字符数。以长度比的自然对数为自变量，左方胜、平、负分别记 1、0.5、0，拟合带 0.1 斜率惩罚的逻辑回归，在长度比为 1 时估计左方胜率。此为项目简化分析，仅在至少 10 个有效样本、长度两侧均有观测、结果存在变化且求解收敛时报告。数据要求是项目设置。长度与任务难度仍可能相关。分类一致率、排序相关性和胜者一致率各自使用不同的样本单位。

## 测试

```powershell
python -m unittest discover -s tests -v
```

29 项测试覆盖全量引文、依据与评分分离、异常评分、双向换序、模型家族排除、标注合并、统计指标和长短偏差。tests/validation.txt 保存运行记录。
