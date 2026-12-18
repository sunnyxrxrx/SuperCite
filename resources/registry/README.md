# Phase 1.5 学者与发表来源离线实验

在仓库根目录激活 citationclaw 环境。已附带两份 JSONL 快照，匹配时无需联网、API 密钥或模型。实验读取本地 data/oa_pilot_ky/targets.json 和每篇目标论文对应的 W*.json 施引列表。若同目录有 entity_matches.jsonl，还会统计与 SPECTER2 前十和实体匹配的重合情况。

```powershell
python scripts/pilot_registry_matching.py
python -m unittest discover -s tests -p test_academic_registry.py -v
```

## 怎样使用结果

输出在 data/oa_pilot_ky，重复运行会覆盖以下四个文件。

- registry_matches.jsonl 按 paper_id 去重。Phase 1.5 用引用关系中的 citing_id 关联该文件，读取 scholar_matches 和 venue。同一篇文章可对应多篇目标论文。
- scholar_hits.csv 每行包含一个作者与一条荣誉记录的匹配依据、机构及来源。一个人可有多项荣誉，同名也可能对应多人。
- venue_hits.csv 对照 OpenAlex 原始来源、规范名称、轨道、CCF 类别、适用性和出处。
- registry_stats.json 以去重施引论文为覆盖率分母，后缀 edges 的统计按目标论文和施引论文组成的关系计数。不同荣誉的作者 ID 可能重叠。

**身份判断**　possible 只作候选提示，尤其要复核拼音和姓名倒序。probable 有机构等额外依据。verified 需要已核验的稳定标识匹配。没有候选表示当前快照未识别。作者参与论文无法证明其本人赞扬了目标工作。引用用途仍需正文证据。

**发表来源判断**　ccf_rank 是目录给来源的类别。仅当 ccf_applicability 为 applicable 时，才可在本实验中将该类别用于论文。会议缺少正式长文依据时保留 unknown。Findings、附属 workshop、短文、演示和预印本等均排除。ASRU 与 SLT 本身名称含 Workshop，单凭这个词无法判断论文类型。未标类别的来源仍可用于展示。

## 更新快照

```powershell
python scripts/build_scholar_registry.py
python scripts/build_venue_registry.py
```

学者构建依赖 requests、BeautifulSoup、PyMuPDF 和 pypinyin。默认复用 data/cache/registry，缺失时下载，传入 --refresh 可重新获取在线来源。manifest.json 记录来源、快照日期与范围。ACL 名录用人工维护的 acl.tsv。补充记录可放在同目录的 supplement.jsonl，沿用 scholars.jsonl 结构，至少提供 name、honor 和 source_url。

学者库覆盖 ACL、AAAI、ISCA、ACM 和 IEEE Fellow、两院院士和图灵奖。IEEE 仅含 [SPS 2025](https://signalprocessingsociety.org/community-involvement/ieee-member-elevation) 与 [2026 公告](https://signalprocessingsociety.org/our-story/news-updates/2026/01/45-sps-members-elevated-fellows) 涉及的学者。两院取在册名单。各来源时间范围不同，无法据此推断论文发表当年作者已获得该荣誉。

venue_sources.tsv 维护常见 OpenAlex 来源。按 [CCF 第七版](https://www.ccf.org.cn/Academic_Evaluation/By_category/2026-03-31/870181.shtml) 人工核对类别，在 scripts/build_venue_registry.py 中维护对应 PDF 物理页码。更新目录时应同时复核类别、页码与别名。
