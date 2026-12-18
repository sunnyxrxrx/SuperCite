# `plan_investigation` 全局选作与首轮预算

[工具索引](README.md)

[发现候选作品](discover_scholar.md)后调用。优先考虑符合调查偏好的作品，必要时可从候补中补选。调查总体影响且用户未指定覆盖方向时，主 Agent 从候选作品归纳 1–4 个上位研究方向，补选后仍按全局去重计数。这个数量限制只用于规划，不限制主页提取的学者领域。

`works` 中每项给出 `target_id`、`reason`、`topics` 和 `goal_ids`。指定方向使用任务中的原名。无法纳入的点名作品或方向，在 `skipped` 中逐项写明原因。补选只提交新作。

程序在剩余作品上限、采集上限、有效精读、尝试次数和决策轮次内限制计划规模。每篇预留开篇和试读各一轮，末尾保留一轮收尾。可用名额按计划顺序均分，余数从第一篇起分配，每篇最多 5 篇。返回 `plan` 中各篇的 `trial` 和剩余 `extra_budget`。例如 4 篇作品、30 个名额，首轮各 5 篇，预留追加 10 篇。

每次只执行一个工具。首轮结束后模型在 `work_scope.works` 比较各篇收益和线索，自主选择追加、补选、换版本、核验署名者或结束。计划和实际消耗可在 `investigation.html` 回看。

[计划与调度实现](../../citationclaw/agent/work_schedule.py) · [目标证据](../../citationclaw/agent/goal_evidence.py)
