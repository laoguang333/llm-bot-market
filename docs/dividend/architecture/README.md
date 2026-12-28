# 从运行参数到结果

## 一局的执行顺序

| 阶段 | 入口 | 看什么 |
| --- | --- | --- |
| 参数 | [CLI](../../../crates/cli/src/bin/dividend-lab.rs) · [五股预设](../../../crates/cli/src/bin/dividend_lab/five.rs) | 先读显式选择，再应用世界默认值，解析存储、审计和干预 |
| 场景 | [dividend-five.toml](../../../scenarios/dividend-five.toml) · [分红规则](../../../crates/market/src/dividend_lab.rs) | 股票、账户、现金、费用、个人样本和可见信息 |
| 收入 | [五股路径](../../../crates/market/src/dividend_lab/five.rs) · [共同周期](../../../crates/market/src/dividend_lab/cycles.rs) · [分红权](../../../crates/market/src/dividend_lab/rights.rs) | 共同环境与公司变化、资格轮换、成对奖扣 |
| 时钟与策略 | [调度](../../../crates/market/src/engine.rs) · [活跃窗口](../../../crates/bots/src/dividend_lab/activity.rs) · [策略](../bots/README.md) | 收取成交消息、当期收付、休息或决策、提交行动 |
| 撮合 | [订单簿](../../../crates/market/src/book.rs) · [账户](../../../crates/market/src/account.rs) · [接口](../../../crates/bot-api/src/lib.rs) | 可用现金、可售股份、排队、部分成交、撤销和双方手续费 |
| 资金与换人 | [外部资金](../../../crates/market/src/dividend_lab/investors.rs) · [资金账](../../../crates/market/src/dividend_lab/capital.rs) · [补位](../../../crates/bots/src/dividend_lab/five.rs) | 库存和现金衔接，区分成交、私人收付和外部增减 |
| 收局 | [输出决策](../../../crates/cli/src/bin/dividend_lab/storage.rs) · [列式记录](../../../crates/cli/src/bin/dividend_lab/columnar.rs) | 输出档位、有效参数、版本、账户结果和行情 |

## 哪个参数才算数

原始场景文件给出五股和参与者的配置。无预设选择时启用 `--five-world`，所以场景文件中的 6,000 tick 与主线默认 600,000 tick 可以同时成立。显式 `--five` 运行基础五股对照，`--scenario FILE` 只读自定义场景。复算时同时看输入文件、`summary.json` 的 `args`、`settings`、`population`、`activity` 和最终运行时长。

单线程适合逐单核对。多线程优先保证性能和账本约束，订单相遇的次序可能变化。个人时钟决定观察和结算时点，成交进入共享盘口后，另一方按消息队列接收。不能把某个账户的休息解释为全市场停盘。

## 记录和审计分开

- `--output` 决定留下什么。默认 `market` 的摘要含 `storage` 字段，历史文件布局把保存策略另写到 `storage.json`。只想看分局成绩可用 `summary`。
- `--audit` 启用详细核对，常规局不做逐户逐期审计。普通收局保留一次基本账本检查，所以 `audits` 计数可能为 1。查看 `storage.audit` 和 `audited_account_ticks` 判断是否做了详细审计。
- `--record-book` 是记录行为，要求单线程当前五股世界。专用的 `--book-study`、`--liquidity-audit`、`--motive-audit` 和分支试验另有约束。见[存储与复验](storage.md)和[动机实验](../research/center-study/motive-method.md)。
- 审计和普通程序可分开构建，例如给专用构建加 `--target-dir target/dividend-branch-audit`，避免后续普通命令取错程序。历史脚本校验的是当时的原局或程序指纹，不能靠改哈希把新版本当成历史版本。
