
## 环境配置

```bash
git clone https://github.com/sunnyxrxrx/CitationClaw.git
cd CitationClaw

conda create -n citationclaw python=3.11
conda activate citationclaw
python -m pip install -e . --index-url https://pypi.org/simple
```

#### 首次准备 S2AND
这个模型用于对重名学者的论文进行聚类。使用下面命令下载并校验模型所需资源。

```bash
python scripts/setup_s2and_assets.py
```


## 配密钥

在项目根目录的 `api` 文件里填写密钥，不加引号。没有 Semantic Scholar 密钥就省略第二行：

```dotenv
DEEPSEEK_API_KEY=你的实际密钥
S2_API_KEY=你的SemanticScholar密钥（可选）
```

```bash
python scripts/setup_deepseek.py --configure
```

这条命令会把两把密钥一起写入 `config.json`，模型默认用 `deepseek-flash`。程序读 `config.json`，不读 `.env`。

验证 DeepSeek 密钥，可以执行 `python scripts/setup_deepseek.py --check`发真实请求。



## 运行项目



**从作者 ID 开始调查。** 例如，俞凯（上海交通大学语音）的 S2 候选作者 ID 是 `47841301`：

```bash
python scripts/run_scholar.py 47841301
```

程序从 S2 查候选并分组，不需要论文清单或种子论文。

如果 S2 批量请求在短重试后仍然返回 429，分组阶段会等待后重试同一批，最多冷却两次。若仍受限，终端会打印从已保存作者快照重试的命令。重试会复用已有论文特征，仅查询尚缺有效向量的论文。

1. 打开终端给出的 `cluster_summaries.json`，根据论文标题、合作者和单位确认目标学者所在组。

2. 执行终端打印的续跑命令，替换为本轮确认的组 ID（有空格要加引号）：

    ```bash
    python scripts/run_scholar.py resume data/disambiguation-本轮目录 "本轮的组 ID"
    ```

如果已确认多个组，可追加多个组 ID。程序在确认范围内自动选被引量最高的 5 篇，每篇最多取 20 条施引，继续下载、分析并生成报告。

最终报告在 `data/scholar-result-*/`。浏览器打开 `scholar_dashboard.html`；执行状态和失败原因见 `run_manifest.json` 与 `run.log`。

<!-- **网页入口**用于按目标论文发起调查。服务启动后打开 `http://127.0.0.1:8000`，按 `Ctrl+C` 停止；端口占用就换 `8001`。

```bash
python -m citationclaw --host 127.0.0.1 --port 8000 --no-browser
```

如果服务在远程机器上，从自己电脑的终端执行 `ssh -N -L 8000:127.0.0.1:8000 主机别名`，再打开同一个地址。 -->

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
