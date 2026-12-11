
## 环境配置

```bash
git clone https://github.com/sunnyxrxrx/CitationClaw.git
cd CitationClaw

conda create -n citationclaw python=3.11
conda activate citationclaw
python -m pip install -e . --index-url https://pypi.org/simple
```

#### 首次准备 S2AND （可选，用Semantic Scholar需要）
这个模型用于对重名学者的论文进行聚类。使用下面命令下载并校验模型所需资源。

```bash
python scripts/setup_s2and_assets.py
```


## 配密钥

在项目根目录的 `api` 文件里填写密钥，不加引号。没有 Semantic Scholar 密钥就省略第三行：

```dotenv
DEEPSEEK_API_KEY=你的实际密钥
OPENALEX_API_KEY=你的实际密钥
S2_API_KEY=你的SemanticScholar密钥（可选）
```

```bash
python scripts/setup_deepseek.py --configure
```

这条命令会把两把密钥一起写入 `config.json`，模型默认用 `deepseek-flash`。程序读 `config.json`，不读 `.env`。

验证 DeepSeek 密钥，可以执行 `python scripts/setup_deepseek.py --check`发真实请求。



## 运行项目

> [!NOTE]
> 请先阅读[初步系统设计](./docs/GETTING_STARTED_ZH.md)。

我们直接假设能获取到目标学者的ID（怎么获取到还要考虑一下），一个是走Semantic Scholar，一个是走OpenAlex；前者不保证作者ID下面的论文就是该作者本人，所以使用了S2AND进行聚类消歧（参见阅读[聚类系统设计](./docs/AUTHOR_DISAMBIGUATION_ZH.md)）；后者结果的可信度会好一点。


#### 从 Semantic Scholar 作者 ID 开始调查
例如，俞凯（上海交通大学语音）的 S2 候选作者 ID 是 `47841301`：

```bash
python scripts/run_scholar.py s2 47841301
```

程序从 S2 查候选并分组

如果 S2 批量请求持续返回 429，已有有效向量达到候选论文的一半（向上取整，最多要求 100 篇）时，系统会先对已有论文分组并标出覆盖范围。若不够，本轮暂停。两种情况都可从已保存作者快照重试，复用有效向量，继续补查缺失特征。

1. 打开终端给出的 `cluster_review.html`，点击组目录，核对每组论文和合作者，再复制确认的完整组 ID。

2. 执行终端打印的续跑命令，替换为本轮确认的组 ID（有空格要加引号）：

    ```bash
    python scripts/run_scholar.py s2 resume data/disambiguation-本轮目录 "本轮的组 ID"
    ```

如果已确认多个组，可追加多个组 ID。程序在确认范围内自动选被引量最高的 5 篇，每篇最多取 20 条施引，继续下载、分析并生成报告。



#### 从 OpenAlex 作者 ID 开始 （推荐）
俞凯（上海交通大学语音）的OpenAlex ID是``A5043098653``

按 OpenAlex 被引量取候选，`--top-n` 默认取 20 篇。

```bash
python scripts/run_scholar.py openalex A5043098653 --top-n 20
```

核对 `selected_publications.json` 中的作品归属，再按终端给出的 `--selection-file` 命令继续。

施引索引的选择工具和作者代表作选取工具一样，例如，用 OpenAlex 找俞老师的代表作，那么 就继续引用 OpenAlex 找引用他代表作的论文。

<!-- **网页入口**用于按目标论文发起调查。服务启动后打开 `http://127.0.0.1:8000`，按 `Ctrl+C` 停止；端口占用就换 `8001`。

```bash
python -m citationclaw --host 127.0.0.1 --port 8000 --no-browser
```

如果服务在远程机器上，从自己电脑的终端执行 `ssh -N -L 8000:127.0.0.1:8000 主机别名`，再打开同一个地址。 -->

#### 最终报告生成

最终报告在 `data/scholar-result-*/`。浏览器打开 `scholar_dashboard.html`；执行状态和失败原因见 `run_manifest.json` 与 `run.log`。

## 增强模块：学者身份核验与代表作评估（`enhance/`）

原五阶段流水线回答"这篇论文被谁引用了"。`enhance/` 增加的是相反方向的问题：
**"这个人是谁，他最有代表性的工作是哪几篇，判断依据是否站得住"**。

新增代码全部在独立目录，**不修改** `citationclaw/core/`、`citationclaw/skills/`、`citationclaw/app/`
与 `pyproject.toml`，因此原命令（`scripts/run_scholar.py` 等）行为不变。

