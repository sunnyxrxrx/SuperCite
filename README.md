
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

增强模块想要解决：**"这个人是谁，他最有代表性的工作是哪几篇，判断依据是否站得住"**。

新代码集中在 `citationclaw/enhance/`。`citationclaw/core/` 

| 文件 | 改动 | 理由 |
|---|---|---|
| `core/exporter.py` | `tag_scholar` 改为调用 `enhance.scholars.level_for` | 层级列是 xlsx、院士/Fellow 人数、层级图的唯一来源，在这里归一，下游自动一致 |
| `core/scholar_search_agent.py` | 解析时校验姓名；分级改为调用同一规则 | 模型的行文（如"经逐条网络搜索核实"）原先会被当成学者写入结果 |
| `core/dashboard_generator.py` | 空层级显示为"未达判定标准"；图表增加该档位 | 原先把"没有证据"默认显示成"知名学者"，是误标的直接原因 |

`skills/`、`app/`、`pyproject.toml` 未改动。

```
citationclaw/enhance/
├── net.py        统一的 HTTP 层：URL 级缓存、429/5xx 退避、失败显式降级
├── sources.py    OpenAlex / ORCID / 个人主页 / arXiv / Semantic Scholar 适配器
├── identity.py   身份消歧、职位与荣誉抽取、S/A/B/C 分级
├── papers.py     版本去重、六路候选池、100 分多维评分、MMR 选样
├── evidence.py   开放全文贡献句抽取 + 复用 Baseline 的段落级施引证据
├── wording.py    表述修补（奖项名、任职机构、教育误抽）与 dashboard 区块渲染
├── scholars.py   学者层级判定唯一实现：姓名校验、荣誉拆分、否定感知、中英文重名合并
├── scholar_table.py  「知名学者画像一览」重建与计数/层级图同步
├── pipeline.py   一条命令的编排入口（主流程调用）
└── reports.py    身份核验报告与选样报告渲染

scripts/
├── run_identity_resolution.py   身份消歧（TASK1）
├── run_paper_evaluation.py      代表作评估（TASK2）
├── make_figures.py              六张图表（TASK3）
├── make_report.py               图表解读报告 HTML + Markdown（TASK3）
└── merge_into_baseline.py       并回结果目录并注入 dashboard
```

## 一条命令跑完

主流程在 Baseline 产出结果目录后自动接上增强：

```bash
python scripts/run_scholar.py openalex A5043098653 --top-n 20
# 核对作者ID等信息后，按终端打印的那行继续
python scripts/run_scholar_pipeline.py --selection-file "data/openalex-selection-xxx/selected_publications.json" --per-paper-max 5

```

- 默认执行：身份核验 → 代表作评价 → 图表 → 并回看板（含「知名学者画像一览」重建），
  产物写入 `<result-dir>/enhancement/`，过程文件在 `<result-dir>/_enhance/`；
- `--no-enhance` 只跑 Baseline；
- `--target-homepage https://…` 提供主页时身份核验多一路来源；不提供则只用 OpenAlex / ORCID / S2，
  报告里会注明来源范围，不臆测头衔；
- `--enhance-papers 7` 调整代表作篇数；
- 增强阶段出错不推翻 Baseline 结果，原因写进 `run_manifest.json` 的 `enhancement` 字段。

### 学者层级判定口径

层级判定只有一份实现（`enhance/scholars.py`），解析、导出、看板三处共用：

| 层级 | 判定依据（荣誉原文命中即成立） |
|---|---|
| 两院院士 | 中国科学院院士、中国工程院院士（含外籍）、两院院士 |
| 其他院士 | 其他国家级科学院/工程院院士、`Fellow of the … Academy`、NAE / NAS / FRS |
| 重大奖项 | 图灵奖、诺贝尔奖、菲尔兹奖、沃尔夫奖、阿贝尔奖、国家三大奖、Best Paper（入围不计） |
| Fellow | IEEE / ACM / ACL / AAAI / ISCA / IAPR / CCF 等学会 Fellow，兼容 `Fellow of the IEEE` 语序 |
| 国家级人才 | 杰青、优青、长江学者、万人计划（全称与简称都认；省市级不计） |
| 知名机构核心 | 顶级机构的首席科学家、研究副总裁、实验室主任 |
| 大学领导层 | 校长、院长、系主任、Dean |
| 未达判定标准 | 以上都不成立，或荣誉串本身是否定句 |

- 否定感知：`无 / 未 / 不符合 / 未确认 / 已排除` 所在子句不产生正向层级；
- 同一人多条荣誉取优先级最高的一项；中英文写法按拼音归一键 + 机构一致性合并，
  展示为 `张亚勤（Ya-Qin Zhang）`，同一拼音但机构不同的按两个人处理；
- 空层级不再写成"知名学者"，一律显示"未达判定标准"，且不计入院士/Fellow 人数；
- 已有结果目录可用 `python scripts/merge_into_baseline.py … --sync-scholars` 重建表格、
  层级图与页面上的人数，不重跑大模型。

### 年份与状态口径

- 年份按原文读：`2019–2024`、`2019–present`、`2019 年至今` 都算区间；教育经历只写授予年（`2006`）；
- “2012 年加入/创立某机构”记为该机构的起始年，挂到同机构的现任职位上，页面显示 `2012 起†`，
  脚注说明它不是头衔单独的授予年；来源页没写年份的记 `未载`，不做推算；
- 状态列按类别给词：职位为在任/已结束，荣誉为获得，奖项为获奖，学位为已毕业；
  来源既无时态也无年份的记“未载明”；
- 奖项按原文还原全名（`ISCA Computer Speech and Language Best Paper Award`），
  不被压缩成统一的 `Paper Award`。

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
