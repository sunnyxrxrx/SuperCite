# Phase 4 · 知名学者界定的层级口径与结构多样性

> 设计记录。实现落在 `citationclaw/core/scholar_tiers.py`、`scholar_verification.py`、
> `scholar_investigation.py`、`scholar_dashboard.py`、`exporter.py` 与
> `citationclaw/config/rules/scholar_tiers.yaml`。

## 1. 现状与缺口

上一轮（Kai Yu，2026-12-14）的 `phase4/stats.json`：41 位候选，10 位 `verified`，
10 位 `pending`，10 位 `rejected`，11 位 `not_found`。10 位已核验者的荣誉全部是
IEEE / ACM / AAAI / ACL / ISCA Fellow，**结构完全单一**。原因有四：

1. **只认四种口径**：核验提示词只允许"正式院士、学会 Fellow、国际重大奖项或国家级人才"，
   并且明确排除"教授、行政职务、企业头衔"。机构研究负责人（如企业首席科学家）、
   大学领导层根本没有被纳入候选荣誉。
2. **模型偏置**：Fellow 名录最容易搜到，模型找到 Fellow 就停，不会回头确认是否还是院士 / 国家奖 / 国家级人才。
3. **候选池偏窄**：只有"名录直接匹配"或 `h-index ≥ 40` 才进入调查。中国机构的资深学者
   在 OpenAlex 上 h-index 可能只有 20–40，但因为可能持有院士 / 杰青 / 长江等称号，
   反而更容易落入未调查区。
4. **荣誉名未归一**：`Fellow of the IEEE` 和 `IEEE Fellow` 被当成两个名字，
   荣誉校验只做精确匹配，前者会被直接丢弃（既不误杀也不误判，但会漏掉）。
   导出侧 `exporter.tag_scholar` 还有一份独立的关键词匹配，与核验口径不一致。

## 2. 口径：按学术声望排序的 7 级层级

`scholar_tiers.yaml` 的 `verification.honor_catalog` 是唯一真源，规范荣誉名 → 层级：

| 层级 | 典型规范荣誉 | 是否顶尖 |
|---|---|---|
| 两院院士 | 中国科学院院士、中国工程院院士 | 是 |
| 其他院士 | NAE / NAS Member、Fellow of the Royal Society、欧洲科学院院士、英国皇家工程院院士等 | 是 |
| 重大奖项 | Turing Award、Nobel Prize、Fields Medal、Wolf Prize、国家最高科学技术奖、国家自然科学奖 / 技术发明奖 / 科学技术进步奖 | 是 |
| Fellow | IEEE / ACM / ACL / AAAI / ISCA / IAPR / AAAS / APS / IET / IFAC / ASME / RSC / ACS Fellow | 是 |
| 国家级人才 | 国家杰出青年科学基金、优秀青年科学基金、长江学者特聘教授、万人计划 | 否 |
| 知名机构核心 | 顶级机构的 Chief Scientist、Lab Director、VP of Research、Distinguished Scientist | 否 |
| 大学领导层 | 顶尖大学的 University President、Dean | 否 |
| 未达判定标准 | 其余（教授、Senior Member、普通行政/企业头衔等） | 否 |

- **层级只由"已核验"的荣誉决定**；一位学者只取最高层级作为展示层级（如 `两院院士`，
  即使同时是 IEEE Fellow）。
- `TOP_TIERS` = 两院院士 / 其他院士 / 重大奖项 / Fellow，对应导出里的"顶尖学者"。
- 荣誉名归一只走**白名单**（`honor_aliases` + 固定的 `Fellow of the …` 组织映射），
  不做模糊匹配；映射不到规范名的荣誉一律丢弃，不猜测。

## 3. 准确性保障（5 层）

1. **规范名归一**：模型给出 `Fellow of the IEEE` → `IEEE Fellow`，
   `Member of the National Academy of Engineering` → `NAE Member`，
   `杰青` → `国家杰出青年科学基金`。规范化之后必须命中 `accepted_titles` 才接受。
2. **证据门槛（沿用并加强）**：只信 `official_hosts + profile_hosts` 里的官方域名；
   证据必须来自检索工具**真实返回**的来源，模型自写的 `sources[].url` 只当作“指向哪个官方站点”的线索：
   须属官方域名且与真实来源同站（`_site`：`is.nju.edu.cn` / `www.nju.edu.cn` → `nju.edu.cn`；
   `www.acm.org` / `awards.acm.org` → `acm.org`），路径被改写或臆造不影响，换到无关站点即丢弃。
   证据摘要必须同时含姓名、荣誉词（否定句排除，并接受白名单别名如 `杰青`），
   以及署名单位或论文标题桥接；模型自述 quote 不作证据；年份必须能在唯一日期的证据里对上。
   - 姓名匹配支持连字符/空格差异（`Xiang-Yang Li` = `Xiangyang Li`）与姓序颠倒；
     中文页面可由模型提供、且在官方来源中与署名单位同时出现的别名（如 `李向阳`）桥接。
   - 署名单位使用作者在施引论文里出现过的全部单位（`affiliations`），并展开中英文/缩写别名
     （`institutions.yaml` 的 `institution_aliases`）；候选 ORCID 与来源 ORCID 一致且姓名吻合时直接锚定身份。
