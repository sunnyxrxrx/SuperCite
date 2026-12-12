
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

## Token 用量统计

主流程运行时会在进程内拦截 `chat.completions.create`，把每次响应自带的 `usage` 累加下来。
它不改请求、不改返回、不吞异常；供应商标没有返回 usage（流式调用）时只记次数，不推算 token。

- 终端：运行结束打印「Token 用量汇总」，含 prompt / completion / 合计 / 均次，按模型和业务阶段两块分布；
- 文件：结果目录写 `token_usage.json`（`totals`、`by_model`、`by_stage`、逐次 `records`），`run_manifest.json` 里同时有 `token_usage` 摘要；
- 看板：默认在 `scholar_dashboard.html` 末尾追加「Token 用量 · 模型与阶段分布」板块——
  5 个指标卡、按阶段/按模型切换的堆叠条形图、模型占比环形图、可排序可筛选的逐次明细；
  加 `--no-token-panel` 则只保留终端汇总与 `token_usage.json`；
- 板块注入失败不影响报告本身，原因写进 `run_manifest.json` 的 `token_panel_error`；
- 已有结果目录可单独补板块，不重跑流程：

```bash
python scripts/inject_token_panel.py --result-dir "data/scholar-result-xxx"
```

- 想先看板块长什么样，可用示例数据注入到看板副本（不会写进真实结果）：

```bash
python scripts/inject_token_panel.py --demo --dashboard "<任意看板副本>.html" --out-usage token_usage_demo.json
```

口径与边界：token 数来自供应商返回的 `usage`，本页不折算金额；明细最多保留最近 1500 条，
汇总数字按完整样本计算；重复注入只保留一份板块。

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
