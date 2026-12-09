# S2AND 作者消歧接入与上手

核对日期：2026-12-09。代码参考 `third-party/S2AND`，运行时使用固定的 PyPI 包 `s2and==0.51.2` 和随包提供的 `production_model_v1.21`。不直接加载克隆仓库中的 Git LFS 指针文件。

真实小样本、全量运行、独立核对及文件入口见 [本轮验证结果](S2AND_VERIFICATION_ZH.md)。

## 1. 整个流程

```text
提供候选论文：作者 ID 或本地 JSON
-> 找到每篇论文中待调查作者的位置
-> 准备论文摘要、合作者、作者单位和 SPECTER v2 向量
-> S2AND 判断哪些作者记录属于同一人，并分组
-> 查看每组的论文、合作者、单位和已确认论文
-> 人工确认哪些记录属于目标学者
-> 在确认的论文中按引用量选 Top-N
-> 交给原有流程查施引论文、读正文、分析引用和出报告
```

消歧的基本对象不是作者主页，而是“某篇论文中的某个作者位置”。例如 `论文ID:3` 表示第 4 位作者，位置从 0 开始。

同一个 S2 作者 ID 下面可能混入不同人的论文。ID 在这里仅用于从作者列表中找到待处理的位置，不作为“这些论文属于同一个人”的模型标签。

## 2. 两种模式有什么区别

| 模式 | 输入 | 模型处理 | 输出 |
| --- | --- | --- | --- |
| `cluster` | 候选论文，不提供目标身份 | 按预训练模型的相似程度分组 | 不同作者的候选分组，不指定哪组是目标学者 |
| `guided` | 候选论文、姓名/单位/方向，可加已确认论文 | 在同一模型上加入已确认论文之间的同人约束 | 分组，以及供确认身份用的线索 |

`cluster` 是“不提供当前目标的人工标签进行分组”，不是重新训练一个无监督模型。S2AND 的作者两两比较模型本身是已有的监督训练模型。

`guided` 中各字段实际作用：

- `known_papers`：独立确认过属于目标学者的论文。两篇以上时，加入它们必须同组的约束；只有一篇时，只用于标记该论文所在组。
- `must_link` / `cannot_link`：明确指定两条作者记录必须同组/不能同组。
- `affiliations`：目标单位的不同写法，用来整理和排序组摘要，不复制到所有待调查作者记录中。
- `research_directions`：放在组摘要中供查看，不直接变成模型数值特征，也没有调用 LLM 判定归属。
- `name_variants`：没有目标作者 ID 时，用来找到作者位置；有 ID 时优先按 ID 找位置。

因此，只给姓名、单位、方向也可以运行 `guided`，但没有已确认论文或人工约束时，模型分组本身与 `cluster` 使用相同规则。区别在于展示哪些身份线索供确认。

## 3. 环境与 API

```bash
conda env create -f environment.yml
conda activate citationclaw
python scripts/setup_s2and_assets.py
```

主程序和 S2AND 统一使用 Python 3.11，依赖见 `pyproject.toml`，不再创建独立虚拟环境。S2AND 仍在子进程中运行，但使用当前环境的解释器。详见 [Conda 配置](CONDA_SETUP_ZH.md)。

消歧阶段不调用 DeepSeek，也不需要 ScraperAPI。需要 S2 获取论文元数据和 `embedding.specter_v2`；程序读取 `config.json` 中的 `s2_api_key`，也可无 key 请求。已有有效特征缓存时不重复查询。

S2AND 首次预处理还需要官方姓名频率统计和 fastText 语言识别资源。它们是模型资源下载，不是另一个付费 API。取消/超时会停止独立模型进程。

资源脚本会下载这两份资源到 `data/cache/s2and_assets`。单连接慢时，可单独使用分段下载；完整分段可在重试时复用，最终保存对象 ETag、大小和 SHA256：

```bash
python scripts/setup_s2and_assets.py --workers 128
```

模型进程只读取完整、校验通过的本地资源，不在推理时偷偷重复下载。默认安装使用 16 个连接；本机网络慢时才提高并发。

## 4. 先跑 100 条

已有俞凯的候选快照。该作者记录混有别人的论文，不能直接把全部论文作为俞凯作品：

```bash
.venv/bin/python scripts/disambiguate_authors.py guided \
  --candidate-file runtime/kai_yu_author_batch.json \
  --profile-file examples/author_profiles/kai_yu.json \
  --limit 100
```

默认随机种子是 42；已确认论文和约束涉及的记录一定保留。`--limit 0` 处理全部候选。

