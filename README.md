# llm-bot-market

## Tier 0 · 私人分红股票世界

**[S1 两次回到 23.97 元 · 独立档案](archive/dividend-lab-v4-s1-438209/README.md)**　[打开多周期原图](archive/dividend-lab-v4-s1-438209/replay.html) · [盘口解读](archive/dividend-lab-v4-s1-438209/index.html) · [继续研究中枢](docs/dividend-lab/episodes/v4-s1-438209/README.md)。保留 V4 原局、五股选段数据、历史源码和复现命令。标签 `dividend-lab-v4-s1-438209`。

**[实验记录与存储](docs/dividend-storage.md)**　默认保留 5 tick 行情和资金流，支持精简汇总、独立审计、逐笔盘口和 DuckDB 跨局查询。旧版复现工具继续读取原格式。

**[五股大资金对战](docs/dividend-classics.md#大资金对战)** · [三局回放](docs/dividend-lab/funds.html)　默认增加三家各持普通户 30 倍资产的交易者。可轮换座次，按恢复原仓后的现金增量排名，支持五股逐日回放。

**[当前五股阵容](docs/dividend-classics.md)**　`--five-world` 默认启用海龟、双均线、布林带和配对调仓。四类都能参与择优补位。旧防守户已退出当前阵容。

**[第二版已封板 · dividend-lab-v2](docs/dividend-v2.md)**　当前程序用 `--five-world-legacy` 重放封版。保留 800 个普通账户的 500 日结果指纹与短局审计命令。

**[五股市场](docs/dividend-market.md)**　[用 `--five-world` 开局](docs/dividend-market-reproduce.md) · [低分红与新人带股，500 日五股图](docs/dividend-lab/market/open-601501.png) · [历史同屏回放](docs/dividend-lab/market.html) · [五股同步急跌图](docs/dividend-lab/market/five-rolling-601501.png) · [实验口径](docs/dividend-market-plan.md)。`--five --growth S5=10 --rights 60:12000` 让五股各自轮换分红资格。`--rights 60:0` 冻结相同的开局名单。

**[分红升至十倍，股价怎样走](docs/dividend-cycle.md)**　[打开 24 万与 60 万 tick 交互回放](docs/dividend-lab/cycle.html) · [流动性与急跌](docs/dividend-book-check.md) · [机制与命令](docs/dividend-cycle-reproduce.md)。五股长局对照保留相同开局和个人扰动，可切换分红路径、择优补位、新人带资、提取和返费。

**[五股分红市场](docs/dividend-five.md)**　[打开实验回放](docs/dividend-lab/five.html) · [查看总览](docs/dividend-lab/five/overview.png)。用 `dividend-lab --five --out 新目录` 启动。S1 和 S2 配对奖励，S3 和 S4 配对扣款，S5 独立。至少两只股票的分红中心持续移动，亏损交易员离场后由新人接管原账户。省略 `--five` 保留十股入口。

**[第一版已封板 · dividend-lab-v1](docs/dividend-v1.md)**　保留十局长跑的场景、参数和重放指纹。查看 [第 6 局 S2 逐笔复盘](docs/dividend-s2.md) 和 [多周期行情](docs/dividend-lab/horizon.html)。不带参数的历史默认配置与封版配置不同。

**[10 局长时间运行的研究结论](docs/dividend-horizon.md)**　[打开多周期 K 线和 MACD](docs/dividend-lab/horizon.html) · [100 条路径同尺度对照](docs/dividend-lab/horizon/atlas.png)。每股 3,000 根基础 K 线。无外部事件，保留私人分红变化、止盈、解套和追价。研究批次默认关闭逐账户审计。

**[套牢成本、解套卖压与 A 杀](docs/dividend-pressure.md)**　[查看 K 线、成本分布与同起点对照](docs/dividend-lab/pressure.html)。在 `--population adaptive` 下加 `--holders-pct 50 --release sell` 观察回本卖出，加 `--rush-pct 100 --rush-breakout --rush-post-bps 50` 观察追价挂单。两个实验可以分开运行，默认都关闭。

**[趋势止盈与内生反转](docs/dividend-reversals.md)**　[打开离线 K 线，查看实际接盘者](docs/dividend-lab/turns.html)。用 `--population adaptive --trader-pct 60 --trend-share 65 --variant fixed --seed 85201 --threads 1` 运行固定私人分红实验。趋势与逆向按 65∶35 分配，零分红做市者使用自有资金。加 `--attribution` 输出成交归属。省略新参数仍使用原来的混合策略。

[八类策略与零分红交易者](docs/dividend-profiles.md) · [对照 K 线与群体账本](docs/dividend-lab/profiles.html) · [随机活跃窗口实验](docs/dividend-windows.md) · [第一轮与分红机制](docs/dividend-lab.md) · [场景](scenarios/dividend-lab.toml)。`dividend-lab` 默认让 2,400 名领息者和 1,600 名纯交易者成群随机上线，在十只股票的连续订单簿中跟进交易。另有四个零分红研究席位。用 `--trader-pct 60` 将普通账户中的纯交易者增加至 60%。`--population classic` 复现活跃窗口实验，再加 `--activity fixed` 回到第一轮。四周期期货、旧股票和斗兽沿用自己的规则。

在新目录中复现图表第一局，运行 `cargo run --locked --release -j 8 -p cli --bin dividend-lab -- --output legacy --threads 1 --seed 83101 --out runs/dividend-profile-example`。Windows 上请按本机半核预算调整构建任务数。

## Tier 0 · 期货交易世界

**[亲自下单](docs/player.md)**　Windows 双击根目录的 [启动模拟盘.cmd](启动模拟盘.cmd)，或运行 `python -B -m tools.trading_world play --open`。开局暂停，买卖直接进入四周期市场的订单簿。可以跟同一起点的无玩家行情比较，也可以从同一盘口重来。

**[试用供需曲线版](启动供需曲线模拟盘.cmd)**　也可以在「新开一局 → 背景执行」里切换。同品种、同种子和相同行为账户设置可从相同盘口比较。四个周期按价格、时间和实际成交量决定剩余买卖意愿。见[交互回放](docs/retail-curves/index.html)和[五品种实验](docs/retail-curves/results.md)。

**[观察韭菜 bot 和操盘 bot](启动行为模拟盘.cmd)**　启动后点「跑到收局」看扣费后的结果，再点「行为复盘」看实际成交。想自己试，可在「新开一局 → 玩家席位」选「亲自下单」。[七种手法、远价随机对照与收线效应](docs/retail-behavior/index.html) · [实验记录](docs/retail-behavior/results.md)

**让玩家在模拟市场里发掘和验证操盘手法。** 当前期货交易世界（`retail-lab`）围绕三种角色设计。

| 角色 | 要回答的问题 |
|---|---|
| 背景 bot · 拟合市场表象 | 没有玩家介入时，行情能否自然呈现接近真实市场的 K 线、成交量和流动性？ |
| 韭菜 bot · 拟合市场里象 | 同样一根大阳线，谁因害怕踏空而追涨，谁因空头亏损扩大而被迫回补，谁仍选择观望？ |
| 玩家 · 研究操盘技巧 | 如何利用这两类 bot 的流动性和行为反应？算上交易成本和退出风险，手法还能否奏效？ |

[交易世界设计与分层验证](docs/trading-world.md) · [市场回放](docs/retail-cohorts/index.html) · [玩家介入前后对照](docs/retail-cohorts/index.html#view-impact)

### 维护与复验

[运行与架构](docs/trading-world-engine.md) · [性能实测与复验](docs/trading-world-performance.md) · [场景参数](tools/trading_world/scenario.py) · [市场时钟](crates/market/src/bin/retail/world/clock.rs) · [玩家说明](docs/player.md)

```powershell
python -B -m tools.trading_world play --open
python -B -m tools.trading_world check
```

### 当前实验

[四周期交易实验](docs/retail-cohorts/index.html)比较独立检索、逐层筛选、同一段历史和偏离后重搜。[案例检索](docs/retail-cohorts/index.html#view-search)能并排查看 120 根量价与 MACD。[玩家冲击](docs/retail-cohorts/index.html#view-impact)和[执行与评分](docs/retail-cohorts/index.html#view-tasks)从同一盘口回放，能查到每一笔限时任务的成交价。[连续放量](docs/retail-cohorts/index.html#view-stability)可追到每半小时选中的历史合约，比较父案例原量、分位校正和实际成交。共同放量时段只影响需求，价格由订单簿撮合。[实验报告与复现命令](docs/retail-cohorts/results.md)

<details>
<summary>历次期货实验与研究报告</summary>

[四周期检索与盘口回放](docs/retail-trajectory/index.html)可比较旧版、新版与真实市场，也可以在[同一盘口切换买卖冲击](docs/retail-trajectory/index.html#case)。每组按自己的 120 根已收盘 K 线和 MACD 重搜案例，提前决定四项买卖预算。玩家订单直接参与撮合。[大单反馈](docs/retail-trajectory/index.html#feedback)可以分开看更新起价、重新检索和跳过一轮带来的差异。[实验报告](docs/retail-trajectory/results.md)分别检验计划、成交与最终走势。

[历史相似 K 线检索](docs/retail-retrieval/index.html)按已收线的量价和 MACD 找 8 个历史案例，整段接入其中一天的真实后续，可逐根核对来源。[试验报告](docs/retail-retrieval/results.md)分开比较直接接续、转成四周期订单后的撮合，以及早年留出的复核结果。

[四周期的买卖需求与分档执行](docs/retail-ladder/results.md)让每个周期代表一群交易者。四组网络分别读入 120 根量价和 MACD 历史，在下一根开始前确定急买、急卖、缓买、缓卖的数量与日程。报告分开检验计划和撮合后的行情。[离线量价对照](docs/retail-ladder/shapes.html)可同尺度比较真实期货、旧版、仅近端挂单和 ATR 分档。回放可逐份核对四段额度、三档挂单和实际成交。

[远期指标、订单流与逐波阻力](docs/retail-outlook/results.md)比较五组背景网络。四个账户分别预测自己周期的第 3、6、12 根结果，检验 MACD 转向、下一根订单倾向和第五波买入的推动幅度。离线回放可对照当时的预测和后来收线的结果。

[长历史、MACD 背离与连续五波操作](docs/retail-memory/results.md)比较六种背景模型，四个周期各自预热至少 156 根。用同一时刻第一次买入做对照，区分此前操作留下的影响和当时的行情。离线回放可查看每份计划产生时的 DIF、DEA 和连续背离次数。

[四个周期独立收线下单](docs/retail-plans/results.md)用五个品种的 20 个独立网络学习下一根本周期 K 线的交易计划。逐波取消大户委托，比较常规、双倍手数与长周期提前释放额度。回放可看每分钟的剩余急单、慢单和限价。

[四周期神经网络与大户五波交易](docs/retail-horizons/results.md)用真实一档 Tick 训练背景订单流，在同一盘口比较固定报价、随盘报价和网络实时响应，分开统计大户的成交对手、停手后各组持仓和清仓收益。附离线回放生成方法。

[盘口挂单、有限买量与盈亏反应](docs/retail-flow/results.md)用一档快照和持仓量训练退档风险与平仓倾向，在同一盘口短暂暂停挂单户开仓，追踪恢复后普通散户的亏损平仓和价格变化。

[五波拉升与真实期货回撤对照](docs/retail-resilience/results.md)在最新双均线市场逐波取消大户买单，量出新增冲击和停买后强平的影响。用五品种真实分钟线与一档报价核对回撤，比较部分强平、滞涨止盈和个人限价调整，附棕榈油配对路径。

[双均线散户报价实验](docs/retail-quotes/results.md)比较同样看多或看空时逐单抽价、固定个人挂单偏好和有价格上限的追单。用五种期货的真实一档 Tick 检查大实体 K 线是否伴随买卖报价移动，附大户三波买入的同种子对照图。

[双均线散户实验与 PVC K 线](docs/retail-lines/results.md)使用 2,048 分钟图形训练回归和远离冲动，比较散户自由交易、重复买入和停手后的走势。

[心理价位与目标仓位四组实测](docs/retail-intent/results.md)比较原网络和三种执行方式，追踪低位买单的实际成交、重复拉升和网格净利，附 PVC 同一波次续涨、震荡和回落的 K 线。

[第三波边拉边出与散户多杀多实验](docs/retail-distribution/results.md)从同一盘口对比挂单出货、主动出货和持续持仓，按个人成本追踪第一批亏损卖盘会不会带动第二批多头平仓，附逐分钟 K 线和成交量。

[五轮拉升实验与 K 线图](docs/retail-waves/results.md)复测在第三、第四、第五波分别停手的路径。第五波后 120 条新路径均续涨，配对实验量出了空头强平对停手后行情的影响。

**期货世界第六版未通过散户行为验收。** 扩容后常规网格的盈利降到阈值内，五个品种的量价形态与三轮拉升后的走势仍未达标。[验收标准](docs/retail-acceptance.md) · [五品种实测、K 线与三轮拉升图](docs/retail-acceptance/results.md)

[期货世界第六版研究报告](docs/retail-v6.md) · [打开分歧矩阵与 K 线盲测](docs/retail-v6/compare.html)。每个品种训练 120 个网络，观察同一行情下的预测差异、交易选择和大户停手后的散户委托。

[期货世界第五版研究报告](docs/retail-v5.md) · [打开新旧 K 线盲测](docs/retail-v5/compare.html)。散户用 BOLL、MACD（24、52、9）和账户状态决策，不读取报价。完整订单簿撮合限价和市价委托。比较 4,000 至 100,000 户的流动性、300 手大户实验与 CPU、CUDA 推理性能。

[真实期货与模拟 K 线对照](docs/candle-comparison.md) · [打开四图盲看](docs/candle-comparison/compare.html)。对照五个期货品种、神经网络散户、默认 v18 和 4,000 户手写策略，比较影线、走势、波动和量价。

[期货世界第四版研究报告](docs/retail-v4.md) · [打开策略复盘](docs/retail-v4/replay.html)。用五个期货品种测试均线、通道突破、两种马丁和三种网格，比较多周期散户的止损、大户冲击与交易速度。可切换盘口规则查看网格的盈亏变化。

[期货世界第三版研究报告](docs/retail-v3.md) · [打开建仓与退出复盘](docs/retail-v3/lab.html)。加入随行情变化的参与度网络和方向预测校准，分辨放量与追涨。在相同盘口下比较 90、300、600 手的实际进出，查看价格限制、排队和截止时间怎样改变完成率。附 1,920 条可逐分钟查看的路径。

[多周期期货散户实验](docs/retail-v2.md) · [打开离线复盘](docs/retail-v2/replay.html)。4,000 个账户结合实时盘口、1／5／30 分钟 K 线、BOLL 和个人持仓自主交易。可比较同一盘口下大户交易与静默的两条路径，查看主动开仓、亏损平仓和停手后的震荡区间。

[期货神经网络交易世界](docs/neural-futures.md)用 PVC、聚乙烯、聚丙烯、棕榈油、沥青五个品种的一档 Tick 分别训练。每个市场有 4,000 个带独立持仓决策层的账户，可用 `python tools/neural/pair.py p 1267` 在 CPU 上复跑一对大户建仓与静默对照。附训练参数、样本外偏差和下单节奏实验。

</details>

## 其他场景与历史研究

[大资金进出与波幅实验](docs/liquidity-lab.md)使用独立的 `liquidity-lab` 单股市场。4,000 名散户与一个大户在同一盘口交易，比较建仓、出货、静默对照和全市场限幅。三轮共 24,192 局，附价格路径、成交比例、排队敏感性和复现命令。默认市场与原有 bot 不变。

斗兽装备世界 v16 有 4,000 名同资起步的参赛者，每季 4,800 tick。五种基础装各有三个专职做市商。每人都可以同时挂出同一品种的买价和卖价，一张即时买单可以从多个卖家收齐材料。成交后下一 tick 即可升级或参赛。每桌八人、历时四 tick，场上玩家原先挂出的订单仍可成交。同等条件下，常规上位胜率为 65%，鼠对象为 75%。克制、装备等级、风向和押金折算为战力分，最终胜率限制在 5%–95%。进四强后主动撤可收回本人押金的 80%，进决赛后撤可收回 95%。赛事发现金和基础装，升级消耗同款基础装。风向每 48 tick 轮换，限时装备锁级并免磨损，从打造起 144 tick 后整件销毁。赛末按现金和可交易库存的可售价值排名，另计皇冠。[玩法与运行方法](docs/beast-market.md) · [撤退实账与新旧 bot 对照](docs/beast-cashout-v15.md) · [做市与 20 件订单的实验](docs/beast-dealers-v14.md)

[四大户筹码市场](docs/inventory-v1.md)是独立场景。十只股票开局由四个大户均分，散户只带现金入场，每个账户按自己的每股分红金额逐 tick 结算，大户按停盘净现金排名。 [四千散户数值研究](docs/inventory-sizing.md)使用每股固定金额和双边各 0.02% 的手续费，比较资金倍数、流通股数和订单规模。

当前默认为 [v18：分散 Grid 初始资本](docs/baseline-v18.md)，共 105–229 个账户、19 种策略。Almanac 与 Osprey v2 各一个普通账户，现金 20,000 元、每股 20 股、消息倍率 1、无额外研究；Lattice 继续保留。Grid 保留简单网格逻辑和人数，实际开局降到普通账户规模；多出的现金、每只股票按 Coral、Value、Hunter、Momentum、Shark 各 20% 分配，逐分逐股守恒。沿用 v15 的全部市场规则：10000 ticks，大龙从 tick 3333 起允许与其他候选分化，成长高点仍在后段，分红约十倍不保证股价十倍；指定成长者概率 50%，期末兑现期限约为整局 1/6–5/6。保留 Tide、Kestrel、两个 Swift、NewsV2、ProfitEffect 群体及普通权限十倍资金 Titan；Horizon v3 资金与 Titan 相同，额外研究最大提前 1000 ticks。[Horizon v3 研究](docs/horizon-v3.md)保留其在旧 v11 背景中的历史对照。

[v16 生态调查](docs/ecology-v16.md)保留升级前的 80 局评估及全部 35 个注册策略的评价。v16 基准 20 个世界各重复两次；Almanac、Osprey 各另做 20 局普通挑战，之后按用户要求加入 v17。

[Coral 与 Grid 逐笔分析](docs/grid-coral-v16.md)进一步区分主动/被动成交、同类互成交、含息成交后表现及库存损失，避免把成交量直接当作流动性贡献或把 Grid 的亏损全归于抄底。

[五类支付群体改造](docs/payer-v19.md)新增公开新闻过度反应者 `news_reactor`、价格反应迟到者 `latecomer` 和库存受限网格 `grid_v2`。候选为 `scenarios/payer-v19-balanced.toml` / `payer-v19-social.toml`；第五轮五类亏损份额达到 67%–70%，但质量与盘口深度未通过保护条件，暂未晋级默认。300 局开发及完整失败记录见报告，独立留出尚未使用。

[v20 分红风险实验](docs/dividend-v20.md)已实现长期减息、持续停息与不确定恢复，只通过分红及消息区间表达。世界形态检查通过，但开发组市场质量与深度下降，暂不替换默认；现有生产 bot 保持不变。

[v21 生态实验](docs/ecology-v21.md)完成 Tide 消融、分红压力校准与 Harbor / Relay 群体竞争，共 136 局。中等风险路径通过校准，但两种新策略未改善生态，独立验证失败，默认继续保留 v18。新增按分红状态区分的卖盘覆盖与股数深度诊断，并核对闲置费造成的现金损耗。

[Swift 退化诊断](docs/swift-v21-diagnosis.md)复核 v21 的 88 局并新增 68 局逐笔记录/参数消融：Coral 的成交服务未被 Relay 接替，短线优势减弱，standard 持续调仓进一步放大损失。生产 Swift 和市场规则未修改。

[v22 市场功能与基础生态研究](docs/ecology-v22.md)增加分状态流动性、消息响应及群体持续性报告，独立比较收费与基础阵容，再检验 Coral 杠杆和 Noise 单笔规模。较低收费没有使成交和消息响应消失，但群体风险与亏损集中仍须处理；实验未晋级默认，强 bot 回填受基础生态验收约束。完整协议、失败及追加对照均保留。

`baseline.toml` 与 `baseline-v18.toml` 相同；[v17](docs/baseline-v17.md)、[v16](docs/baseline-v16.md)、[v15](docs/baseline-v15.md)、[v14](docs/baseline-v14.md)、[v13](docs/baseline-v13.md)、[v12](docs/baseline-v12.md)、[v11](docs/baseline-v11.md)、[v10](docs/baseline-v10.md)、[v9](docs/baseline-v9.md)、[v8 长局](docs/baseline-v8.md)、3000 ticks 的 [v7](docs/baseline-v7.md)、旧八节点模型和 v6 场景均保留。普通股息、组合收益仍逐 tick 派发，闲置费仍为每 50 ticks 平均权益的 0.6%。Astra/Falcon 不加入。[交易调查台](docs/swift-debugger.md)支持整轮操作、FIFO 连线、消息收报到生效的交易关联，以及[强平与坏账账本](docs/liquidation-audit.md)；旧录制保持原貌。

新挑战者 [Almanac](docs/almanac.md) 以普通账户打穿 v15：正式留出 1001–1020 平均百分位 99.57、20/20 进前 25%。它按实测的消息消化曲线买入价格尚未消化的部分，并按比赛阶段调整基础仓位；现已作为普通账户加入 v17。

[Lattice](docs/lattice.md) 已加入 v16 基准。它此前作为普通挑战者通过 v15：冻结后的传统验收 1001–1020 平均百分位 **91.95**、20/20 进前 25%；本轮预留 73001–73020 为 **90.13**、19/20，按项目门槛通过但余量有限。这些成绩属于 v15，复现脚本已绑定归档场景。独立实现，未阅读旧 bot 策略代码。

[Tide](docs/strategies.md#tide-打穿-v132026-10-20) 以普通挑战者账户打穿 v13：正式留出 1001–1020 平均百分位 96.63、20/20 进前 25%。它按"跌下去的股息会回升"估值，买价格低于这一估值的股票，并在闲置费结算前用同 tick 卖出买回补足成交额抵扣。

[Titan 十倍资金挑战](docs/titan-v6.md)记录此前普通权限未通过、增强提前消息概率后通过的研究；新基准采用其普通权限版本，不沿用消息优势，也不移植旧排名成绩。

一个连续限价盘口的股票市场，让多个 LLM 各自写的交易 bot 在里面对抗，只比谁赚得多（按收益率的排名百分位计分）。完整规则见 [PRD.md](PRD.md)，内置策略的对比结果见 [docs/strategies.md](docs/strategies.md)。每个账户是一个独立的 owner；场景里写了 `owner` 的那组只能有一个账户。

[当前市场设定](docs/market-settings-current.md)按实际代码说明种子差异、三层新闻、平静/动荡切换、普通股息、固定组合奖励和随机期末兑现；其中初始股息与组合奖金不随种子改变，未来股息路径与隐藏终值倍数会改变。

[大龙价格与局长调查](docs/dragon-duration.md)比较 1 万、2 万、4 万 ticks，并用相同世界的有龙／仅候选成长对照研究分红、价格倍数、流动性和全市场收益；实验配置独立保存，默认局长保持 1 万 ticks。

## 股票市场快速开始

强势股候选 [Osprey](docs/osprey-v2.md) 已实现为 `osprey`：在 Kestrel 执行与风控上加入股息和价格趋势确认、持仓容忍及回撤退出。现已作为普通账户加入 v17；原版保留为 `osprey_v1`，[旧报告](docs/osprey.md)的结论仍只属于旧版和 v14。

新增普通账户挑战者 [Kestrel](docs/kestrel.md)：把已收到的新闻估值与成交方向结合，按价差和费用调整仓位，并控制期末负债。默认现金 2 万元、每股 20 股，普通消息权限、无额外研究；冻结后的 v13 留出验收与复现命令见报告。

新研究：[赚钱／亏钱效应群体](docs/profit-effect-bots.md)。`profit_effect` 参考组内和自身近期实际盈亏、简单价格变化；部分成员另有[追市场领涨股的权重](docs/profit-effect-leaders.md)，不读估值或新闻。该策略已纳入 v13，独立场景 `scenarios/profit-effect-v12.toml` 和 80 局研究结果继续保留；活跃度提高不代表更赚钱。

```sh
cargo build --release
# 跑一局，输出 summary.json、成交/K 线 CSV 和离线 report.html
./target/release/llm-market run scenarios/tournament.toml --out runs/t1
# 在 20 个随机世界里各跑一局，输出每个策略的平均排名百分位 ± 标准差
./target/release/llm-market series scenarios/tournament.toml --out runs/series --seeds 20
# 当前默认：v18，保留原有策略与规则，分散开局资本
./target/release/llm-market series scenarios/baseline.toml --out runs/base --seeds 20
# 打穿测试：一个挑战者账户加入基准市场，在留出种子 1001–1020 上跑
./target/release/llm-market challenge scenarios/baseline.toml --bot shark --out runs/ch-shark --seeds 20
# Swift：只读盘口、成交与价格走势的挑战者
./target/release/llm-market challenge scenarios/baseline.toml --bot swift --out runs/ch-swift --seeds 20
# 复现 Coral 打穿 v4 的挑战（v5 已将 Coral 纳入对手阵容）
./target/release/llm-market challenge scenarios/baseline-v4.toml --bot coral --out runs/ch-coral-v4 --seeds 20
# 三名 Astra 独立策略的统一留出验收和六种出场顺序对抗
python tools/arena_gate.py --cwd . -- python tools/astra_tournament.py --out runs/astra-v5-tournament
# 列出内置 bot
./target/release/llm-market bots
# 录制完整决策输入和成交，再打开交互调查台（自动构建 release）
python tools/swift_debugger.py run --out runs/swift-debug --seed 7 --threads 4
python tools/swift_debugger.py serve --run runs/swift-debug --open
```

## 目录

| 路径 | 内容 |
|---|---|
| [四周期交易世界](crates/market/src/bin/retail/world) | 期货市场时钟、背景计划、玩家和对照实验 |
| [交易世界工具](tools/trading_world) · [模拟盘页面](tools/player) | 场景、开局、测试、性能基准与本机界面 |
| `crates/bot-api` | bot 与引擎之间的全部类型：`Rules`、`Observation`、`Action`、`Bot` trait |
| `crates/market` | 撮合、调度、结算、世界生成、计分与报告 |
| `crates/bots` | 内置 bot：基础对照、估值策略，以及 `swift.rs` 中只读价格和成交的策略 |
| `crates/cli` | 命令行 `llm-market` |
| `scenarios/` | `baseline.toml` / `baseline-v18.toml`（当前）；v17、v16、v15、v14、v13、v12、v11、v10、v9、v8、v7、v6 及更早版本（归档）；`horizon-v11.toml` 保留上轮研究阵容 |
| `tools/debugger/` | 离线交互交易调查台；[使用方法、数据口径与验证](docs/swift-debugger.md) |

## 写一个 bot

实现 `bot_api::Bot`：

```rust
pub trait Bot: Send {
    fn on_tick(&mut self, obs: &Observation) -> Vec<Action>;
    fn on_end(&mut self, _result: &FinalResult) {}
}
```

开局通过 `Start` 拿到全部公开规则（`Rules`）、自己的初始现金和持股、场景里给的参数。每个 tick 收到盘口、成交、自己的挂单和成交回报、收到的新闻、收入明细和闲置费预估，返回动作列表（限价 GTC/IOC、市价、撤单、全撤）。在 `crates/bots/src/lib.rs` 的 `factory` 里注册名字后即可在场景 TOML 里使用。

WASM 沙箱（让外部 LLM 提交编译好的 bot）还没做，见 PRD 第 7 节。

当前默认普通股息与组合收益均每个个人 tick 发放（tick 0 除外）。`Rules.dividend_scale = 50`，股票股息和新闻变化的整数单位都是 **1/50 分**；先乘账户在该股票的持仓，再四舍五入到分，不累计余数。新闻公开不会提前改变派息，仍等 `effective_tick`。组合独立使用 `combo_scale=50`，按每条规则的整仓套数合计后对称取整，负组合也逐 tick 扣款。终值提示的每单位仍代表 50 tick。当前闲置费为每 50 ticks 平均权益的 **0.6%**，合格成交额的 1% 抵扣不变。旧场景省略新字段时保持原规则；改造前扩容场景为 `baseline-v6-periodic-combos.toml`。设计、性能和市场影响见[普通派息报告](docs/per-tick-dividends.md)及[组合与费用改造报告](docs/per-tick-combos.md)。

当前运行的所有 bot 都先经过代码审查。`Start.seed` 与世界种子的关系有意保留，不作为安全边界；审查时禁止策略利用这一关系重建隐藏新闻或终值。这种可推导性本身是已接受的设计。

同一策略可以分成多个未指定 `owner` 的参数组，自动名称按各组最大人数预留连续编号，因此不会重名，也不会随其他组的随机人数漂移。显式 `owner` 与这些自动名称冲突时，场景校验会报错。

## 调度容忍度

Windows 环境只使用可用逻辑核心的一半（向下取整，至少 1 个）。引擎会将自动及显式指定的工作线程数限制在此上限内；Linux 没有半核限制。`--threads 0` / `schedule.threads = 0` 自动选择平台允许的线程数，且不会超过账户数。构建、测试和并发实验也应共享相同的 Windows CPU 预算；引擎的线程限制不会为多个独立进程分配总预算。

当前基准场景配置为 4 个工作线程，可用 `--threads 0` 启用自动线程数。正常策略即使暂时落后也保留决策机会：只有最近 8 次实际决策中至少 6 次超过 `schedule.decision_budget_us = 2000` 微秒，并且落后达到 `skip_decision_lag`，才跳过决策。计时只包括 bot 的 `on_tick`。快账户仍受 `max_tick_skew` 约束，等待较慢的账户。

`skip_decision_lag = 0` 禁用跳过；`decision_budget_us = 0` 可复现旧的仅按落后量跳过规则。新规则不是原生代码的硬超时。每局 `summary.json` 记录线程数、调度门槛和各账户的超时/跳过次数；旧调度下的历史分数应单独比较。

多线程执行顺序不确定，同一个 seed 不保证逐笔复现；本项目优先考虑性能。性能优化及实测见 [性能记录](docs/performance.md)。

Windows 上可用 `python tools/bench_bot.py coral-train --first-seed 1` 跑当前基准开发集；追加 `--scenario scenarios/baseline-v4.toml` 可选择旧版。脚本保存完整报告、命令、源码及二进制哈希和汇总诊断到 `runs/bench/`。

三名 Astra medium 独立开发的 `astra_a`、`astra_b`、`astra_c` 已注册。统一赛制、冻结记录、账务修复和比赛结果见 [三方 v5 比赛](docs/astra-v5-tournament.md)。

`swift` 使用主动成交方向、盘口深度和短期价格动量，完全不读取分红、新闻或清算估值。开发过程、冻结验收和复现命令见 [Swift v5 报告](docs/swift-v5.md)。

固定 Swift 的后续 [跨市场压力测试](docs/swift-stress.md) 共 780 局，覆盖消息传播、波动、对手、手续费、资金容量和决策频率，并单独检验拥挤效应。原版 v5 通过复核，但小资金优势不能外推到大资金或大量同策略竞争者。

新增 [News 修复与增强版](docs/news-v2.md)：`news_fixed` 补全事件退出，`news_v2` 将新闻方向与 Swift 信号、执行结合，已在 v6 替换旧 News，v7 继续保留。在此前周期派息的研究中，每组 40 局，增强版在当时 v5/v6 平均收益 +151.24%/+21.24%，同批 Swift +136.91%/+11.02%；增强版未打穿当时的 v6。旧实现与历史配置保留，这些成绩不能作为新阵容的表现。[920 局机制研究](docs/swift-mechanism.md)发现，单纯增加随机成交活跃度不足以恢复新闻环境下的高收益；真实成交方向有用，已出现大阳线不是入场必要条件，分红也贡献了大量收益。

**机制审计补充：** 旧周期派息的 160 局轨迹中，15 局的普通派息超过按统一股权登记计算的全市场上限，[详情及逐局证据](docs/swift-mechanism.md)已归档。当前逐 tick 方案按用户选择保留个人时钟和邮箱结算，接受转手期间少量多派/少派，不增加统一登记；这不是严格股权归属修复。上述收益均是旧机制记录，新机制需要单独验证。

[Swift 策略特性与研究档案](docs/swift-research.md) 是后续研究的统一入口，集中记录信号、执行、容量、失败条件和冻结证据。[单一狩猎者实验](docs/swift-hunt-results.md) 使用一个十倍资金的 Falcon 与一个固定 Swift 对抗，分别比较目标受损和对手是否相对胜出。Falcon 的实验模式通过参数指定，relay 为 `mode=6`，定时买卖对照为 `mode=7`。

[资金优势实验](docs/swift-capital-results.md) 已完成矩阵、独立确认与[现金/库存机制核验](docs/swift-capital-cash-results.md)，共 2,140 局。大本金、大初始库存的 relay 往往能百分比少亏；只多给现金的证据较弱，猎手本身仍亏损，且会恶化盘口流动性。

[猎手研究的重要发现](docs/swift-hunter-findings.md) 已归档。多 Swift 实验按用户要求中止，500 局成组结果见[中止报告](docs/swift-crowding-hunt-results.md)；另有 8 个未完成配置的原始摘要，不纳入统计。实验不会自动续跑。

[周期派息 v6](docs/baseline-v6.md) 加入五个不同参数的小资金 Swift，现保存在 `baseline-v6-five-swift.toml`；当前默认已改为两个 Swift、逐 tick 普通股息。旧研究脚本已绑定归档。在当时引擎的 80 局固定验收中，默认 Swift 挑战 v5/v6 的平均百分位分别为 **96.51 / 60.21**，v6 未打穿。该历史结果不能当作当前基准的成绩；派息改造见[改造报告](docs/per-tick-dividends.md)，历史阵容见[两个 Swift 的 v6](docs/baseline-v6-current.md)，当前见 [v18](docs/baseline-v18.md)。

## 开发

```sh
cargo fmt && cargo clippy --all-targets -- -D warnings && cargo test
```

release 构建关闭整数溢出检查；`cargo build --profile release-checked` 打开。

release 已启用 ThinLTO 和单个 codegen unit，以增加跨模块优化机会；首次 release 构建会更慢。用 `python tools/build_release.py` 构建时，Windows 的 Cargo、LLVM 和链接器子进程会共享半核 CPU 预算。追加 `--native` 可为本机 CPU 指令集优化，产物单独保存在 `target/native/release/`，仅适合本机或指令集兼容的 CPU；普通 `target/release/` 构建不启用此本机指令集限定。

Windows 下用 `cargo build --release -j N` 限制构建并发，`N` 不超过逻辑核心数的一半；测试建议 `cargo test -j N -- --test-threads=1`，避免多个内含工作线程的测试同时运行。例如 20 个逻辑核心的机器取 `N=10`。Linux 无半核限制。

比较两个 release 可执行文件的性能（交替顺序、预热、保留完整报告和哈希）：

```sh
python tools/perf_engine.py --binary before=runs/llm-market-before.exe --binary after=target/release/llm-market.exe --threads 1 4 10 --repeats 3 --out runs/perf-comparison
```
