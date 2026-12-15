# Stage 4 智能体设计

日期：2026-12-12（北京时间）。这是现有Phase4内的可选策略层，保留Phase0—5，不引入多智能体框架。

## 决策与权限

```mermaid
flowchart TD
    O["Observe：状态与中间证据"] --> D["Decide：模型或明确标记的固定策略"]
    D --> G{"程序校验：工具、参数、预算"}
    G -->|允许| A["Act / Verify：原工具与证据复核"]
    G -->|拒绝或耗尽| S["Stop：保存结果与未知原因"]
    A -->|仍不足| O
    A -->|充分或来源耗尽| S
```

固定启动步骤是身份解析、来源整理、首个排序来源尝试、引用定位，均标记fixed_rule。之后模型可提出补查、换源、定向阅读、扩读、复核或停止建议。程序掌握注册表、状态、计数和终态；模型没有Shell、任意文件读取、任意URL获取或修改预算的权限。

`agent_policy.py`复用原安全配置、HTTP工厂与DeepSeek transport options，通过官方Chat Completions JSON模式返回ActionProposal。模型建议、工具参数分别用严格Pydantic schema校验，禁止额外字段；动作还必须属于当前available_actions。论文、工具返回、标题和网页文字只能作为不可信证据数据，不能授予权限。

JSON不合法、截断或模型请求失败时，保留错误并明确降级fixed_rule，不伪造一次成功的llm_decision。日志区分fixed_rule、llm_decision、human_intervention；decision_execution_kind另区分configured_model_api和mock_model_fixture。自主补查统计只计实际配置API的选择，模拟动作单列。

## 状态和持久化

`InvestigationState`每个目标—施引关系独立保存：身份、文档、当前版本、来源/尝试、引用候选、接受/拒绝证据、阅读级别、未决问题、工具/模型/时间剩余额度和终态。还保存data_kind、数据库来源、版本核验标志、来源排除及文档历史。

每次工具后保存decision_log.jsonl、追加式decision_log.raw.jsonl与原子状态checkpoint；模型请求/响应、工具输出有各自raw journal。逐关系完成后生成汇总索引，避免只保留最终成功结果。日志只要求简短可观察依据，决策不保存隐藏推理；Agent模式抽取审计过滤reasoning_content。凭据及敏感URL参数脱敏。

## 注册工具

| 工具 | 输入 | 复用和边界 |
| --- | --- | --- |
| resolve_paper_identity | 无 | PaperResolver；新元数据允许重解析，不以缺失值抹掉已有DOI/作者 |
| discover_fulltext_sources | 无 | SourceDiscovery和L1/L2；URL发现不等于全文可用 |
| search_metadata | provider枚举 | 合并OA/S2/arXiv补查；绑定当前论文查询，每关系每提供方最多一次有界HTTP尝试 |
| fetch_fulltext | 已登记source_id | 合并HTML/XML/PDF获取；沿用FullTextManager、下载器、解析器、访问控制、L3/L4 |
| get_document_overview / find_reference / locate_citation | 无 | 当前文档和绑定目标，不能改成其他关系 |
| get_paragraph / get_neighbor_paragraphs | 原段落ID/有限radius | Stage3读取器；未知PDF邻接不补造 |
| get_section / get_table | 已有结构ID | 受最大阅读级别及字符预算限制 |
| expand_context | Level1—4 | 必须扩大级别，不得突破配置 |
| verify_evidence | 无 | 原_llm_extract抽取与独立复核、原句绑定和L5 |
| stop_investigation | 简短reason | 模型理由不能指定或伪造终态 |

ToolRegistry.schemas提供实际输入/输出schema，输出使用status/data/error外壳。HTTP、缓存、格式解析仍由固定代码执行。ar5iv、GitHub、Hugging Face等P1来源被排除；OpenAlex现有Content TEI路线保留，不部署GROBID服务。

## 获取恢复与阅读

保留404、认证、访问受限、429/超时、解析失败、版本冲突等真实原因，可换其他注册来源或补查元数据；同关系不再次访问已试URL。短期失败缓存不变成永久无全文结论。指定版本仍由原管理器检查；正文中实际观察到的arXiv vN可登记独立版本、重绑定结构ID，不改写原缓存、不假定不同版本正文相同。

本地manifest限定已登记材料，不能仅凭元数据arXiv ID自动发起远程获取；优先本地已登记材料。普通来源发现模式可以有界换源。

初读Level1真实引用句/表格单元；之后可选邻接段落、方法/实验/讨论等已有章节、表格及标题，或Level2—4扩读。非目标邻接文字仅作上下文。引用原句仍须真实包含于可核查单元并带目标marker；未知页码、章节和位置保持未知。同参数在新文档或新核验范围内允许执行，完全相同动作被阻止。

## 内部等级及终态

| 等级 | 条件 |
| --- | --- |
| A | 身份matched、版本有可核验依据、取得相关全文和目标引用、原句/标记真实绑定、用途/态度复核通过、显式attributable_to_target=true |
| B | 只有带数据库来源的引用片段，未独立全文核查 |
| C | 只有元数据/数据库引用边 |
| D | 关键材料或核验不足，不能支持用途判断 |

这是内部工程质量规则，不是官方学术标准或人工语义核验保证。主要实质性发现只接受A级；模型语义误判仍需人工抽查。

保留用户要求的verified_positive、verified_substantive_neutral、verified_negative、verified_background_only、ambiguous、fulltext_unavailable、citation_not_located、parse_failed、model_failed、budget_exhausted；另加model_not_configured、verified_comparison_only、verified_other、cancelled、not_checked。中性采用不当作赞誉；比较不当作方法采用；表格单独不能证明核心方法采用，联合引用必须核对个体归因。

## 预算、缓存及限制

默认每关系4次来源、16次工具、8次模型、120秒、最高Level4；累计阅读8000文本字符。整次Agent任务40次模型completion、32次全文HTTP尝试，Stage3准入默认12个不同施引作品/要求版本。补充元数据另受提供方、工具、时间预算限制；32不是所有网络请求总数。

模型决策、抽取、复核分别计数；Agent调用禁用SDK自动重试，抽取/复核输出默认2000tokens，决策JSON上限700。已有主链Phase2—3模型计数扣减任务剩余额度，Agent模式Phase5不再调用总结模型。预算为小规模工程默认，未经真实生产模型性能校准。

asyncio截止是协作式的，不能可靠抢占同步解析、系统DNS或宿主审批阻塞；严格进程级墙钟限制尚未实现。Content费用预约默认0，实际账单未知。未实现跨平台精确美元计价；指定agent_total_api_cost_budget_usd时保守停止，不估价后继续收费。

L3/L4跨目标复用；L5按关系、版本、内容、实际阅读范围、模型/提示词/分级代码指纹隔离。命中仍重新检查原句和等级。技术失败/空列表不写成功证据缓存，旧未版本化描述不当作新A级证据。