3. **职务类额外门槛**：`知名机构核心` / `大学领导层` 只在证据里出现顶级机构
   （`institutions.yaml` 的科技公司 / 顶尖高校名单）时才成立，普通公司头衔不计数。
4. **后置审计**：`audit(profiles)` 对每条 `verified` 荣誉回扫"有证据 + 层级可判定"，
   不满足者降级 `pending`；`stats.json` 记录 `audit.downgraded`。
5. **缓存策略**：先读 `data/cache/verified_authors_v1/` 缓存，未命中才在线检索；
   只缓存 verified 且字段完整的结果。层级在读取时按规范名重算，
   所以口径升级不会让旧缓存带错层级。

## 4. 结构多样性保障（3 道防线）

多样性只能靠**把该查的人查全**，不能靠放宽标准凑数。

1. **候选覆盖（谁进入调查）**：保留原有的"名录直接匹配 / h-index ≥ 40"，
   另外保留一个**扩展候选池**——非弱影响、`h-index ≥ min_h_index`（默认 20）且
   来自中国机构或顶级企业 / 高校的作者。他们只在需要补查时才会被用到。
2. **核验提示词按层级逐层排查**：明确 `院士 → 重大奖项 → Fellow → 国家级人才 → 机构/大学职务`
   的顺序；要求"找到 Fellow 后仍要确认是否有更高层级"；中国机构作者必须核查
   院士 / 杰青 / 优青 / 长江 / 万人计划 / 国家三大奖；顶级机构作者可计研究负责人职务。
3. **自适应补查（diversity guard）**：首轮核验后统计层级结构——
   - `single_tier`：≥2 位已核验者却只有 1 个层级；
   - `dominated`：最高层级占比 ≥ `dominance_threshold`（默认 0.75）。
   命中任一且扩展候选池非空时，取至多 `max_extra_candidates`（默认 12）位补查——
   **高校 / 科研院所候选优先于企业研究机构**（院士、国家级人才、大学领导层主要出现在学术机构，
   同类内按 h-index 降序），`focus` 提示词点名缺失的层级；结果合并后重算结构。
   补查仍补不出别的层级时，**如实记录** verdict，不降标准。

统计写入 `phase4/stats.json`：

```json
"tiers": {"Fellow": 9, "国家级人才": 1},
"honor_tiers": {"Fellow": 10, "国家级人才": 2},
"diversity": {"total": 10, "distinct": 2, "dominant": "Fellow", "dominant_share": 0.9, "verdict": "dominated"},
"diversity_expansion": {"triggered": true, "added_candidates": 12, "added_verified": 2, "tiers_added": ["国家级人才"]}
```

`tiers` 按每位学者的最高层级计；`honor_tiers` 统计全部已核验荣誉（同一人可占多层），
用于观察“最高层都是 Fellow，但荣誉结构并非只有 Fellow”的情况。

## 5. 集成位置（主流程）

```text
Phase 4 run_assessment
  ├─ select(records, rows, enabled)                  # 候选：名录 / h-index
  ├─ _run_wave(candidates)                           # 缓存优先，在线兜底
  ├─ diversity(已核验层级) → 必要时 select_expansion + _run_wave(focus=…)
  ├─ audit(profiles)                                 # 回扫，不达证据门槛降级
  ├─ attach(rows, records, profiles)                 # 写入 Formated Renowned Scholar（含 tier）
  └─ stats.json / verification_review.md
导出  exporter.tag_scholar → scholar_tiers.classify_titles（统一口径）
报告  scholar_dashboard.render_report：卡片显示层级徽章 + "学者层级分布"图
```

## 6. 验收

- 新增离线测试覆盖：规范名归一 / 别名、层级优先级、多样性 verdict、别名荣誉通过校验并带层级、
  职务类荣誉的机构门槛、`focus` 进入提示词、扩展候选选择（学术机构优先）、
  同站证据在 URL 被改写时仍可采信、无关站点证据被拒、连字符/多单位身份、ORCID 身份锚点。
- 既有 `test/test_scholar_verification.py` 全绿；全量 `pytest test` 通过（218 条）。
- 用 2026-12-14 的 Kai Yu 结果目录做离线回放（41+12 候选）：修复证据对齐全后，
  Xiangyang Li 由 `pending` 变为 `verified`（ACM/IEEE Fellow），`audit.downgraded=0`；
  该施引邻域首轮已核验者确实全为 Fellow，定向补查 12 位（学术机构优先）仍无更高级/其他层级证据，
  `stats.json` 如实记录 `diversity.verdict=single_tier`、`tiers_added=[]`。
  说明“结构不单一”靠查全与如实报告，不靠放宽证据门槛凑数。