```
citationclaw/enhance/
├── net.py        统一的 HTTP 层：URL 级缓存、429/5xx 退避、失败显式降级
├── sources.py    OpenAlex / ORCID / 个人主页 / arXiv / Semantic Scholar 适配器
├── identity.py   身份消歧、职位与荣誉抽取、S/A/B/C 分级
├── papers.py     版本去重、六路候选池、100 分多维评分、MMR 选样
├── evidence.py   开放全文贡献句抽取 + 复用 Baseline 的段落级施引证据
├── wording.py    表述修补（奖项名、任职机构、教育误抽）与 dashboard 区块渲染
└── reports.py    身份核验报告与选样报告渲染

scripts/
├── run_identity_resolution.py   身份消歧（TASK1）
├── run_paper_evaluation.py      代表作评估（TASK2）
├── make_figures.py              六张图表（TASK3）
├── make_report.py               图表解读报告 HTML + Markdown（TASK3）
└── merge_into_baseline.py       并回结果目录并注入 dashboard
```

### 依赖变更说明

`pyproject.toml` 的 `dependencies` **未改动**——身份消歧与代表作评估只用标准库与原项目已有依赖。
只有画图需要 `matplotlib` / `numpy`，测试需要 `pytest`，因此单独放在 `requirements-enhance.txt`：

```bash
python -m pip install -r requirements-enhance.txt
```

### 运行前提

密钥沿用原项目方式：项目根目录 `api` 文件或同名环境变量（环境变量优先）。

```dotenv
OPENALEX_API_KEY=你的实际密钥
```

`enhance/net.py` 自己解析 `api` 文件，不经过 `scripts/setup_deepseek.py`，
因此即使 `api` 里只有 `OPENALEX_API_KEY` 也能直接跑（该脚本只认 DeepSeek 相关标签，
遇到未知标签会报 `Unknown credential label`，这是既有行为，本模块未修改它）。

### 1. 身份消歧与职位核验

```bash
python scripts/run_identity_resolution.py \
  --author-id A5043098653 \
  --name "Kai Yu" --name-zh 俞凯 \
  --orcid 0000-0002-7102-9826 \
  --homepage "https://x-lance.sjtu.edu.cn/~kaiyu/" \
  --affiliation "Shanghai Jiao Tong University" \
  --direction "speech recognition" \
  --out "output/identity"
```

输出四个文件：

| 文件 | 内容 |
|---|---|
| `scholar_identity.json` | 合并后的实体、合并边（含锚点/信号/冲突）、分级结果、数据源状态、统计口径 |
| `scholar_aliases.csv` | 姓名与别名（英文/拼音/中文/缩写），每条带来源 |
| `scholar_positions.csv` | 职位/荣誉/奖项/服务任职，字段含 `category`、`status`、年份、`source_url`、`verification_time`、`confidence` |
| `identity_verification_report.md` | 人读报告：实体、合并决策、职位冲突、分级依据、方法与局限 |

判定原则：ORCID / OpenAlex 作者 ID / 个人主页任一锚点一致即合并；无锚点时要求
综合分 ≥0.62 **且** 至少 2 项非姓名证据（机构、方向、共同作者、标识符）；姓名单项权重上限 0.10；
ID 冲突直接判为不同人；仅同名无其他证据进入 `review` 人工队列，**不合并**。

### 2. 代表作评估

```bash
python scripts/run_paper_evaluation.py \
  --author-id A5043098653 \
  --name "Kai Yu" \
  --baseline-dir "data/scholar-result-20261210_214932_091843" \
  --k 8 --pool-size 25 \
  --out "output/papers"
```

`--baseline-dir` 指向原流水线某次运行的结果目录，用于只读取 `scholar_citing_desc.jsonl`
里的段落级施引证据（不重新抓取、不写入）。省略该参数时"后续研究影响"维度退化为 N/A。

输出五个文件：

| 文件 | 内容 |
|---|---|
| `all_papers.csv` | 全部作品（去重后），含版本合并说明 |
| `candidate_papers.csv` | 候选池 25 篇，标注来自哪几条候选路径 |
| `paper_scores.csv` | 逐维得分、依据、覆盖率、置信度 |
| `selected_7_8_papers.json` | 代表作 7–8 篇，含"为什么入选/贡献/影响/后续使用/对比"与证据引用 |
| `selection_report.md` | 人读报告：候选池构成、逐维评分、MMR 选择轨迹、局限 |
| `figure_data.json` | 画图用的聚合数据（供 `make_figures.py` 读取） |