不提供目标身份，直接分组：

```bash
.venv/bin/python scripts/disambiguate_authors.py cluster \
  --candidate-file runtime/kai_yu_author_batch.json \
  --limit 100
```

重新从 S2 获取候选：

```bash
.venv/bin/python scripts/disambiguate_authors.py guided \
  --author-id 47841301 \
  --profile-file examples/author_profiles/kai_yu.json \
  --limit 100
```

这里使用 `/author/batch` 保存作者与论文快照，并不是姓名搜索。当前功能不负责自动搜集所有同名主页；跨多个主页时，需要先把论文合并为本地候选文件。

只准备特征，不运行模型：

```bash
.venv/bin/python scripts/disambiguate_authors.py guided \
  --candidate-file runtime/kai_yu_author_batch.json \
  --profile-file examples/author_profiles/kai_yu.json \
  --limit 100 --prepare-only
```

每轮输出到新的 `data/disambiguation-*` 目录。显式传 `--output-dir` 时目录必须为空，避免混入之前的确认结果。重跑可以共享特征缓存与预测缓存，不复用旧结果目录。

## 5. 每一步具体做什么

### 5.1 找作者位置

`load_candidates()` 读取 S2 原始返回或已归一化论文列表。按 ID 或姓名写法匹配作者，为每次署名建立 `signature_id`。同一篇论文出现两位同名作者时保留两条不同位置的记录。

找不到目标作者、没有论文 ID 或没有标题的记录保存为 `unresolved`，不会静默丢掉，也不会进入模型。

### 5.2 准备模型输入

`enrich_features()` 每批最多请求 50 篇论文。只有 `model=specter_v2`、768 维、有限数值且不是全零的向量才有效。不用通用文本向量替代，也不编造缺失向量。

`build_model_input()` 把 S2 的字符串论文 ID 转为库所需的本地整数 ID，并保存映射。作者保留原始 `K. Yu` 等名字，不擅自扩成 `Kai Yu`。

每条记录提供：

- 作者姓、名、中间名、署名位置、这条记录本身的单位；
- 论文标题、摘要、年份、会议/期刊名称；
- 同篇论文的合作者；
- SPECTER v2 论文向量。

当前没有查询论文参考文献特征。作者全局主页单位不会传播给其全部论文；只有明确确认的种子论文才可补充它自己的单位。

### 5.3 模型分组

独立进程加载原生 LightGBM 模型，先计算作者记录两两之间的特征和不同人概率，再按官方生产模型的距离阈值分组。

固定设置：Python 后端、4 个 CPU 线程、`eps=0.65`。设置 `use_s2_clusters=False`，传入的 `author_id=None`，不让原 S2 混合作者 ID 把所有记录强制合并。

模型的内存检查按 8 GB 总预算运行。官方姓名统计加载成 Python 字典后，本机预处理约需 4 GB，原先 4 GB 预算会在分组前触发保护。8 GB 是库的分组内存预算，不是操作系统硬限制。

`guided` 的同人/不同人约束通过 `partial_supervision` 传入。输出后核对每条可建模记录是否恰好出现一次，以及是否满足显式约束。

### 5.4 整理组摘要

`summarize_clusters()` 列出每组包含的已确认论文、常见单位、常见合作者、年份范围和高引用论文标题。有种子论文的组优先展示，但仍标记为待确认。

缺少有效向量的论文单独保存到 `unresolved.json`，不把它们解释成某个模型分组。

`feature_fetch_failed` 表示请求没有成功；`specter_v2_unavailable` 表示未取得有效向量。两者都可以用原候选文件重新运行来补查，不会把请求失败解释成作者不匹配。

### 5.5 确认归属并选择代表作

`confirm_result()` 只接受显式指定的组、论文或作者记录。可以接受一整组，再排除其中个别论文。

确认文件必须带本轮 `run_fingerprint`，其他轮的确认文件不能直接套用。没有接受任何论文时，不生成代表作清单。未确认项保留为待核实，而不是默认拒绝。

确认后的论文调用原有 `select_publications()` 按引用量选 Top-N，并经 `validate_selection()` 检查，生成旧流程能读取的 `selected_publications.json`。

## 6. 如何确认与交给报告流程

先看本轮：

```text
cluster_summaries.json
clusters.json
candidate_snapshot.json
unresolved.json
```

编辑本轮 `review.template.json`。保留真实指纹，填入确认的组 ID 或论文 ID。下面是字段格式示意，不是可以直接运行的确认结论：

