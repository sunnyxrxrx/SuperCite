# CitationClaw-plus · 学者引用调查智能体

输入学者的论文署名、机构和研究方向，查找代表作与后续施引论文，定位引用原句，判断用途、研究依赖和态度，再核验参与这些论文的知名学者。报告可以离线浏览，外部证据链接需要联网。

[作业要求](docs/作业要求.pdf) ·  [入门与开发指南](docs/GETTING_STARTED_ZH.md) · [阶段设计](docs/GETTING_STARTED_ZH.md#阶段与代码)

## 环境配置

```bash
git clone https://github.com/sunnyxrxrx/CitationClaw.git
cd CitationClaw
conda env create -f environment.yml
conda activate citationclaw
pip install -e ".[planning]" --index-url https://pypi.org/simple
```

首次运行前下载 SPECTER2 编码器和适配器

```bash
python -c "from huggingface_hub import snapshot_download as get; get('allenai/specter2_base', local_dir='model/specter2_base'); get('allenai/specter2', local_dir='model/specter2')"
```


## 配密钥

在根目录新建无扩展名的 `api` 文件，替换占位符。OpenAlex 路线不需要 S2 或 ScraperAPI 密钥。

```dotenv
DEEPSEEK_API_KEY=替换为你的DeepSeek密钥
OPENALEX_API_KEY=替换为你的OpenAlex密钥
```

```bash
python scripts/setup_deepseek.py --configure
```

程序从本地 `config.json` 读取配置。修改 `api` 后重新配置。不要分享这两个文件。模型推理、联网核验及索引请求可能产生费用，默认复用缓存。

## 快速开始（全自动模式）

输入 **学者名、机构、研究方向**

以上海交通大学俞凯为例，机构 ID 为 `I183067930`。

```powershell
python scripts/run_scholar.py openalex --name "Kai Yu" --institution I183067930 --direction "语音识别、语音合成、口语对话系统、语音语言建模" --top-n 30 --auto
```

默认从 30 篇候选作中选取至多 10 篇，每篇预查至多 100 条施引记录，共安排至多 50 篇独立施引论文。

打开终端打印的 `data/scholar-result-*/scholar_dashboard.html`。从**调查概览**进入代表作品、知名学者、引用证据、统计与图谱。点击重点案例可以回到原句和页码。调查基于有限样本，作者共同署名不能证明某句话出自该作者。

## 其他入口

更多运行方法参见[Getting Started](docs/GETTING_STARTED_ZH.md#分步运行)，例如

- 需要人工核对或调节预算时去掉 `--auto`，按里面的[分步运行说明](docs/GETTING_STARTED_ZH.md#分步运行)继续。


- 已知 OpenAlex 作者 ID 时可执行 `python scripts/run_scholar.py openalex A5043098653 --top-n 30 --auto`。请先检查该档案是否混入同名作者。
- Semantic Scholar 路线在同一环境另行准备 [S2AND 资源](docs/AUTHOR_DISAMBIGUATION_ZH.md)。分组后需要人工确认。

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
