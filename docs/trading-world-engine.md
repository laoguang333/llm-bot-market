# 交易世界的运行与架构

[Tier 0 设计](trading-world.md) · [玩家手册](player.md) · [行为与收线实验](retail-behavior/results.md) · [追涨归零与回落](retail-divergence/results.md) · [供需曲线实验](retail-curves/results.md) · [大单冲击与补单研究](retail-liquidity/results.md) · [性能实测](trading-world-performance.md) · [四周期实验](retail-cohorts/results.md)

这里维护期货交易世界。玩家要能亲自试一种手法，研究脚本要能在同样的市场条件下复验它。股票对抗和斗兽仍有各自的程序与规则。

## 从哪里开始

在仓库根目录执行。玩家入口依赖 Python 3.11+、Rust、仓库内模型和本地历史库。运行模拟盘只用 Python 标准库。也可以双击 [启动模拟盘.cmd](../启动模拟盘.cmd)。

| 任务 | 入口 |
|---|---|
| 开局 | `python -B -m tools.trading_world play --open` |
| 供需曲线实验 | `python -B -m tools.trading_world play --execution curve --port 0 --open` 或 [独立启动器](../启动供需曲线模拟盘.cmd) |
| 行为模拟盘 | `python -B -m tools.trading_world play --execution curve --crowd --operator ambush --port 0 --open` 或 [独立启动器](../启动行为模拟盘.cmd) |
| 同仓对照实验 | `python -B -m tools.trading_world behavior --codes p --seed 111001 --pairs 12 --out target/behavior-p`，每种角色组合独立撮合 |
| 基础检查 | `python -B -m tools.trading_world check`，运行订单簿、市场、玩家桥接与图表测试，需要 Node.js |
| 行情与账本复验 | `python -B -m tools.trading_world check --audit`，构建 release 并检查五个品种 |
| 研究脚本 | `python -B -m tools.trading_world check --research`，另测特征、检索、计划、执行与评分，需安装研究依赖 |
| 性能对照 | `python -B -m tools.trading_world bench --baseline <旧版程序路径> --out runs/world-bench.json`，当前版需先构建 release |
| 输出复验 | `python -B -m tools.trading_world bench --codes p v l pp bu --repeat 1 --reference docs/trading-world-performance.json`，无需保留旧程序 |
| 开局与冲击复用 | `python -B -m tools.trading_world bench --suite reuse --codes p --reference docs/trading-world-performance.json`，比较独立预热与复用 |
| 重建实验 | [数据准备与运行步骤](retail-cohorts/results.md#如何复现)，批量入口保留在 [cohort_run.py](../tools/neural/cohort_run.py) |

[场景配置](../tools/trading_world/scenario.py) 是手动盘和研究脚本的共用入口。默认棕榈油 P、种子 `111001`、`parent` 量能方案。背景执行默认 `tasks`，可单独切到 `curve`。从[曲线定义与执行](../crates/market/src/bin/retail/world/plans/background/curve.rs)查看各周期按价格、计划时钟、实际成交决定报价的方式。两种规则只在开局前共用预热状态。品种规模来自[校准表](retail-acceptance/scale.json)。在这里改参数后，检查同一场景的玩家任务与批量任务是否相同。

- `models/` 存放已训练模型。模拟时读取模型，不在开局时训练。
- `runs/retail-cohorts/book/` 存放本机历史索引、训练行、MACD 曲线和时段成交量。按品种加载。v3 在内存中保留二进制行，逐行校验，生成计划时复用解码缓冲区。v1 和 v2 继续从 JSON 读取。已有数据可重复使用。
- `runs/retail-cohorts/{link-parent,rank-quantile,study-rolling}/` 存放种子 `111001` 的实验对照。五品种回归用到这些文件。基础检查不需要这些存档。
- `docs/retail-*/` 保留各代实验口径与结果。复现实验时另选输出目录，保留旧结果用于核对。

## 哪一层负责什么

| 位置 | 责任 |
|---|---|
| [本机服务](../tools/trading_world/player.py) · [页面](../tools/player) | 校验场景和页面版本，向 Rust 提交命令，显示账户、盘口与已发生的行情。旧入口 `tools/neural/player.py` 仍可用。 |
| [Rust 入口](../crates/market/src/bin/retail-lab.rs) · [配置](../crates/market/src/bin/retail/world/config.rs) | 分发 `player`、`behavior`、`plans`、`horizons` 和历史命令，在建局前检查参数及其组合。 |
| [市场时钟](../crates/market/src/bin/retail/world/clock.rs) | 唯一的半秒推进顺序。负责订单到期、普通交易者决策、做市组轮换和收线。批量跑整分钟，手动盘能停在分钟内。 |
| [背景计划](../crates/market/src/bin/retail/world/plans/background) | [检索](../crates/market/src/bin/retail/world/plans/background/retrieval)选择历史案例，[日历](../crates/market/src/bin/retail/world/plans/background/calendar.rs)提供成交量节奏，[计划](../crates/market/src/bin/retail/world/plans/background/schedule.rs)冻结额度与价界，[执行](../crates/market/src/bin/retail/world/plans/background/execution.rs)处理子单和排队，[任务](../crates/market/src/bin/retail/world/plans/background/tasks.rs)结算履约与价格。 |
| [交易者](../crates/market/src/bin/retail/traders/mod.rs) · [决策](../crates/market/src/bin/retail/traders/decision.rs) · [账户行为与做市](../crates/market/src/bin/retail/traders/flow.rs) | 普通交易者和做市组的决策、个人状态与到期队列。新行为要能解释哪类账户在什么条件下开仓、平仓或停止。开启[行为账户](../crates/market/src/bin/retail/world/behavior)后，部分席位使用自己的成本和延迟信号，复用原有撤单和到期队列。 |
| [玩家](../crates/market/src/bin/retail/world/player.rs) · [实验](../crates/market/src/bin/retail/world/experiments.rs) | 玩家和实验交易员共用 0 号席位。实验可从相同起点更换操作与背景策略。 |
| [操盘 bot](../crates/market/src/bin/retail/world/player/operator.rs) · [离线对照](../crates/market/src/bin/retail/world/player/experiment.rs) | 自动玩家共用手动盘的委托入口。定时压力实验、报价错峰和同仓分支只用于研究。 |
| [账户与行情](../crates/market/src/bin/retail/mod.rs) · [撮合](../crates/market/src/book.rs) · [结算](../crates/market/src/bin/retail/clearing.rs) | 按价格、时间优先撮合，逐笔记录双方持仓和账本。实际成交带是玩家成交、行情和计划履约的共同依据。 |

## 一笔订单怎样影响市场

1. 开局预热 4,680 分钟。每个周期只读自己已收线的历史。10 秒、1 分、5 分、30 分四组独立运作，在同一时刻需要重搜时先定大周期候选，再处理子周期。历史案例提供意愿和执行节奏。
2. 每半秒先给自动玩家处理上一时隙后的观察与撤单机会。随后处理到期与背景计划，再提交玩家或实验交易员的指令，随后按原有时刻处理普通交易者和做市组。执行器可在预设条件内撤挂、等待、追价。盘中冲击不能改写本周期已定的计划。
3. 撮合生成成交。背景组和玩家在本时隙结束前各自读取同一份成交带。图表使用实成交手数，普通交易者的历史成交量另按人口规模归一化。每个周期收线后才能用新行情决定续用或更换案例。
4. 盘中暂停保留未完成的分钟、委托队列、随机数位置与任务进度。手动盘在第一笔有效委托前复制市场和未完成的分钟。自动盘从第一步就分出无玩家对照。随后对照路径独立推进，不接收玩家指令。比较时按同一模拟时间看两条路径，区分未实现收益、实际退出和净收益。

## 行为账户与玩家席位

`Scenario.opening()` 在基础任务外传递 `crowd` 和 `operator`。旧手动场景保留原始任务格式。行为账户在预热的第一步就参与市场，进入可玩时段时只清空本局统计。仓位、成本、手续费、冷却、观察历史和未完成的订单都要继承。更换行为开关会换开局。品种、种子与开关相同时，更换玩家席位使用同一份预热状态。

自动与手动玩家互斥。策略只能获得自己的仓位及均价、公开最优报价和滚动信号。决策时刻由独立随机序列控制。最后两分钟只允许自动玩家减仓。期末有余仓时，报告盯市和余量，不能计入已退出收益。账户动机统计只在收局后返回。专门的 `--audit` 模式才会独立重放行为账户账本、校验触发条件并收集审计样本。

## 检索怎样减少重复计算

[检索索引](../crates/market/src/bin/retail/world/plans/background/retrieval/index.rs)先查两个最近的分桶。每个交易日只保留一个最低距离的历史起点，同分时按原始行序。日期不足 8 个才补扫全库。这样不用在扫描每个候选点时反复搬动排名表。

[MACD 精排](../crates/market/src/bin/retail/world/plans/background/retrieval/trajectory.rs)仍对最多 24 个不同日期的候选逐一比较，每条曲线保留 120 个时点的三项数值。候选起点的曲线提前按检索顺序连续存放，后续行情仍从原始位置读取。这样换取了更快的反复查找，保留原有距离、排序和采样规则。

## 开局可以复用到哪里

- 同一品种的只读案例库随工作进程保留。同局重来从原始开局分出市场。同种子切换量能方案或背景执行规则保留预热期的窗口、收线位置和随机序列，丢弃旧局的玩家操作。
- 每个品种另存最近三个种子与行为账户开关组合的原始开局。若没有命中或开局配置不相容，按新参数重新预热。
- 本机服务最多保留两个品种的工作进程。换品种时先准备新开局，再将原品种重置并留待复用。返回时按请求的种子和量能方案重开。若空闲进程已退出，重新加载该品种。缓存里没有玩家的盘中状态。
- [批量分支](../crates/market/src/bin/retail/world/plans/background/matrix.rs)只允许共享完全相容的预热期。4,680 分钟处四周期同时收线，预热时干预席位一直空闲，正反向冲击才可以复用同一开局。修改普通交易者配置、种子、预热长度等条件会阻止共享。
- [实验脚本](../tools/neural/cohort_run.py)按可共享条件分组，Rust 逐项复核，随后各组独立生成计划和成交。每个方向仍然单独出文件。传入 `--separate` 可逐个方案、逐个方向重新预热，用于验证共享结果。
- [批量调度](../tools/trading_world/batches.py)按品种排队。每个工作进程优先继续处理已加载品种，做完后再帮助其他品种。不同进程不共享持仓或随机序列。切分单位是整组实验，保留组内可复用的预热。

## 改动后怎样判断

纯整理与加速对照固定种子下的完整输出，尤其检查开局、第一次干预前的盘口、挂单排队、部分成交、同局重来和对照行情。开发新策略时另外记录行为差异与研究结果。行情相似性、账户反应、任务履约和玩家收益各自评价。

`--audit` 显式打开账本、头寸、队列、计划和分组核对。`check --audit` 还会将棕榈油两套量能方案、两个冲击方向的共享结果与逐一独立预热的四份结果对照。详细任务回放还需研究任务的 `--plan-detail`。正式性能测试关闭审计，使用相同 release 配置，串行交替测量，不改变 bot 的观察与决策频率。
