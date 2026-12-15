# Stage 3 缓存与阅读策略

日期：2026-12-12。仅基础确定性获取、阅读与回退；没有 Stage 4 自主扩展/恢复决策。

## 生命周期及刷新

| 数据 | TTL | 失效/恢复 |
| --- | --- | --- |
| L1 提供方元数据/ID 别名 | 1 天 | schema/输入指纹变化或 refresh_metadata；不同标题不能成为相同身份依据 |
| L1 学者成功调查 | 7 天 | 身份、模型与提示词指纹变化；仅 ok_found/ok_empty，技术失败不写成功空值 |
| L2 来源 | 通常 1 天；restricted/unavailable/temporarily_failed 为 300 秒 | 元数据指纹、版本、schema 或 refresh_sources；URL 发现仍不等于全文可用 |
| L3 原文/来源指针 | 有明确 arXiv vN 的来源 365 天，其余 6 小时 | 哈希/大小不符、过期或 refresh_documents；非版本化 URL 采用较短 TTL |
| L4 解析 | 365 天 | 原文字节、解析器/依赖指纹、schema 改变；可从 L3 重解析而不下载 |
| L5 证据 | 90 天 | 关系、版本、内容、分析指纹、schema 或 refresh_evidence；命中仍复核原句与锚点 |
| 辅助失败层 | 默认 30 秒，可设置但限 1—300 秒 | 记录真实错误、retryable 与冷却截止；不作为任何成功层的空结果 |

失败层的 attempts 是当前有效冷却记录内的计数，最多 10，不宣称跨过期记录的永久重试上限。单次 FullTextManager 仍受原有尝试次数/超时限制；冷却结束后下次请求可重试。刷新对应层同时允许越过其冷却。429、超时、额度/模型错误都不会永久变成“论文不可用/没有引用”。失败不会清除其他目标的成功证据。

retryable用于区分429/超时等临时故障与401/403/404、缺少配置、无效输入等需要更改权限/来源/配置的失败；后者也只有短期失败记录，不永久否定论文。预算、来源身份及权限检查仍在管理器执行，不根据该标志绕过访问控制。

共享缓存状态：hit、miss、expired、invalidated（含 schema 变化）、corrupt、refresh、disabled；事件可回查。读取载荷先校验路径边界、大小、SHA256，再解析 JSON 和核心结构。损坏索引检测后记录 `corrupt_disabled` 并禁用该实例，保留原数据库；不静默重建。可显式选用一个新 cache_root 继续，之后离线检查损坏库。

异步文档/证据租约：默认等锁最多 30 秒，租约 120 秒并定期续约；同步解析租约 120 秒、等待最多 30 秒，没有心跳。当前小规模解析已验证，超过 120 秒的同步解析仍可能重复，应作为限制处理。进程异常退出后租约可过期接管。SQLite busy timeout 10 秒；WAL 用于同机本地磁盘，不支持将本方案视为多机分布式锁。

