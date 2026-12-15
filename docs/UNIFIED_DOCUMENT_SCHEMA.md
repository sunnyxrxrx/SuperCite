# UnifiedDocument 数据契约（Stage 2）

日期：2026-12-12。实际定义：`citationclaw/core/unified_document.py`，解析版本 `unified-v1.0`。这是内部契约，不是 OpenAlex 或其他平台的响应结构。阶段只实现全文获取、统一解析及引用核查，不包含 Stage 3 缓存系统。

## 文档、作品与版本

| 字段 | 含义与未知值 |
| --- | --- |
| document_id | 由 canonical_paper_id、version_id、解析输入字节 SHA256、parser_version 生成的确定 ID。 |
| canonical_paper_id / version_id | 来自 Stage 1；同作品不同版本保持独立，不推定正文一致。 |
| title / authors | 文档实际可提取的标题、作者；无可靠值时为空，不用数据库作者冒充正文署名。author 可带 affiliation、affiliation_status、source。 |
| source_provider / source_type / source_url | 实际来源；类型为 html/tei_xml/pdf。未知原始下载 URL 为 null。URL 删除敏感参数，保留 arnumber 等功能参数。 |
| retrieved_at | 真正 HTTP 获取时间或历史获取日志时间；只有本地文件且无历史日志时为 null，不把本次解析时间冒充获取时间。 |
| content_hash | 实际交给解析器的解压后字节 SHA256。不是传输压缩流哈希，也不是元数据哈希。 |
| parser_version | `unified-v1.0`，最终实现另由安全源码哈希清单固定。 |
| parse_status | ok、partial、parse_failed；也可能明确返回 unsupported_html、malformed_html、restricted、not_fulltext、unsupported_xml、malformed_xml、unsafe_xml。 |
| completeness_status | structurally_complete / partial / unknown。结构完整只代表存在可读正文、章节与参考文献，**不能证明转换保留了全部原版信息**。PDF 路线保守为 partial。 |
| abstract | 可靠识别的摘要文本，未知为 null。 |
| sections / paragraphs / tables / references / citation_mentions | 见下文；缺失为空列表。 |
| raw_document_path | 已存在的用户文件或确实保存的原始文件路径；未知/不保存为 null。默认不保存新获取的未知许可正文。 |
| identity_status / identity_evidence | not_checked / matched / uncertain / mismatch；保留标题、作者或明确 ID、请求/观察修订证据。matched 不代表内容判断已通过。 |
| observed_ids | 从当前文档头部或 PDF 首页实际取得的 DOI/arXiv 等，不能用参考文献 DOI 冒充本文 DOI。 |
| warnings / parser_metadata | 结构损失与解析说明；PDF 可保留原始文本层及各页文字，供现有作者年份/数字定位规则复用。 |

arXiv 没有 vN 时仍是未固定修订的访问入口，identity_evidence 记录 revision_not_pinned。指定修订、版本 ID 或正文头部发生冲突时拒绝使用该来源；不能从格式推定版本等价。

## 子对象

每个 section 有 section_id、title、source_locator。每个 paragraph 有 paragraph_id、section_id、section_title、text、source_locator、citation_mentions。paragraph_id 是系统文本单元 ID，并非论文印刷段号。PDF 可能按原生文本块或目标相关文本片段划分；跨块时不伪造矩形或原始段号。

每个 table 有 table_id、section_id、section_title、text、caption、rows、source_locator、citation_mentions。row 有 text、cells、source_locator。HTML 引用保留行文本；TEI 按实际 row/cell/ref 提取。没有结构化 ref 的纯基线名称不自动连到某篇参考文献。

每个 reference 必有 reference_id、raw_reference、title、authors、year、doi、arxiv_id、reference_label，可带 source_locator。字段无可靠解析结果时为 null 或 []。年份后缀保留在真实 raw_reference / reference_label / citation_marker 中；不能把目标作品的数据库年份强加给引用条目。PDF 旧规则可能只得到实际参考文献片段，title/authors 保持未知。

每个 citation_mention 必有 mention_id、paragraph_id、table_id、reference_id、citation_marker、context_text、source_locator。paragraph_id/table_id 至少对应一个文本单元；不用的一项为 null。paragraph/table 的 citation_mentions 保存 mention ID 列表；文档级 citation_mentions 保存完整对象。

## 位置与真实性

| 格式 | source_locator |
| --- | --- |
| HTML | kind=html、实际 anchor（若有）、完整 css_path、page_number=null。路径在去导航/广告之前计算，因此能回到原始 DOM。引用可额外带 row_locator。 |
| TEI | kind=tei_xml、xml_id（若有）、实际 XPath、namespace 映射、page_number=null。XML 禁用外部实体、DTD 加载、网络，且拒绝 DOCTYPE/ENTITY。 |
| PDF | kind=pdf、实际 page_number；原生块可有 block_index/bbox，引用可有实际字符偏移。只能确定页码时不补造 bbox；不能唯一确定页码时为 null。 |

HTML/TEI text 是源节点可见文本的空白归一化结果；HTML 行内标签拆分会插入可读空格。original_quote 必须是所给真实文本单元的实际子串；不能用模型改写替代。PDF 继续使用 Stage 0 的原句恢复、参考标题、数字区间及作者年份后缀规则。源字节哈希、版本和真实节点位置共同支持复核，不声称 HTML/XML 与 PDF 字节等价。

## Phase 2 / Phase 4 / 报告接口

Phase 2 增量保留 unified_document、document_authors_snapshot、unified_document_ref；旧 pdf_path/pdf_paths 继续有效。统一文档索引单独写 JSONL。传向 Phase 3/4 的 UnifiedDocumentRef 包含 index_path、document_id、content_hash，避免把整篇正文塞进 Excel 单元格。Phase 4 仅允许加载当前运行目录内、ID 和哈希一致的文档索引；也支持直接传入 UnifiedDocument 列表或对象。

每条核查结果含 target_paper_id、citing_paper_id、document_id、source_type、source_url、version_id、content_hash、section、paragraph_id/table_id、original_quote、citation_marker、matched_reference、purpose、sentiment、verification_status，并保留 source_locator、include_in_positive_findings、exclusion_reason、旧 document_version/document_hash 别名。

结构化链接只用于定位，不能替代模型用途判断和原句复核。联合引用没有明确单独归因时降为 uncertain、排除正向发现；表格单独证据也不能证明核心方法采用或正面评价。原始模型标签保留，排除策略另行记录。模型未配置/失败时上下文可留存，但 purpose/sentiment 不补造。

## 输出与兼容性

独立 CLI 写 unified_documents.jsonl、fulltext_acquisition_log.jsonl、citation_contexts.jsonl、citation_evidence.jsonl、run_manifest.jsonl。citation_contexts 是待复核线索，不是模型结论；未分析或模型失败时 citation_evidence 可以为空。--analyze 使用原有模型抽取/复核流程。

旧 Phase 4 格式继续返回 Citing_Description、Citation_Descriptions、Citation_Evidence 及兼容 sidecar；统一路线另有扁平 citation_evidence。共用 EVIDENCE_FIELDS 与 Dashboard 导入已扩展到 HTML/TEI，原有 PDF 字段仍保留。
