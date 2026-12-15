# GitHub 开源社区调查

本模块回答两个问题。一篇论文对应哪个已核对的项目仓库？论文正文中另外提到了哪些仓库？两类关系分别输出。仓库热度不能证明论文被采用，统计结果不参与引用证据等级、覆盖率或实质性引用判定。

## 使用方法

在安装项目依赖的 Python 环境里，从仓库根目录运行。默认只读缓存。公开仓库查询使用 GitHub REST API，无须配置 DeepSeek 或 GitHub 密钥。

```powershell
# 回放随仓库提供的 F5-TTS 公开数据样例
python scripts/run_community.py --projects examples/community/f5_projects.json --snapshot examples/community/f5_snapshot.json

# 单独更新项目仓库
python scripts/run_community.py --projects examples/community/f5_projects.json --live --budget 1 --refresh

# 复用已有批量结果，把路径替换为 Stage 4 输出目录
python scripts/run_community.py --input "data/stage4_batch_example" --projects examples/community/f5_projects.json --live --budget 30
```

也可以给 `scripts/run_cached_study.py` 或 `scripts/run_investigation.py` 追加以下选项，同步生成独立的 community 子目录。

```text
--community --community-projects examples/community/f5_projects.json --github-budget 10
```

只写 `--community` 可离线提取正文链接。项目清单和联网预算均可省略。单独运行时可传 `--output-dir` 指向新目录。多次执行可以共用相同的 `--cache-root`。程序只在正文准备完成后运行社区调查，调查失败不改写学术核查结果。

## 数据来源和边界

- 输入支持 unified_documents.jsonl、包含该文件的目录，以及包含多份 */result/unified_documents.jsonl 的批量目录。仅检查身份匹配且解析为 ok 或 partial 的文档。抽取摘要、段落、表格中的网址，以及新解析的 HTML 超链接和 TEI 正文链接。旧文档没有保留的脚注、扫描件和跨行断开的网址可能漏检。
- 自动发现的关联标为 mentioned，只能说明该文档出现了链接。每条关联保留论文 ID、版本、文档哈希和原文定位。不同论文共用一个仓库时保留多条关联，查询按仓库名忽略大小写去重。仓库改名不会自动认定为同一项目。
- 项目映射标为 curated_project，由维护者核对仓库说明、论文标题和编号后填写。复制 examples/community/f5_projects.json 的结构即可添加代表作，包括 paper_id、title、repository_url、evidence_url、basis。填写清单不代表程序自动验证了所有权。F5-TTS 的仓库说明及 Citation 对应 arXiv 2410.06885。示例快照为 2026-12-15 访问公开 API 时得到的部分字段，不能视作实时指标。
- 只请求 api.github.com 的公开仓库元数据，不下载仓库，不跟随重定向。未命中缓存时才使用预算。成功快照保留 24 小时，限流触发冷却。单次查询失败时指标为空，真实的 0 保持为 0。默认使用项目的 HTTP_PROXY 或 HTTPS_PROXY 配置。无互联网时可以用 --snapshot 回放，不写入实时缓存。
- [GitHub REST 仓库接口](https://docs.github.com/en/rest/repos/repos#get-a-repository)提供 stargazers_count、forks_count、subscribers_count 和 open_issues_count。最后一项包含未关闭的 PR。许可证仅描述仓库标记，模型权重可能有不同条款。

## 结果

| 文件 | 用途 |
|---|---|
| community.html | 中文展示，展开每条关联可查看定位和依据 |
| repositories.jsonl | 每行一组论文与仓库，包含全部关联依据、API 地址、观测时间和查询状态 |
| repositories.csv | Excel 汇总，列出第一条依据 |
| manifest.json | 去重仓库数、各状态计数、请求量、缓存命中数、跳过文档数 |

脚本成功退出表示完成调查和写出文件。判断获取成功请核对 measured 和 status_counts。对照两次运行时应记录各仓库的 observed_at，避免比较同一份缓存。
