# 从运行参数到结果

## 一局的执行顺序

| 阶段 | 入口 | 看什么 |
| --- | --- | --- |
| 参数 | [CLI](../../../crates/cli/src/bin/dividend-lab.rs) · [五股预设](../../../crates/cli/src/bin/dividend_lab/five.rs) | 先读显式选择，再应用世界默认值，解析存储、审计和干预 |
| 场景 | [dividend-five.toml](../../../scenarios/dividend-five.toml) · [分红规则](../../../crates/market/src/dividend_lab.rs) | 股票、账户、现金、费用、个人样本和可见信息 |
| 收入 | [五股路径](../../../crates/market/src/dividend_lab/five.rs) · [共同周期](../../../crates/market/src/dividend_lab/cycles.rs) · [分红权](../../../crates/market/src/dividend_lab/rights.rs) | 共同环境与公司变化、资格轮换、成对奖扣 |
| 时钟与策略 | [调度](../../../crates/market/src/engine/scheduler.rs) · [逐户执行](../../../crates/market/src/engine.rs) · [活跃窗口](../../../crates/bots/src/dividend_lab/activity.rs) · [策略](../bots/README.md) | 收取成交消息、当期收付、休息或决策、提交行动 |
| 撮合 | [订单簿](../../../crates/market/src/book.rs) · [账户](../../../crates/market/src/account.rs) · [接口](../../../crates/bot-api/src/lib.rs) | 可用现金、可售股份、排队、部分成交、撤销和双方手续费 |
| 资金与换人 | [外部资金](../../../crates/market/src/dividend_lab/investors.rs) · [资金账](../../../crates/market/src/dividend_lab/capital.rs) · [补位](../../../crates/bots/src/dividend_lab/five.rs) | 库存和现金衔接，区分成交、私人收付和外部增减 |
| 收局 | [输出决策](../../../crates/cli/src/bin/dividend_lab/storage.rs) · [列式记录](../../../crates/cli/src/bin/dividend_lab/columnar.rs) | 输出档位、有效参数、版本、账户结果和行情 |

## 哪个参数才算数

原始场景文件给出五股和参与者的配置。无预设选择时启用 `--five-world`，所以场景文件中的 6,000 tick 与主线默认 600,000 tick 可以同时成立。显式 `--five` 运行基础五股对照，`--scenario FILE` 只读自定义场景。复算时同时看输入文件、`summary.json` 的 `args`、`settings`、`population`、`activity` 和最终运行时长。

单线程适合逐单核对。多线程优先保证性能和账本约束，订单相遇的次序可能变化。个人时钟决定观察和结算时点，成交进入共享盘口后，另一方按消息队列接收。不能把某个账户的休息解释为全市场停盘。

## 哪些计算可以合并

单线程按 `(tick, 账户序号)` 依次执行。前面已完成这一期的人数超过一半时，参考时钟才前进一格。这与原优先队列逐户取出的顺序、较低中位数一致。多线程继续按时间偏差上限调度，只有多线程才分配就绪队列和进度直方图。两条路径及审计分支共用同一个账户执行函数。

| 可以复用的内容 | 必须保留的边界 |
| --- | --- |
| 同一时点的分红样本和资格 | 单线程每期取一次面板。逐户先收取挂单回执，再按本人持股、资格和有符号余数结算。只有全知席能看到整张面板 |
| [公开行情](../../../crates/market/src/engine/public_view.rs) | 每个工作线程按股复用。盘口版本相同且本人应读的最近成交后缀长度相同时才能复用整份公开数据。挂单、成交、撤单、标记价变化及分支回退均在发布时使旧版本失效 |
| 行动和撮合缓冲区 | 观察器借用本次提交的行动。工作线程复用撮合结果和成交回执的缓冲区，事件按账户投递一次，每次都重新填入私人样本 |

普通策略已经共用账户生命周期、个人时钟和执行接口。新增相近策略时优先在现有策略层区分估值和下单逻辑。若按策略重排账户，或一次给整批账户发同一张盘口，后手可能看不到先手的成交或撤单，连同价排队也可能变化。

单线程还会用当期面板更新[开局持有基准](../../../crates/market/src/dividend_lab/passive.rs)，保留逐股有符号余数和每根 K 线的面板汇总。600,000 tick 的五股局为汇总多用约 18.3 MiB。这些数据只用于收局报告。审计局收盘后另行重算并比对。多线程仍在收盘后按时间顺序计算基准，避免增加全场等待。单线程的 `engine_seconds` 现在包含基准计算，跨版本比较性能用完整进程墙钟。

## 记录和审计分开

- `--output` 决定留下什么。默认 `market` 的摘要含 `storage` 字段，历史文件布局把保存策略另写到 `storage.json`。只想看分局成绩可用 `summary`。
- 普通局的 `audits` 和 `audited_account_ticks` 均为 0。价格、可用资金、可售股份、自成交限制及运行错误处理始终生效。
- `--audit` 启用[逐户分红和组合奖扣复核](../../../crates/market/src/dividend_lab/audit.rs)、公开行情复用核对、个人时钟和人数核对。每 200 tick 做一次守恒检查，最后一期先投递剩余消息并结算，再核对收局账本。
- `--record-book` 是记录行为，要求单线程当前五股世界。专用的 `--book-study`、`--liquidity-audit`、`--motive-audit` 和分支试验另有约束。见[存储与复验](storage.md)和[动机实验](../research/center-study/motive-method.md)。
- 审计和普通程序可分开构建，例如给专用构建加 `--target-dir target/dividend-branch-audit`，避免后续普通命令取错程序。历史脚本校验的是当时的原局或程序指纹，不能靠改哈希把新版本当成历史版本。
