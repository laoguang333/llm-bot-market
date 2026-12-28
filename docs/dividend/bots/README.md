# 谁在下单

[四类日线策略与历届对战](classics.md) · [三家大资金的判断](../research/intent.md) · [分红动机和执行假设](../design/README.md)

市场决定分红资格和收付。bot 负责判断和下单。分红户不会因为持有别人的股票而获得对方的私人样本。公开交易者也不能通过改一个策略标签取得分红。

| 账户 | 主要动机 | 读代码的起点 |
| --- | --- | --- |
| 收息、轮动、折价 | 保留预计有收入的库存、在五股间比较、按折让改变交易仓位 | [目标仓位](../../../crates/bots/src/dividend_lab/styles/live.rs) · [人群分配](../../../crates/bots/src/dividend_lab/styles.rs) |
| 趋势、反转、订单流 | 判断走势延续或修复，跟踪主动成交和盘口方向 | [交易判断](../../../crates/bots/src/dividend_lab/styles/live.rs) · [追涨](../../../crates/bots/src/dividend_lab/styles/rush.rs) |
| 单边价差、双边做市 | 赚取成交价差，同时控制库存和跨股资金占用 | [报价](../../../crates/bots/src/dividend_lab/styles/quotes.rs) · [成交后反馈](../../../crates/bots/src/dividend_lab/styles/feedback.rs) |
| 海龟、双均线、布林带、配对 | 根据已收日线交易或换仓，属于纯交易户的子群 | [日线策略](../../../crates/bots/src/dividend_lab/styles/classic.rs) |
| 看盘与全知研究席 | 观察额外的当期分红信息能带来多大差异 | [研究席](../../../crates/bots/src/dividend_lab/research.rs) |
| 潮汐、北辰、回澜 | 从盘口和成交估计资金方向、需求和对手，管理库存与退出 | [潮汐](../../../crates/bots/src/dividend_lab/funds/tide.rs) · [北辰](../../../crates/bots/src/dividend_lab/funds/north.rs) · [回澜](../../../crates/bots/src/dividend_lab/funds/south.rs) |

## 容易混淆的开关

- `--trader-pct` 决定普通户中仅靠交易的比例，当前默认 50%。每股的分红名额在剩下的可分红池内分配。例如普通户有 800 人，默认有 400 人在池中，每只股票当期约 240 人有权。某一户可能同时拥有多股的权利。
- `--classic-pct` 控制趋势和反转子群采用日线策略的比例，当前默认 60%。设为 0 仍有其他公开交易者。
- `--fund-size 0` 关闭三家大资金。`--fund-probe hold` 在受支持的审计局中保留席位和原仓，禁止主动交易。这两种对照的初始资产和座次可能不同。
- `--trader-pct 0` 会关掉普通交易户和默认大资金，仍有研究席和分红户中的行为假设。纯分红基准需要另做设计。
- `--five-world-legacy` 选择历史阵容，`--output legacy` 选择历史文件格式。改变其一不会自动改变另一项。

查动机时，先确定账户编号和任职代次。补位后同一席位可能已经换人。再区分当期目标、持仓、尚未成交的委托和最后的真实成交，对照[动机核验方法](../research/center-study/motive-method.md)。
