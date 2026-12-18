# 通用 Agent harness 对比

`scripts/compare_harness.py` 把 CitationClaw 和其他可调用的 Agent 统一放在同一个学术影响力任务上比较。它支持两种对手接入方式。

- `command`。适合 Codex CLI、其他 Agent CLI 或本地 wrapper。脚本通过标准输入传入任务 JSON 和输出格式要求。
- `http`。适合 OpenAI 兼容或自建服务。服务接收同一个 JSON 请求体。
- `openai_responses`。直接调用 OpenAI Responses API，脚本从环境变量读取 API key，不把 key 写入配置文件。

每次运行写出以下文件。

- `comparison.json` 保存原始结果、评分维度和运行元数据。
- `comparison.csv` 便于统计和后续作图。
- `comparison.html` 是可展开的交互式对比页面，含分维度进度条和证据明细。

## 运行

先把示例 harness 配置复制一份，按本机 Agent 命令修改。

```powershell
Copy-Item examples/harness/harnesses.example.json examples/harness/harnesses.json
python scripts/compare_harness.py run `
  --task examples/harness/tasks/yu_kai.json `
  --harness examples/harness/harnesses.json `
  --out data/harness_compare/yu_kai `
  --include-reference
```

如果只想重新渲染已有结果。

```powershell
python scripts/compare_harness.py score `
  --input data/harness_compare/yu_kai/comparison.json
```

## 对手 Agent 的输出约定

wrapper 最好返回 JSON，至少包含 `report`、`works`、`evidence` 和 `process`。证据条目建议包含 `target_work_id`、`citing_work_id`、`quote`、`source_url`、`location`、`relation` 和 `reason`。如果命令输出的是普通文本，脚本仍会保存它，但可追溯性和格式完整性分数会下降。

命令 harness 默认收到完整 JSON。将 `input_mode` 设为 `prompt` 时，标准输入只收到研究提示词，适合只接受纯文本输入的 Codex CLI。不同版本的 Codex CLI 参数可能不同，请先在终端单独验证示例命令，再把它写入配置。

直接调用 OpenAI API 时，先配置环境变量并把 `openai-api` 保留在 harness 配置中。

```powershell
$env:OPENAI_API_KEY = "你的 API key"
python scripts/compare_harness.py run `
  --task examples/harness/tasks/yu_kai.json `
  --harness examples/harness/harnesses.json `
  --out data/harness_compare/yu_kai-openai
```

`model` 由你的账号和项目可用模型决定。`openai_responses` 使用 `https://api.openai.com/v1/responses`，也可以在配置中覆盖 `endpoint`。如果你说的“Codex API”是 Codex CLI，它走的是登录后的命令行配置，应使用 `type: command`，不需要把 ChatGPT 登录态当成 `OPENAI_API_KEY`。

评分是同一任务中的过程质量对比，不是事实准确率。外部 Agent 的网络、模型版本和工具权限要在 harness 配置和运行日志中固定记录。