计分口径：六维固定权重（学术影响力 25 / 原创性与创新性 20 / 后续研究影响 20 / 学术认可度 15 /
研究贡献 10 / 持续影响力 10）；引用量、年均引用、归一化引用合成为**一个**复合指标，不重复计权；
拿不到证据的维度记 N/A（不补分），并按 `总分 = 质量分 ×(0.6+0.4×覆盖率)` 施加覆盖率折扣。

### 3. 图表与报告

```bash
python scripts/make_figures.py \
  --data "output/papers/figure_data.json" \
  --out  "output/plot"

python scripts/make_report.py \
  --data     "output/papers/figure_data.json" \
  --selected "output/papers/selected_7_8_papers.json" \
  --out      "output/plot"
```

产出 `fig1`–`fig6` 六张 PNG、图册 `index.html`（图片内嵌，单文件可分享）、
解读报告 `report.html` / `report.md`。图与报告中的数字全部由真实运行结果现算，无模拟数据；
Windows 下若中文显示为方块，脚本会自动在 `Microsoft YaHei / SimHei / Noto Sans CJK` 中挑选可用字体。

### 4. 并回 Baseline 结果目录

```bash
python scripts/merge_into_baseline.py \
  --result-dir "data/scholar-result-20261210_214932_091843" \
  --identity   "output/identity/scholar_identity.json" \
  --papers     "output/papers/selected_7_8_papers.json" \
  --figures    "output/plot" \
  --replace
```

三件事：

1. 把身份与代表作产物复制到 `<result-dir>/enhancement/`，图表进 `enhancement/plot/`；
2. 生成 `expression_repairs.json`（每条修补的规则、前后值、证据原句）与
   `enhance_manifest.json`（输入输出路径、替换前后的 sha256、文件清单）；
3. 在 `scholar_dashboard.html` 顶部注入“身份核验”与“代表作评价”两个区块，
   颜色与字号取自该页已有的 CSS 变量，不引入第二套主题。

不加 `--replace` 时只写 `scholar_dashboard.enhanced.html`，原文件不动；加了则先把原文件
存到 `enhancement/scholar_dashboard.baseline.html` 再覆盖。重复执行会先删旧区块再插入，
多次运行结果一致（`enhance_manifest.json` 的 `dashboard_sha256.before` 记录被替换的版本）。

表述修补只改写法、不改事实：`Paper Award` 按证据句还原为 `Best Paper Award`，
招生语句不再被算成本人教育经历，主席与理事任职的机构从证据句补齐，
同机构的 `Professor` 与 `Distinguished Professor` 合并为一条。每处修改都进
`expression_repairs.json`，可逐条回查。

### 5. 测试

```bash
# 把测试目录指向仓库根（或设 CITATIONCLAW_ROOT 环境变量）
python -m pytest test_enhance -q
```

覆盖九项：中英文身份合并、相似姓名不误合并、当前/历史职位区分、荣誉不误归职位、
论文版本去重、评分可追溯、代表作方向覆盖、API 失败降级、原流水线未被破坏。
其中最后一项会实际执行 `scripts/run_scholar.py --help` 并用 `git status` 断言
`core/`、`skills/`、`app/`、`pyproject.toml` 无修改。
`test_06_wording.py` 另有 9 项，覆盖表述修补规则、HTML 转义与注入幂等。

### 6. 已知限制

- 引用数据是 OpenAlex 快照，分数只在同一批次内可比；跨时间点做绝对比较没有意义。
- 仅依靠开放获取全文判断原创性，拿不到全文的论文该维度为 N/A（本期 25 篇候选里 14 篇可得）。
- 方向标签由主题关键词规则映射，不做语义聚类；未命中的主题保留 OpenAlex 原始英文名。
- 姓名匹配沿用 Baseline 的 `names_match`（姓氏取末词），因此 `"Kai Yu"` 与 `"Yu Kai"` 不匹配；
  enhance 层通过别名表覆盖倒装写法，而不是改动 Baseline 函数。

## 附录：Git 协作

**首次开始任务：** 先更新 `main`，再创建自己的分支。把 `my-branch` 换成你的分支名。

```bash
git switch main
git pull
git switch -c my-branch
```

**之后每次开发前：** 更新 `main`，切回自己的分支，把 `main` 的新改动合进来，再开始修改。

```bash
git switch main
git pull
git switch my-branch
git merge main
```

**改完提交并推送：** 把 `git add` 后面的路径换成本次修改的文件。

```bash
git add <要提交的文件>
git commit -m "[feat]: Update paper download logic"
git push -u origin my-branch
```

同一个分支首次推送用 `-u`，之后直接 `git push`。

**提 PR：** 到团队仓库网页创建 Pull Request，来源选 `my-branch`，目标选 `main`，请队友审阅，审阅通过后合并到主分支 `main`。
