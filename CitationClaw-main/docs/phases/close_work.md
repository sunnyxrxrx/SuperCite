# `close_work`：关闭当前代表作

[工具索引](README.md)

**何时调用：** 当前作品已回答、继续收益低、技术受阻，或要给其他范围留预算时。若还有应核验的署名且轮次允许，程序优先核验。

**输入：** 指定 `target_id`。 `outcome` 可为 `answered`、`low_yield`、`technical_block`、`reserve_budget`；`reason` 写已确认什么、还缺什么、为什么不再读。

**怎么做：** 校验当前确有活跃作品；声称 `answered` 时须有有效正文和所需目标支持。记录关闭时的证据和队列信息，清空活跃队列，但保留已读证据和已采集信息。

**输出：** `target_id`、关闭原因和理由、`unread_relations`、`read_blocker`，必要时记录未核验原因。普通切换无需关闭作品。

**代码：** [`WorkSchedule.close_work()`](../../citationclaw/agent/work_schedule.py)、[关闭前核验](../../citationclaw/agent/supervisor.py)。

## 关闭改变的是调度状态，不是材料

- 调度把该作品写入 `closed`，记下关闭理由、当时已见的证据 ID、未读关系数和 `read_blocker`，然后释放 `active` 和当前队列。采集记录和判读不删。
- `answered` 不是主模型填了就算。要有当前作品的有效正文，对它适用的正文目标也要有支持；仅有一批少量背景证据时，不能声称回答了「方法采用」。
- 有待核验作者且还有轮次时，Supervisor 可以把关闭先换成一次核验。轮次不足或没有待核验候选会留下不同记录；工具本身没有内部模型。
- 关闭后全局继续看 `required_next` 和预算。将来如果合法回访，程序利用关闭时的证据快照判断传来的证据是否是之后新增的，并复用采集结果重建未处理队列。详见 [`start_work`](start_work.md)。
