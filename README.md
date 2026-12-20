
# <img src="./docs/assets/supercite-icon.svg" width="32" height="32" align="absmiddle" alt=""> SuperCite · 面向学者学术影响力调研的自主智能体

[技术报告](docs/技术报告.pdf) · [中枢智能体介绍](docs/GETTING_STARTED_ZH.md) · [工具模块介绍](docs/phases/README.md)

**SuperCite**是一个学者学术影响力调研的智能体，它以大模型为决策中枢，配合各种工具，协同完成代表作选取、施引论文精读、引用意图分析、知名学者核验和开源生态调研，最终生成可溯源的学术影响力报告。

![alt text](docs/assets/architecture.png)

SuperCite不是一个固定编排的Workflow，它的中枢智能体能根据调查目标、已有证据和剩余预算**自主规划**后续行动，并通过程序化约束保障执行的可靠性与可控性。

## 环境配置

```bash
git clone https://github.com/sunnyxrxrx/CitationClaw.git SuperCite
cd SuperCite
conda env create -f environment.yml
conda activate supercite
```

环境文件会安装 Python 3.11、项目和排序依赖。接下来的命令都在仓库根目录、已激活的环境中执行。首次运行前下载 SPECTER2 编码器和适配器：

```bash
python -c "from huggingface_hub import snapshot_download as get; get('allenai/specter2_base', local_dir='model/specter2_base'); get('allenai/specter2', local_dir='model/specter2')"
```


## 配置密钥

在仓库根目录的 `api` 文件中填写 DeepSeek 和 OpenAlex 密钥。自然语言调查走 OpenAlex，不需要 S2 或 ScraperAPI 密钥。

```dotenv
DEEPSEEK_API_KEY=替换为你的DeepSeek密钥
OPENALEX_API_KEY=替换为你的OpenAlex密钥
```

```bash
python scripts/setup_deepseek.py --configure
```

脚本默认使用 `deepseek-flash`，把配置写入本地 `config.json`。修改 `api` 后重新执行配置命令。不要把这两个文件提交到 Git。调查默认复用缓存，可能计费的 OpenAlex Content TEI 默认关闭。

## 实时调查工作台

激活环境并配置密钥后，在项目根目录启动服务。

```powershell
python scripts/run_scholar.py web
```

访问本地工作台（ http://127.0.0.1:8765
）。点击「新建调查」输入自然语言需求，展开「调查预算」可设置上限。任务在独立进程运行，关闭网页后仍会继续。命令行启动的调查同样会出现在左侧列表，暂停后可从网页或命令行恢复。


<details>
<summary>其他入口</summary>


#### 从终端运行

```bash
python scripts/run_scholar.py investigate "调查上海交通大学（I183067930）俞凯 Kai Yu 的 VoiceFlow，只查这一篇代表作。后续论文是否采用或扩展了它的方法？有没有明确正面评价？" --budget 2 --attempt-limit 4 --target-count 1
```

`--budget 2` 最多完成 2 篇有效精读：找到并完成判读的非自引论文才计入。`--attempt-limit 4` 最多尝试 4 篇不同的施引论文，下载或定位失败也计入尝试。未指定尝试上限时，默认为有效精读上限的两倍。`--target-count 1` 最多调查一篇代表作。要查多个方向，在需求里列出方向并相应提高预算。

打开终端打印的结果目录：

- `scholar_dashboard.html`：最终报告，可查看代表作、引用用途、原文位置和署名核验结果。
- `investigation.html`：逐轮工具调用、决策依据和执行结果。运行期间也可以打开，刷新后查看新进展。
- `run_manifest.json`：运行状态、实际精读数、尝试数和停止原因。


如果终端显示调查已暂停，把下面的目录换成终端打印的原调查目录。恢复会沿用原需求、参数和已保存的证据，不用重新输入。

```bash
python scripts/run_scholar.py resume "data/scholar-result-实际目录"
```


#### 先核对作品清单
输入论文署名和机构，也可用已确认的 OpenAlex 作者 ID 代替 `--name` 和 `--institution`。不加 `--auto` 时先生成 `selected_publications.json` 供人工检查；加 `--auto` 则直接把生成的清单交给 Agent，使用清单模式继续调查。

```bash
python scripts/run_scholar.py openalex --name "Kai Yu" --institution I183067930 --direction "语音识别、语音合成、口语对话系统" --top-n 30
```

#### 拿已有清单运行
把路径换成选作步骤打印的清单，可以单独设置预算；`--plan-only` 只预览静态选取，不精读。

```bash
python scripts/run_scholar_pipeline.py --selection-file "data/openalex-selection-实际目录/selected_publications.json" --target-count 3 --budget 10
```

- **Semantic Scholar / S2AND**：在同一个 Conda 环境里准备 [S2AND 资源](docs/AUTHOR_DISAMBIGUATION_ZH.md#3-环境与-api)，用 `run_scholar.py s2` 按作者 ID 分组，确认组后再继续调查。需要 S2 密钥时在同一 `api` 文件添加 `S2_API_KEY` 并重新配置。

</details>

## 项目来源

SuperCite 借鉴了 [CitationClaw](https://github.com/VisionXLab/CitationClaw) 的相关工具，新增中枢智能体的跨作品调查调度、引文与学者核验及实时工作台。原项目作者与许可见 [LICENSE](LICENSE)。