底层实现依据 [SQLite WAL 官方说明](https://www.sqlite.org/wal.html) 和 [Python os.replace 官方说明](https://docs.python.org/3.11/library/os.html#os.replace)（2026-12-12 查阅）。同目录原子替换与数据库事务减少半写风险；未做断电及文件系统故障注入保证。

## 持久化边界

L3/L4 只有来源明确给出 CC/public-domain 许可，或用户显式提供可复现本地材料时才持久化。许可未知的在线文档只在任务内使用；不得把“公开 URL”直接当成允许长期复制。合法性不能仅凭文件格式判断。原始本地材料仅存路径/哈希，不复制、修改或删除；每次复用仍检查原始文件哈希。指标 `local_material_reads` 表示实际进入获取阶段的本地回放次数，不计这些必要的哈希复读。

L5 仅保存经现有原句与引用关系复核、带用途/态度的证据；原句限 4000 字符。背景/中性/负面只要通过复核也可缓存；没有“只缓存正面”的规则。联合引用仍受原有归因校验。空列表不写 L5，模型未配置/失败/不确定也不写成成功空结果。

旧缓存不自动导入新版证据，旧模式仍有标题键/无限期缓存的历史局限。没有自动删除或 GC，长期运行应独立规划空间管理；不要为了实验清空用户数据。

## 分级阅读与预算

| 级别 | 接口与返回范围 |
| --- | --- |
| 0 | get_document_overview：元数据、摘要和章节目录 |
| 1 | find_reference / locate_citation：目标参考文献、原句或可可靠确定的表格单元；不明确时保留实际行/句范围 |
| 2 | get_paragraph / get_table / get_neighbor_paragraphs：段落/表格、标题和相邻段落 |
| 3 | get_section：相关章节的段落与表格 |
| 4 | expand_context：预算内更大范围正文 |

所有返回保留实际 source_locator、paragraph_id/table_id、引用标记和上下文关系。HTML/XML 不虚构页码；PDF 派生引用若没有可靠原始块顺序，不生成邻接关系，返回 unknown_pdf_adjacency。章节合并输出标明 grouped_extraction_units，不伪装成恢复了精确原始图文顺序。

默认初始阅读为固定 Level 2。reading_budget 默认 8000 个输出文本字符/关系，不是 Token 预算，也不含 JSON 元数据、提示词固定开销。预算不够保留引用标记时不输出截断为无标记的假证据。扩展接口供以后使用，本阶段没有模型自主扩大范围。

## 指标口径

每次运行保存 `cache_metrics.json`、`acquisition_metrics.json`、`cache_events.jsonl`、`resource_events.jsonl`、`selection_log.jsonl` 和 `fulltext_acquisition_log.jsonl`。主流程计数从 Phase 2 初始化，到 Phase 5 保存；Phase 0/1 的前置检索未纳入该计数，不能当整个端到端总费用。独立 CLI 覆盖其元数据/候选输入后到证据步骤的任务范围。

metadata_api_requests 统计被观察到的元数据 HTTP 尝试（包括客户端重试）；source_discovery_requests 为 MetadataGateway 中来源补充查询的子集。纯本地来源发现为 0，不伪造 API 次数。统一上下文避免工厂/网关重复计数。html/xml/pdf 统计实际获取尝试；缓存命中不计下载。transferred_bytes 是消费到的已解码 HTTP 响应体字节，不是线缆流量或本地材料大小；本地回放为 0。

document/parsed/evidence_cache_hits 包含带 scope 的任务内内存与跨任务共享命中；细节在事件中。各层命中率分母为每次 `get_bytes` 的 hit+miss+expired+invalidated+corrupt+refresh+disabled，写入不计；包括锁内二次检查、别名、L3 指针与载荷等查找，不能拿它当独立论文数。零分母命中率为 null；辅助 failure 命中不混为 L1—L5 成功。

llm_call_count 是被观察到的 completion 调用（抽取/复核/调查/报告），SDK 内部自动重试不单独计数。只有每次被观察完成都提供真实 usage 时才报告 Token 合计，否则为 null/unknown。api_cost 没有可核验账单时为 null/unknown，不能把缓存成本填成实际 API 收费 0。实验中的模拟 completion 明确标为 mock，不冒充真实模型消费。

## 安全使用

独立 CLI 必须使用新的 output-dir；共享 cache-root 可跨任务重用。`--refresh-metadata`、`--refresh-sources`、`--refresh-documents`、`--refresh-evidence` 只刷新对应层；解析器/提示词变化由指纹自动失效，不必删除全文。独立 CLI 的 `--parser-version` / `--analysis-version` 是附加 tag，便于验收。`--no-cache` 禁用共享持久化但允许本任务内存复用，不接触旧 JSON 缓存。

主 pipeline 中既有 `--fresh-cache` 仍控制旧缓存目录语义；新版隔离实验请显式指定新的 `--cache-root`，不要依赖该旧参数。冷/热实验只操作 stage3 记录下专属隔离目录；损坏注入只针对脚本创建的 fixture blob，并保留备份。
