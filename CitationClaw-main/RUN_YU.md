# 俞凯引用调研 · 合并及复跑说明

在本文件所在目录运行以下 PowerShell 命令。原 ZIP 未改动。解压目录已有生态文件，保留其实现，用 scripts/run_scholar_pipeline.py 接通 scripts/yu_ecosystem.py 的 options 和 ParallelSurvey。完整调查以选作文件中的 OpenAlex 作者 ID 为准，只允许 A5043098653 使用这套项目清单。主调查和生态调查并行，分别写出 scholar_dashboard.html 和 ecosystem/index.html，另存 ecosystem_status.json。单独选作和规划不会启动生态调查。

## 直接查看

打开 data/yu_study/index.html。相邻 evidence.csv、evidence.json 是精选证据。requests.json 是 OpenAlex 请求记录，pdf.json 与 focused.json 含页面、片段和文件哈希。data/network_yu 记录单独刷新的一轮开源生态。不同批次受采集上限和缓存影响，请分开统计。

## 跟随 docs/diagrams/workflow.svg 复跑主程序

本机 Python 3.11 环境已安装主要依赖，缺少的 filelock 放在项目 .deps 中。压缩包不含本机 .deps 和环境。新机器可用 Python 3.11 执行 python -m pip install -e . scikit-learn，并跳过下方 PYTHONPATH 行，按实际位置调整解释器及配置路径，并按 docs/GETTING_STARTED_ZH.md 配置模型和 OpenAlex。配置文件及密钥不随结果包分发。以下命令仅在当前 PowerShell 会话引用本机已有配置。模型推理会消耗账户额度。

~~~powershell
$py='D:/Anaconda/envs/citationclaw/python.exe'
$env:PYTHONUTF8='1'
$env:PYTHONPATH=(Resolve-Path .deps).Path
$env:CITATIONCLAW_CONFIG=(Resolve-Path ../../CitationClaw/config.json).Path
$env:CITATIONCLAW_SIMILARITY='tfidf'
$out='data/yu_run_'+(Get-Date -Format yyyyMMdd_HHmmss)
& $py scripts/run_scholar_pipeline.py --selection-file data/yu_study/selection.json --target-count 3 --budget 6 --per-paper-max 100 --max-rounds 15 --yu-ecosystem --ecosystem-budget 25 --activity-budget 8 --output-dir $out
Get-Content "$out/run_manifest.json" -Encoding utf8
Get-Content "$out/ecosystem_status.json" -Encoding utf8
~~~

选作 → 每篇拉取至多 100 条施引 → 过滤明确自引 → 按标题和摘要辅助排序 → 下载精读 → 对齐书目和正文、判读贡献 → 学者身份核验 → 导出。6 是智能体精读上限，独立于报告的 63 份 PDF 抽样。若要扩量，可增大 --per-paper-max、--budget 和 --max-rounds，先核对成本。当前 TF-IDF 使用一元和二元词组的余弦相似度，容易遗漏同义表达。恢复默认 SPECTER2 需要安装 .[planning]，准备 model/specter2 与 model/specter2_base，再清除当前会话的 CITATIONCLAW_SIMILARITY。核查 run_manifest、agent/turns.jsonl、scholar_results.json 和实际证据，空看板不算成功。

## 复现报告及补充采集

~~~powershell
& $py scripts/yu_report.py data/yu_study
$new='data/yu_net_'+(Get-Date -Format yyyyMMdd_HHmmss)
& $py scripts/yu_network.py $new
& $py scripts/yu_abstracts.py $new
& $py scripts/yu_pdf.py $new
& $py scripts/yu_focus.py $new
& $py scripts/yu_ecosystem.py --output-dir "$new/eco" --budget 35 --activity-budget 15 --refresh
~~~

第一行仅从本次存档重新渲染。其余命令新建独立采集目录，先核对请求日志、翻页完整性、PDF 版本、作者和引用编号。报告脚本绑定本轮选定的证据 ID、人工判读和相邻 network_yu 目录，不会对未来数据自动套用结论。yu_focus.py 只复查本轮定向选出的三个 ID。历史证据源位于工作区 runs/study_scholar_20261207T113347_806759Z/reviewed。公开数据可能变化，历史复核引用不得当成本轮新读。


## 智能体实跑记录

data/yu_agent3 是 100 条每篇的主批次，初始选作文件没有摘要，联网检索和正文核查已执行。模型连接暂停一次，使用下方命令续跑后导出。data/yu_agent4 是每篇 15 条的补充批次，补齐摘要并成功生成三篇贡献画像。两个批次与独立采集有重叠。budget 控制有效精读目标，遇到缺失或无法判明的关系会补抽，实际尝试数可更多。完整运行目录保留在本机，分发包只含主看板、过程页、生态页和汇总记录。若新运行意外暂停，保持相同环境变量并使用实际目录恢复。

~~~powershell
& $py scripts/run_scholar.py resume $out
~~~
