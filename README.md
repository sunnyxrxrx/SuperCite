# CitationClaw-plus · 学者引用调查智能体

输入学者的姓名、机构和调查需求，Agent 制定首轮计划、试读各代表作的施引并跨作品分配追加预算，定位后续论文的引用原句，判断引用用途、影响和态度，并核验相关署名作者。报告可以离线浏览，外部原文和身份来源链接需要联网。

[作业要求](docs/作业要求.pdf) · [Agent 如何从输入走到报告](docs/GETTING_STARTED_ZH.md) · [工具接口](docs/phases/README.md)

## 环境配置

```bash
git clone https://github.com/sunnyxrxrx/CitationClaw.git
cd CitationClaw
conda env create -f environment.yml
conda activate citationclaw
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

访问 [本地工作台](http://127.0.0.1:8765)。点击「新建调查」输入自然语言需求，展开「调查预算」可设置上限。任务在独立进程运行，关闭网页后仍会继续。命令行启动的调查同样会出现在左侧列表，暂停后可从网页或命令行恢复。

中间按轮次显示模型决策、工具执行和结果。展开调用可查看输入输出，点击右侧作品可筛选时间线。命中缓存时不会产生新的模型调用。旧任务只回放已保存的记录。每次新调查的事件保存在结果目录的 `agent/events.jsonl`，详情保存在 `agent/event_details/`。这些文件包含请求、论文内容和执行记录，请仅在本地使用，分享前检查隐私信息。

## 快速开始

从学者检索开始，不需要先准备作品清单。首次可以只调查上海交通大学俞凯的 VoiceFlow，确认索引、全文获取和报告都能跑通：

```bash
python scripts/run_scholar.py investigate "调查上海交通大学（I183067930）俞凯 Kai Yu 的 VoiceFlow，只查这一篇代表作。后续论文是否采用或扩展了它的方法？有没有明确正面评价？" --budget 2 --attempt-limit 4 --target-count 1
```

`--budget 2` 最多完成 2 篇有效精读：找到并完成判读的非自引论文才计入。`--attempt-limit 4` 最多尝试 4 篇不同的施引论文，下载或定位失败也计入尝试。未指定尝试上限时，默认为有效精读上限的两倍。`--target-count 1` 最多调查一篇代表作。要查多个方向，在需求里列出方向并相应提高预算。

打开终端打印的结果目录：

- `scholar_dashboard.html`：最终报告，可查看代表作、引用用途、原文位置和署名核验结果。
- `investigation.html`：逐轮工具调用、决策依据和执行结果。运行期间也可以打开，刷新后查看新进展。
- `run_manifest.json`：运行状态、实际精读数、尝试数和停止原因。

### 恢复中断的调查

如果终端显示调查已暂停，把下面的目录换成终端打印的原调查目录。恢复会沿用原需求、参数和已保存的证据，不用重新输入。

```bash
python scripts/run_scholar.py resume "data/scholar-result-实际目录"
```

## 其他入口

- **先核对作品清单**：输入论文署名和机构，也可用已确认的 OpenAlex 作者 ID 代替 `--name` 和 `--institution`。不加 `--auto` 时先生成 `selected_publications.json` 供人工检查；加 `--auto` 则直接把生成的清单交给 Agent，使用清单模式继续调查。

```bash
python scripts/run_scholar.py openalex --name "Kai Yu" --institution I183067930 --direction "语音识别、语音合成、口语对话系统" --top-n 30
```

- **拿已有清单运行**：把路径换成选作步骤打印的清单，可以单独设置预算；`--plan-only` 只预览静态选取，不精读。

```bash
python scripts/run_scholar_pipeline.py --selection-file "data/openalex-selection-实际目录/selected_publications.json" --target-count 3 --budget 10
```

- **Semantic Scholar / S2AND**：在同一个 Conda 环境里准备 [S2AND 资源](docs/AUTHOR_DISAMBIGUATION_ZH.md#3-环境与-api)，用 `run_scholar.py s2` 按作者 ID 分组，确认组后再继续调查。需要 S2 密钥时在同一 `api` 文件添加 `S2_API_KEY` 并重新配置。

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