```json
{
  "run_fingerprint": "保留本轮模板的实际值",
  "accepted_cluster_ids": [],
  "accepted_paper_ids": ["已核对的40位S2论文ID"],
  "rejected_paper_ids": [],
  "accepted_signature_ids": [],
  "rejected_signature_ids": []
}
```

接受论文 ID 表示接受该论文中被抽取的目标署名。有同篇多位同名作者时，用 `accepted_signature_ids` 指定位置。拒绝具体论文/署名会覆盖接受整组。

```bash
.venv/bin/python scripts/disambiguate_authors.py confirm \
  --result-dir data/disambiguation-本轮目录 \
  --review-file data/disambiguation-本轮目录/review.template.json \
  --top-n 5

.venv/bin/python scripts/run_scholar_pipeline.py \
  --selection-file data/disambiguation-本轮目录/selected_publications.json \
  --per-paper-max 2
```

纯论文列表没有源作者 ID 时，确认文件还需 `target_author_id` 和 `target_name`，以兼容现有报告输入。这个 ID 是调查来源标识，不是新的同人证明。

## 7. 输出文件

| 文件 | 内容 |
| --- | --- |
| `run_manifest.json` | 来源、模型版本、记录数、状态、耗时、峰值内存、缓存命中 |
| `author_batch.json` | 使用在线作者 ID 时保存的原始 S2 返回 |
| `profile.json` | 本轮身份线索和约束 |
| `candidate_snapshot.json` | 每条目标署名及其论文、缺失原因 |
| `pilot_candidates.json` | 本轮抽样论文，可供另一模式使用相同小样本 |
| `model_input.json` | 模型实际输入、向量、约束和本地 ID 映射 |
| `worker_result.json` | 原始模型分组和模型信息 |
| `worker.stdout.log` / `worker.stderr.log` | 独立进程日志 |
| `clusters.json` / `cluster_summaries.json` | 分组及可读摘要 |
| `unresolved.json` | 不能进入模型的记录 |
| `result.json` | 可用于确认的完整结果 |
| `review.template.json` | 默认不接受任何论文的确认模板 |
| `attribution_decisions.json` | 确认后逐条署名的归属决策 |
| `confirmed_publications.json` | 确认后按论文去重的完整清单 |
| `selected_publications.json` | 确认后的 Top-N，可进入现有报告流程 |

`--prepare-only` 不生成预测、分组和确认模板。特征缓存保存在 `data/cache/s2and_paper_features`，预测缓存保存在 `data/cache/s2and_predictions`。

## 8. 代码在哪里

| 内容 | 代码 |
| --- | --- |
| 命令行参数、确认后的文件写入 | [disambiguate_authors.py](../scripts/disambiguate_authors.py) |
| 阶段编排、快照、取消/超时、模型进程 | [phase0_author_disambiguate.py](../citationclaw/skills/phase0_author_disambiguate.py) |
| 作者位置、约束、特征适配、分组摘要、确认检查 | [author_disambiguation.py](../citationclaw/core/author_disambiguation.py) |
| 独立环境中的实际模型调用 | [s2and_worker.py](../scripts/s2and_worker.py) |
| 作者/论文 POST 批量查询 | [s2_client.py](../citationclaw/core/s2_client.py)，`get_author_batch()` / `get_papers_batch()` |
| 阶段注册 | [registry.py](../citationclaw/skills/registry.py) |
| Conda 环境 | [environment.yml](../environment.yml) |
| 官方预处理资源下载与校验 | [setup_s2and_assets.py](../scripts/setup_s2and_assets.py) |
| 俞凯身份资料与已确认论文 | [kai_yu.json](../examples/author_profiles/kai_yu.json) |
| 原有代表作排序与输入校验 | [scholar_selection.py](../citationclaw/core/scholar_selection.py) |
| 原有报告流程入口 | [run_scholar_pipeline.py](../scripts/run_scholar_pipeline.py) |
| 接入测试 | [test_author_disambiguation.py](../test/test_author_disambiguation.py) |

## 9. 验证与边界

项目自身测试使用 `.venv/bin/python -m pytest test -q`。不要把 `third-party` 下所有项目的测试一起收集到主环境；它们使用不同依赖。

分组数量不是准确率。要衡量同人分组，需要人工标注作者记录之间的真实归属，才可计算两两准确率或 B³ 等指标。没有完整真值时，不报告这些指标。

这个阶段解决“清理候选论文的作者归属”，不替代自动姓名检索、不保证每个目标作者全部作品已经搜齐，也没有改动后续引用用途归纳和报告统计逻辑。
